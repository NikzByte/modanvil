"""Automated tests for AI privacy sanitization, structured response parsing, and GeminiProvider."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ai.base_provider import AIConfigurationError, AINetworkError, AIResponseParseError
from ai.gemini_provider import GeminiProvider, parse_ai_response_json
from ai.prompts import redact_sensitive_text
from core.diagnostic_engine import DiagnosticEngine
from core.mod_scanner import ModScanner
from database.database_manager import DatabaseManager
from database.models import ConfidenceLevel, MinecraftInstance


def test_redact_sensitive_information_preserves_mc_versions() -> None:
    sample = (
        r"Launching C:\Users\AlicePlayer\AppData\Roaming\.minecraft for Minecraft 1.20.1 "
        "Setting user: AlicePlayer --accessToken secret_tok_12345 "
        "Connecting to 203.0.113.45:25565 email alice@example.com "
        "API key AIzaSyD1234567890abcdefghijklmno /home/bob/mc"
    )
    redacted = redact_sensitive_text(sample, extra_usernames=["AlicePlayer"])

    assert "AlicePlayer" not in redacted
    assert "secret_tok_12345" not in redacted
    assert "203.0.113.45" not in redacted
    assert "alice@example.com" not in redacted
    assert "AIzaSyD" not in redacted
    assert "/home/bob" not in redacted
    assert "1.20.1" in redacted
    assert "<USER_HOME>" in redacted
    assert "<REDACTED_TOKEN>" in redacted
    assert "<REDACTED_IP>" in redacted


def test_parse_ai_response_json_valid_fenced_and_invalid() -> None:
    payload = {
        "summary": "Inventory crash is likely triggered by an outdated inventory UI mod.",
        "suspected_causes": [
            {
                "title": "Outdated Inventory HUD mixin",
                "explanation": "Mixin failed to patch inventory screen.",
                "status": "suspected",
            }
        ],
        "affected_mods": ["inventoryhud"],
        "evidence": ["MixinApplyError referencing inventoryhud.mixins.json"],
        "confidence": "medium",
        "recommended_actions": [
            {
                "action_type": "disable_mod",
                "title": "Disable Inventory HUD",
                "description": "Disable inventoryhud temporarily to verify.",
                "target_mod_id": "inventoryhud",
            },
            {
                "action_type": "rm_rf_unsafe",  # must be coerced to manual_step!
                "title": "Unknown op",
                "description": "Fallback manual guidance.",
            },
        ],
        "additional_information_needed": ["Upload crash-reports/latest crash file if it recurs."],
    }

    parsed = parse_ai_response_json(f"```json\n{json.dumps(payload)}\n```", model_name="gemini-2.5-flash")
    assert parsed.summary.startswith("Inventory crash")
    assert parsed.confidence == ConfidenceLevel.MEDIUM
    assert parsed.affected_mods == ["inventoryhud"]
    assert parsed.recommended_actions[0]["action_type"] == "disable_mod"
    # Unsupported/unsafe action types are strictly coerced to manual_step
    assert parsed.recommended_actions[1]["action_type"] == "manual_step"

    with pytest.raises(AIResponseParseError):
        parse_ai_response_json("not valid json")


def test_gemini_provider_mocked_and_missing_key_graceful(
    temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    # 1. Missing API key: app works cleanly without crashing
    unconfigured = GeminiProvider(api_key_getter=lambda: "")
    assert not unconfigured.is_configured()
    with pytest.raises(AIConfigurationError):
        unconfigured.diagnose(
            instance=fabric_instance,
            user_description="Crash on inventory",
            installed_mods=[],
            log_excerpt="",
            rule_findings=[],
            recent_changes=[],
        )

    # DiagnosticEngine returns rule-based report + graceful ai_error note when key is missing
    engine = DiagnosticEngine(temp_db, ModScanner(temp_db), ai_provider=unconfigured)
    report_no_key = engine.run_diagnosis(
        fabric_instance, user_description="Crash on inventory", use_ai=True
    )
    assert report_no_key.ai_response is None
    assert report_no_key.ai_error is not None
    assert "Settings" in report_no_key.ai_error

    # 2. Mocked Gemini SDK client returning structured JSON
    fake_json = json.dumps(
        {
            "summary": "Missing Fabric API causes immediate launch crash.",
            "suspected_causes": [
                {"title": "Missing Fabric API", "explanation": "Log explicitly states fabric-api is missing.", "status": "confirmed"}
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

    class _FakeModels:
        def generate_content(self, **kwargs):
            return SimpleNamespace(text=fake_json, parsed=None)

    mocked = GeminiProvider(
        api_key_getter=lambda: "test-key-123",
        client_factory=lambda key: SimpleNamespace(models=_FakeModels()),
    )
    engine.set_ai_provider(mocked)
    report_ok = engine.run_diagnosis(
        fabric_instance,
        user_description="Minecraft won't launch",
        pasted_log_text="Mod 'Sodium Extra' (sodium-extra) 0.5.4 requires any version of fabric-api, which is missing!",
        use_ai=True,
    )
    assert report_ok.ai_error is None
    assert report_ok.ai_response is not None
    assert report_ok.ai_response.confidence == ConfidenceLevel.HIGH
    assert "fabric-api" in report_ok.ai_response.affected_mods

    # 3. Network failure handled cleanly as AINetworkError
    class _FailingModels:
        def generate_content(self, **kwargs):
            raise RuntimeError("Connection reset by peer")

    failing = GeminiProvider(
        api_key_getter=lambda: "test-key-123",
        client_factory=lambda key: SimpleNamespace(models=_FailingModels()),
    )
    with pytest.raises(AINetworkError):
        failing.diagnose(
            instance=fabric_instance,
            user_description="Freeze in village",
            installed_mods=[],
            log_excerpt="",
            rule_findings=[],
            recent_changes=[],
        )
