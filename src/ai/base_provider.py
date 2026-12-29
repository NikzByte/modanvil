"""Abstract AI diagnostic provider interface so multiple LLM backends can be supported."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

from database.models import (
    AIDiagnosticResponse,
    DiagnosticFinding,
    MinecraftInstance,
    ModMetadata,
)


class AIProviderError(Exception):
    """Base error for AI diagnostic operations."""


class AIConfigurationError(AIProviderError):
    """Raised when an AI provider lacks credentials or valid configuration."""


class AINetworkError(AIProviderError):
    """Raised when communicating with the AI service fails or times out."""


class AIResponseParseError(AIProviderError):
    """Raised when the AI response cannot be parsed into the expected structured schema."""


class BaseAIProvider(ABC):
    """Contract for optional AI troubleshooting assistants."""

    provider_name: str = "base"

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if credentials/configuration are available to call this provider."""

    @abstractmethod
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
        """Analyze sanitized diagnostic context and return structured troubleshooting findings."""
