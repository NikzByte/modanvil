"""Managed AI proxy client and smart composite provider for zero-setup desktop AI."""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Optional

import httpx

from ai.base_provider import (
    AIConfigurationError,
    AINetworkError,
    AIResponseParseError,
    BaseAIProvider,
)
from ai.gemini_provider import parse_ai_response_json
from ai.prompts import build_diagnostic_prompt
from core.paths import APP_NAME, APP_VERSION
from database.models import (
    AIDiagnosticResponse,
    DiagnosticFinding,
    MinecraftInstance,
    ModMetadata,
)

logger = logging.getLogger(__name__)

# Set this to your deployed ModAnvil proxy URL (e.g. "https://api.modanvil.app")
# before building release executables so end users get zero-setup AI automatically.
DEFAULT_MANAGED_PROXY_URL = ""


class ProxyAIProvider(BaseAIProvider):
    """Calls ModAnvil's managed AI proxy so end users do not need their own API key."""

    provider_name = "modanvil_proxy"

    def __init__(
        self,
        proxy_url_getter: Callable[[], str],
        model_getter: Optional[Callable[[], str]] = None,
        token_getter: Optional[Callable[[], str]] = None,
        timeout: float = 35.0,
        client: Optional[httpx.Client] = None,
    ) -> None:
        self._get_proxy_url = proxy_url_getter
        self._get_model = model_getter or (lambda: "gemini-3.5-flash-lite")
        self._get_token = token_getter or (lambda: "")
        self._timeout = timeout
        self._client = client

    def _normalized_endpoint(self) -> str:
        base = (self._get_proxy_url() or "").strip().rstrip("/")
        if not base:
            return ""
        if base.endswith("/v1/diagnose"):
            return base
        return f"{base}/v1/diagnose"

    def is_configured(self) -> bool:
        return bool(self._normalized_endpoint())

    def diagnose(
        self,
        *,
        instance: MinecraftInstance,
        user_description: str,
        installed_mods: list[ModMetadata],
        log_excerpt: str,
        rule_findings: list[DiagnosticFinding],
        recent_changes: list[dict[str, Any]],
        followup_history: Optional[list[dict[str, str]]] = None,
    ) -> AIDiagnosticResponse:
        endpoint = self._normalized_endpoint()
        if not endpoint:
            raise AIConfigurationError("ModAnvil AI proxy URL is not configured.")

        prompt = build_diagnostic_prompt(
            instance=instance,
            user_description=user_description,
            installed_mods=installed_mods,
            log_excerpt=log_excerpt,
            rule_findings=rule_findings,
            recent_changes=recent_changes,
            followup_history=followup_history,
        )

        headers = {
            "User-Agent": f"{APP_NAME}/{APP_VERSION}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        token = (self._get_token() or "").strip()
        if token:
            headers["X-ModAnvil-Token"] = token

        body = {
            "prompt": prompt,
            "model": (self._get_model() or "gemini-3.5-flash-lite").strip(),
            "app_version": APP_VERSION,
        }

        try:
            if self._client is not None:
                resp = self._client.post(endpoint, json=body, headers=headers)
            else:
                with httpx.Client(timeout=httpx.Timeout(self._timeout)) as client:
                    resp = client.post(endpoint, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise AINetworkError("Timed out waiting for the ModAnvil AI service.") from exc
        except httpx.HTTPError as exc:
            raise AINetworkError(f"Could not reach ModAnvil AI service: {exc}") from exc

        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After", "a moment")
            raise AINetworkError(
                f"ModAnvil AI rate limit reached. Please wait {retry_after}s and try again."
            )
        if resp.status_code == 401:
            raise AIConfigurationError("ModAnvil AI proxy rejected the client token.")
        if resp.status_code == 503:
            raise AINetworkError(
                "ModAnvil AI service is temporarily busy (503). Rule-based diagnostics ran above; please retry shortly."
            )
        if resp.status_code >= 400:
            raise AINetworkError(f"ModAnvil AI service error ({resp.status_code}): {resp.text[:180]}")

        try:
            data = resp.json()
        except ValueError as exc:
            raise AIResponseParseError("ModAnvil AI proxy returned invalid JSON.") from exc

        model_used = str(data.get("model_name") or self._get_model() or "modanvil-ai")
        diagnosis_obj = data.get("diagnosis")
        if not isinstance(diagnosis_obj, dict):
            raise AIResponseParseError("ModAnvil AI proxy response missing 'diagnosis' object.")

        return parse_ai_response_json(
            json.dumps(diagnosis_obj),
            provider_name=self.provider_name,
            model_name=model_used,
        )


class CompositeAIProvider(BaseAIProvider):
    """Automatically routes AI requests between a user's personal Gemini key and ModAnvil's managed proxy.

    Priority:
    1. Personal Gemini API key saved in Settings (user explicitly opted to use their own key)
    2. Managed ModAnvil AI Proxy URL (zero-setup automatic AI for end users)
    3. Local developer GEMINI_API_KEY from .env (fallback when no proxy is configured)
    """

    provider_name = "auto"

    def __init__(
        self,
        *,
        personal_key_provider: BaseAIProvider,
        proxy_provider: BaseAIProvider,
        env_key_provider: BaseAIProvider,
    ) -> None:
        self.personal_key_provider = personal_key_provider
        self.proxy_provider = proxy_provider
        self.env_key_provider = env_key_provider

    def active_provider(self) -> Optional[BaseAIProvider]:
        if self.personal_key_provider.is_configured():
            return self.personal_key_provider
        if self.proxy_provider.is_configured():
            return self.proxy_provider
        if self.env_key_provider.is_configured():
            return self.env_key_provider
        return None

    def active_mode_label(self) -> str:
        if self.personal_key_provider.is_configured():
            return "Personal Gemini Key"
        if self.proxy_provider.is_configured():
            return "ModAnvil Built-in AI"
        if self.env_key_provider.is_configured():
            return "Gemini AI (.env)"
        return "Offline Rule-Based"

    def is_configured(self) -> bool:
        return self.active_provider() is not None

    def diagnose(
        self,
        *,
        instance: MinecraftInstance,
        user_description: str,
        installed_mods: list[ModMetadata],
        log_excerpt: str,
        rule_findings: list[DiagnosticFinding],
        recent_changes: list[dict[str, Any]],
        followup_history: Optional[list[dict[str, str]]] = None,
    ) -> AIDiagnosticResponse:
        provider = self.active_provider()
        if provider is None:
            raise AIConfigurationError("ModAnvil AI is currently unavailable.")
        try:
            return provider.diagnose(
                instance=instance,
                user_description=user_description,
                installed_mods=installed_mods,
                log_excerpt=log_excerpt,
                rule_findings=rule_findings,
                recent_changes=recent_changes,
                followup_history=followup_history,
            )
        except AINetworkError:
            # If a local/dev proxy isn't running, seamlessly fall back to local .env key when available
            if provider is self.proxy_provider and self.env_key_provider.is_configured():
                logger.warning("Proxy unreachable; falling back to local GEMINI_API_KEY from .env.")
                return self.env_key_provider.diagnose(
                    instance=instance,
                    user_description=user_description,
                    installed_mods=installed_mods,
                    log_excerpt=log_excerpt,
                    rule_findings=rule_findings,
                    recent_changes=recent_changes,
                    followup_history=followup_history,
                )
            raise
