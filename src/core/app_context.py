"""Application dependency container connecting UI views to backend services."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

from ai.gemini_provider import GeminiProvider
from ai.proxy_provider import (
    DEFAULT_MANAGED_PROXY_URL,
    CompositeAIProvider,
    ProxyAIProvider,
)
from core.app_updater import AppUpdater
from core.backup_manager import BackupManager
from core.cleanup_manager import CleanupManager
from core.dependency_resolver import DependencyResolver
from core.diagnostic_engine import DiagnosticEngine
from core.instance_manager import InstanceManager
from core.log_analyzer import LogAnalyzer
from core.mod_manager import ModManager
from core.mod_scanner import ModScanner
from core.paths import get_default_backup_dir, get_default_db_path, get_log_dir
from core.repair_manager import RepairManager
from core.resource_pack_manager import ResourcePackManager
from core.update_manager import UpdateManager
from database.database_manager import DatabaseManager
from database.models import MinecraftInstance, ScanResult
from repositories.modrinth_repository import ModrinthRepository

logger = logging.getLogger(__name__)


def configure_logging() -> None:
    """Configure application file + console logging cleanly."""
    log_dir = get_log_dir()
    log_file = log_dir / "modanvil.log"
    root = logging.getLogger()
    if root.handlers:
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


class AppContext:
    """Holds all backend services cleanly decoupled from Qt widgets."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        backup_dir: Optional[Path] = None,
    ) -> None:
        load_dotenv()
        configure_logging()
        self.db = DatabaseManager(db_path or get_default_db_path())
        self.app_updater = AppUpdater()
        self.instance_manager = InstanceManager(self.db)
        self.mod_scanner = ModScanner(self.db)
        self.backup_manager = BackupManager(self.db, backup_root=backup_dir)
        self.mod_repository = ModrinthRepository()
        self.mod_manager = ModManager(self.db, self.backup_manager)
        self.dependency_resolver = DependencyResolver(
            self.db, self.mod_repository, self.backup_manager, self.mod_scanner
        )
        self.log_analyzer = LogAnalyzer()
        self.personal_gemini_provider = GeminiProvider(
            api_key_getter=self.get_personal_gemini_api_key,
            model_getter=self.get_gemini_model,
        )
        self.proxy_ai_provider = ProxyAIProvider(
            proxy_url_getter=self.get_ai_proxy_url,
            model_getter=self.get_gemini_model,
            token_getter=self.get_ai_proxy_token,
        )
        self.env_gemini_provider = GeminiProvider(
            api_key_getter=self.get_env_gemini_api_key,
            model_getter=self.get_gemini_model,
        )
        self.ai_provider = CompositeAIProvider(
            personal_key_provider=self.personal_gemini_provider,
            proxy_provider=self.proxy_ai_provider,
            env_key_provider=self.env_gemini_provider,
        )
        self.diagnostic_engine = DiagnosticEngine(
            self.db, self.mod_scanner, self.log_analyzer, ai_provider=self.ai_provider
        )
        self.update_manager = UpdateManager(
            self.db, self.mod_repository, self.backup_manager, self.mod_scanner
        )
        self.repair_manager = RepairManager(
            self.db,
            self.backup_manager,
            self.mod_manager,
            self.mod_scanner,
            self.mod_repository,
            self.dependency_resolver,
            self.update_manager,
        )
        self.cleanup_manager = CleanupManager(
            self.db, self.backup_manager, self.mod_manager, self.mod_scanner
        )
        self.resource_pack_manager = ResourcePackManager(
            self.db,
            self.backup_manager,
            self.mod_repository,
        )
        self.current_scan: Optional[ScanResult] = None

    def get_active_instance(self) -> Optional[MinecraftInstance]:
        return self.instance_manager.get_active_instance()

    def get_backup_dir(self) -> Path:
        return self.backup_manager.backup_root

    def get_personal_gemini_api_key(self) -> str:
        return (self.db.get_setting("gemini_api_key") or "").strip()

    def get_env_gemini_api_key(self) -> str:
        return os.getenv("GEMINI_API_KEY", "").strip()

    def get_gemini_api_key(self) -> str:
        return self.get_personal_gemini_api_key() or self.get_env_gemini_api_key()

    def get_ai_proxy_url(self) -> str:
        from_db = (self.db.get_setting("ai_proxy_url") or "").strip()
        if from_db:
            return from_db
        from_env = os.getenv("MODANVIL_AI_PROXY_URL", "").strip()
        if from_env:
            return from_env
        return DEFAULT_MANAGED_PROXY_URL

    def get_ai_proxy_token(self) -> str:
        return (
            (self.db.get_setting("ai_proxy_token") or "").strip()
            or os.getenv("MODANVIL_PROXY_TOKEN", "").strip()
        )

    def get_gemini_model(self) -> str:
        from_db = (self.db.get_setting("gemini_model") or "").strip()
        if from_db:
            return from_db
        return os.getenv("MODANVIL_GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"

    def get_auto_check_updates(self) -> bool:
        return (self.db.get_setting("auto_check_updates", "false") or "false").lower() == "true"
