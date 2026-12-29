"""ModAnvil Managed AI Proxy Server (FastAPI).

Holds GEMINI_API_KEY strictly on the server so ModAnvil desktop users get
automatic AI troubleshooting out of the box without supplying their own API key.

Features:
- Per-IP sliding-window rate limiting (per-minute and per-day caps)
- Strict payload size validation
- Server-side redaction safety pass
- Automatic Gemini Flash 503 fallback
- Structured JSON diagnostic response matching ModAnvil's schema
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Callable, Optional

_SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from ai.gemini_provider import GeminiDiagnosticSchema, parse_ai_response_json
from ai.prompts import SYSTEM_INSTRUCTION, redact_sensitive_text

load_dotenv()
logger = logging.getLogger("modanvil.proxy")

DEFAULT_MODEL = os.getenv("MODANVIL_GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
FALLBACK_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
)
MAX_PROMPT_CHARS = int(os.getenv("MODANVIL_PROXY_MAX_CHARS", "16000"))
RATE_LIMIT_PER_MINUTE = int(os.getenv("MODANVIL_PROXY_RPM", "12"))
RATE_LIMIT_PER_DAY = int(os.getenv("MODANVIL_PROXY_RPD", "120"))


class SlidingWindowRateLimiter:
    """Thread-safe in-memory per-IP sliding-window rate limiter."""

    def __init__(self, per_minute: int = 12, per_day: int = 120) -> None:
        self.per_minute = max(1, per_minute)
        self.per_day = max(1, per_day)
        self._lock = threading.Lock()
        self._minute_hits: dict[str, deque[float]] = defaultdict(deque)
        self._day_hits: dict[str, deque[float]] = defaultdict(deque)

    def check_and_record(self, client_key: str, now: Optional[float] = None) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        ts = time.time() if now is None else now
        with self._lock:
            m_q = self._minute_hits[client_key]
            while m_q and ts - m_q[0] >= 60.0:
                m_q.popleft()
            if len(m_q) >= self.per_minute:
                retry = max(1, int(60.0 - (ts - m_q[0])))
                return False, retry

            d_q = self._day_hits[client_key]
            while d_q and ts - d_q[0] >= 86400.0:
                d_q.popleft()
            if len(d_q) >= self.per_day:
                retry = max(60, int(86400.0 - (ts - d_q[0])))
                return False, retry

            m_q.append(ts)
            d_q.append(ts)
            return True, 0


class ProxyDiagnoseRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=MAX_PROMPT_CHARS)
    model: Optional[str] = Field(default=None, max_length=64)
    app_version: Optional[str] = Field(default=None, max_length=32)


class ProxyDiagnoseResponse(BaseModel):
    model_name: str
    diagnosis: dict[str, Any]


def create_proxy_app(
    *,
    api_key_getter: Optional[Callable[[], str]] = None,
    client_factory: Optional[Callable[[str], Any]] = None,
    rate_limiter: Optional[SlidingWindowRateLimiter] = None,
    required_app_token: Optional[str] = None,
) -> FastAPI:
    """Build the FastAPI proxy application (dependency-injectable for testing)."""
    app = FastAPI(title="ModAnvil AI Proxy", version="1.0.0")
    limiter = rate_limiter or SlidingWindowRateLimiter(
        per_minute=RATE_LIMIT_PER_MINUTE, per_day=RATE_LIMIT_PER_DAY
    )
    get_key = api_key_getter or (lambda: os.getenv("GEMINI_API_KEY", "").strip())
    app_token = (
        required_app_token
        if required_app_token is not None
        else os.getenv("MODANVIL_PROXY_TOKEN", "").strip()
    )

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "ai_configured": bool(get_key()),
            "default_model": DEFAULT_MODEL,
        }

    @app.post("/v1/diagnose", response_model=ProxyDiagnoseResponse)
    def diagnose(payload: ProxyDiagnoseRequest, request: Request) -> ProxyDiagnoseResponse:
        # Optional shared app-client header gate
        if app_token:
            supplied = (request.headers.get("X-ModAnvil-Token") or "").strip()
            if supplied != app_token:
                raise HTTPException(status_code=401, detail="Unauthorized client token.")

        # Respect X-Forwarded-For behind reverse proxies (Render, Cloud Run, Fly.io)
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        client_ip = forwarded or (request.client.host if request.client else "unknown")

        allowed, retry_after = limiter.check_and_record(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded. Please wait {retry_after}s before trying again.",
                headers={"Retry-After": str(retry_after)},
            )

        api_key = get_key()
        if not api_key:
            raise HTTPException(
                status_code=503,
                detail="Proxy server does not have GEMINI_API_KEY configured.",
            )

        # Second-layer server-side redaction for defense in depth
        safe_prompt = redact_sensitive_text(payload.prompt)

        # Restrict model selection to allowlisted Flash models so clients cannot invoke expensive models
        requested = (payload.model or DEFAULT_MODEL).strip()
        allowed_models = list(FALLBACK_MODELS)
        if DEFAULT_MODEL not in allowed_models:
            allowed_models.insert(0, DEFAULT_MODEL)
        start_model = requested if requested in allowed_models else DEFAULT_MODEL
        candidates = [start_model] + [m for m in allowed_models if m != start_model]

        from google import genai
        from google.genai import types

        client = client_factory(api_key) if client_factory else genai.Client(api_key=api_key)
        cfg = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=GeminiDiagnosticSchema,
            temperature=0.1,
        )

        response = None
        used_model = start_model
        last_err = ""
        for cand_model in candidates:
            try:
                response = client.models.generate_content(
                    model=cand_model,
                    contents=safe_prompt,
                    config=cfg,
                )
                used_model = cand_model
                break
            except Exception as exc:
                last_err = str(exc)
                low = last_err.lower()
                if ("503" in last_err or "unavailable" in low or "overloaded" in low) and cand_model != candidates[-1]:
                    logger.warning("Model %s busy (503); trying fallback.", cand_model)
                    continue
                if "503" in last_err or "unavailable" in low:
                    raise HTTPException(
                        status_code=503,
                        detail="AI service is temporarily busy due to high demand. Please retry shortly.",
                    ) from exc
                logger.exception("Upstream Gemini error: %s", last_err)
                raise HTTPException(
                    status_code=502,
                    detail="Upstream AI service returned an error.",
                ) from exc

        if response is None:
            raise HTTPException(status_code=502, detail=f"AI diagnosis failed: {last_err[:140]}")

        parsed_obj = getattr(response, "parsed", None)
        if isinstance(parsed_obj, GeminiDiagnosticSchema):
            raw_json = parsed_obj.model_dump_json()
        else:
            raw_json = str(getattr(response, "text", "") or "")

        # Validate structure before returning to desktop client
        validated = parse_ai_response_json(raw_json, provider_name="modanvil_proxy", model_name=used_model)
        return ProxyDiagnoseResponse(
            model_name=used_model,
            diagnosis={
                "summary": validated.summary,
                "suspected_causes": validated.suspected_causes,
                "affected_mods": validated.affected_mods,
                "evidence": validated.evidence,
                "confidence": validated.confidence.value,
                "recommended_actions": validated.recommended_actions,
                "additional_information_needed": validated.additional_information_needed,
            },
        )

    return app


app = create_proxy_app()
