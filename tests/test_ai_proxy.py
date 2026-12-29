"""Automated tests for the FastAPI AI proxy server, rate limiter, ProxyAIProvider, and CompositeAIProvider."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from ai.base_provider import AIConfigurationError, AINetworkError
from ai.gemini_provider import GeminiProvider
from ai.proxy_provider import CompositeAIProvider, ProxyAIProvider
from database.models import ConfidenceLevel, MinecraftInstance
from server.ai_proxy import SlidingWindowRateLimiter, create_proxy_app


def _sample_diagnosis_json() -> str:
    return json.dumps(
        {
            "summary": "Missing Fabric API causes startup failure.",
            "suspected_causes": [
                {
                    "title": "Missing Fabric API",
                    "explanation": "Sodium Extra requires fabric-api.",
                    "status": "confirmed",
                }
            ],
            "affected_mods": ["fabric-api"],
            "evidence": ["requires any version of fabric-api, which is missing"],
            "confidence": "high",
            "recommended_actions": [
                {
                    "action_type": "install_missing_dependency",
                    "title": "Install Fabric API",
                    "description": "Install Fabric API for MC 1.20.1.",
                    "target_mod_id": "fabric-api",
                }
            ],
            "additional_information_needed": [],
        }
    )


def test_proxy_server_diagnose_rate_limit_and_token_gate() -> None:
    fake_client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=lambda **kw: SimpleNamespace(text=_sample_diagnosis_json(), parsed=None)
        )
    )
    limiter = SlidingWindowRateLimiter(per_minute=2, per_day=10)
    app = create_proxy_app(
        api_key_getter=lambda: "server-secret-key",
        client_factory=lambda key: fake_client,
        rate_limiter=limiter,
        required_app_token="app-gate-123",
    )
    client = TestClient(app)

    # Health check
    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["ai_configured"] is True

    # Missing token rejected with 401
    r_unauth = client.post("/v1/diagnose", json={"prompt": "test issue"})
    assert r_unauth.status_code == 401

    headers = {"X-ModAnvil-Token": "app-gate-123"}
    # First 2 requests succeed
    r1 = client.post("/v1/diagnose", json={"prompt": "crash 1"}, headers=headers)
    assert r1.status_code == 200
    assert r1.json()["diagnosis"]["confidence"] == "high"

    r2 = client.post("/v1/diagnose", json={"prompt": "crash 2"}, headers=headers)
    assert r2.status_code == 200

    # 3rd request within same minute hits per-IP rate limit (429)
    r3 = client.post("/v1/diagnose", json={"prompt": "crash 3"}, headers=headers)
    assert r3.status_code == 429
    assert "Retry-After" in r3.headers


def test_proxy_ai_provider_client_and_error_handling(
    fabric_instance: MinecraftInstance,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/diagnose"
        return httpx.Response(
            200,
            json={
                "model_name": "gemini-3.5-flash-lite",
                "diagnosis": json.loads(_sample_diagnosis_json()),
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    provider = ProxyAIProvider(
        proxy_url_getter=lambda: "https://proxy.example.com",
        client=mock_http,
    )
    assert provider.is_configured()
    res = provider.diagnose(
        instance=fabric_instance,
        user_description="Won't launch",
        installed_mods=[],
        log_excerpt="fabric-api missing",
        rule_findings=[],
        recent_changes=[],
    )
    assert res.confidence == ConfidenceLevel.HIGH
    assert res.raw_provider == "modanvil_proxy"
    assert "fabric-api" in res.affected_mods

    # 429 rate-limit mapped to user-friendly AINetworkError
    rl_http = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(429, headers={"Retry-After": "30"})
        )
    )
    rl_provider = ProxyAIProvider(
        proxy_url_getter=lambda: "https://proxy.example.com",
        client=rl_http,
    )
    with pytest.raises(AINetworkError, match="rate limit"):
        rl_provider.diagnose(
            instance=fabric_instance,
            user_description="test",
            installed_mods=[],
            log_excerpt="",
            rule_findings=[],
            recent_changes=[],
        )


def test_composite_ai_provider_routing_priority(
    fabric_instance: MinecraftInstance,
) -> None:
    calls: list[str] = []

    def _make_fake_gemini(tag: str, key: str) -> GeminiProvider:
        def _gen(**kw):
            calls.append(tag)
            return SimpleNamespace(text=_sample_diagnosis_json(), parsed=None)

        return GeminiProvider(
            api_key_getter=lambda: key,
            client_factory=lambda _k: SimpleNamespace(models=SimpleNamespace(generate_content=_gen)),
        )

    def _make_fake_proxy(url: str) -> ProxyAIProvider:
        def _handler(req: httpx.Request) -> httpx.Response:
            calls.append("proxy")
            return httpx.Response(
                200,
                json={"model_name": "gemini-3.5-flash-lite", "diagnosis": json.loads(_sample_diagnosis_json())},
            )

        return ProxyAIProvider(
            proxy_url_getter=lambda: url,
            client=httpx.Client(transport=httpx.MockTransport(_handler)),
        )

    # 1. Proxy active when no personal key is set (zero-setup end-user flow!)
    comp_proxy = CompositeAIProvider(
        personal_key_provider=_make_fake_gemini("personal", ""),
        proxy_provider=_make_fake_proxy("https://proxy.example.com"),
        env_key_provider=_make_fake_gemini("env", "env-key"),
    )
    assert comp_proxy.active_mode_label() == "ModAnvil Built-in AI"
    comp_proxy.diagnose(
        instance=fabric_instance,
        user_description="test",
        installed_mods=[],
        log_excerpt="",
        rule_findings=[],
        recent_changes=[],
    )
    assert calls[-1] == "proxy"

    # 2. Personal Settings key overrides shared proxy
    comp_personal = CompositeAIProvider(
        personal_key_provider=_make_fake_gemini("personal", "user-key"),
        proxy_provider=_make_fake_proxy("https://proxy.example.com"),
        env_key_provider=_make_fake_gemini("env", "env-key"),
    )
    assert comp_personal.active_mode_label() == "Personal Gemini Key"
    comp_personal.diagnose(
        instance=fabric_instance,
        user_description="test",
        installed_mods=[],
        log_excerpt="",
        rule_findings=[],
        recent_changes=[],
    )
    assert calls[-1] == "personal"

    # 3. Unconfigured raises AIConfigurationError cleanly
    comp_none = CompositeAIProvider(
        personal_key_provider=_make_fake_gemini("personal", ""),
        proxy_provider=_make_fake_proxy(""),
        env_key_provider=_make_fake_gemini("env", ""),
    )
    assert not comp_none.is_configured()
    with pytest.raises(AIConfigurationError):
        comp_none.diagnose(
            instance=fabric_instance,
            user_description="test",
            installed_mods=[],
            log_excerpt="",
            rule_findings=[],
            recent_changes=[],
        )
