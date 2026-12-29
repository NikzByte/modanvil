# ModAnvil Architecture

## 1. Overview & Separation of Concerns

ModAnvil follows a layered MVC/Service architecture with all application source packages organized under `src/` (`src/ui/`, `src/core/`, `src/database/`, `src/repositories/`, `src/ai/`) so the PySide6 desktop interface stays decoupled from backend logic, persistence, and external integrations.

```text
+-------------------------------------------------------------------+
|  src/ui/  (PySide6 Views, Dialogs, QThreadPool Workers)           |
+-------------------------------------------------------------------+
                                |
                                v  (AppContext service container)
+-------------------------------------------------------------------+
|  src/core/  (Domain Services & Orchestration)                     |
|  - instance_manager    - mod_scanner        - metadata_parser     |
|  - version_resolver    - mod_manager        - backup_manager      |
|  - dependency_resolver - update_manager     - cleanup_manager     |
|  - log_analyzer        - diagnostic_engine  - repair_manager      |
+-------------------------------------------------------------------+
        |                       |                       |
        v                       v                       v
+-----------------+   +-------------------+   +---------------------+
| src/database/   |   | src/repositories/ |   | src/ai/             |
| SQLite (9 tbls) |   | BaseModRepository |   | BaseAIProvider      |
| + Dataclasses   |   | -> Modrinth API   |   | -> Gemini / Proxy   |
+-----------------+   +-------------------+   +---------------------+
```

## 2. Module Responsibilities

- **`core/paths.py`**: Resolves both bundled read-only resources (`sys._MEIPASS` compatible for PyInstaller) and writable user data directories (`%LOCALAPPDATA%\ModAnvil` on Windows), plus `is_subpath()` path-containment validation.
- **`database/database_manager.py` & `database/models.py`**: Thread-safe SQLite access using per-operation context-managed connections with `WAL` mode and `PRAGMA foreign_keys = ON`. Stores 9 normalized tables scoped by `instance_id`:
  - `instances`, `mods`, `mod_dependencies`, `installation_history`, `scan_history`, `diagnostic_reports`, `repair_history`, `backup_records`, `settings`.
- **`core/instance_manager.py`**: Uses a pluggable `BaseInstanceDetector` abstraction (`DefaultMinecraftDetector` for `.minecraft/launcher_profiles.json` + `versions/<id>/<id>.json`, plus manual directory registration). Future launchers (Prism Launcher, Modrinth App, CurseForge) can register additional `BaseInstanceDetector` subclasses via `InstanceManager.register_detector()`.
- **`core/metadata_parser.py`**: Inspects `.jar` and `.jar.disabled` archives strictly via Python `zipfile` in memory with size caps and path-traversal guards. Never executes JARs. Supports `fabric.mod.json`, `META-INF/mods.toml`, `META-INF/neoforge.mods.toml`, `quilt.mod.json`, `META-INF/MANIFEST.MF` (`${file.jarVersion}`), `provides` aliases, and nested Jar-in-Jar descriptors.
- **`core/version_resolver.py`**: Implements loader-specific comparison and constraint matching: Fabric/Quilt SemVer predicates (`>=`, `<=`, `^`, `~`, `x`, `||`, space-AND) and Forge/NeoForge Maven version ranges (`[1.20.1,1.21)`, `[47,)`, unions).
- **`core/mod_scanner.py`**: Scans an instance's `mods/` folder and flags corrupted archives, duplicate JAR hashes, duplicate mod IDs, wrong mod loaders, incompatible Minecraft versions, missing/disabled required dependencies, incompatible dependency versions, and explicit mod incompatibilities.
- **`repositories/base_repository.py` & `repositories/modrinth_repository.py`**: Provider abstraction over Modrinth v2 API with descriptive `User-Agent`, retry/rate-limit handling, HTTPS + CDN host allowlist validation, filename sanitization, and streaming SHA-512/SHA-1 verification. Additional providers (e.g., CurseForge when API permissions are configured) implement `BaseModRepository`.
- **`core/backup_manager.py`**: Enforces safety boundaries so file operations never leave the active instance's `mods/` folder or ModAnvil's backup directory (never touching `saves/`, `screenshots/`, or `resourcepacks/`). Detects running Minecraft/Java processes via `psutil` and manages timestamped backup/quarantine batches with restore support.
- **`core/dependency_resolver.py`**: Builds a previewable `InstallPlan` recursively resolving required dependencies, separating optional/recommended dependencies (never auto-installed), detecting cycles and version conflicts, and applying installations transactionally (stage & verify all -> backup replaced -> move -> rescan, with automatic rollback on failure).
- **`core/log_analyzer.py` & `resources/error_patterns.json`**: Discovers `logs/latest.log`, `.log`/`.log.gz`, and `crash-reports/*.txt`; parses Fabric/Forge/NeoForge dependency resolution blocks and 14+ error categories. Separates **Confirmed** errors from **Suspected** causes and never blames a mod solely for appearing in a stack trace.
- **`ai/base_provider.py`, `ai/prompts.py`, `ai/gemini_provider.py`**: Optional structured JSON troubleshooting via `google-genai` + Pydantic schema. `redact_sensitive_text()` strips local user paths, OS usernames, IPs, emails, API keys, and Minecraft session tokens before sending minimal context. Completely optional; rule-based troubleshooting works offline without an API key.
- **`core/repair_manager.py`**: Translates confirmed/suspected findings and AI proposals strictly into 6 predefined, reversible operations (`disable_mod`, `install_missing_dependency`, `replace_incompatible_version`, `restore_previous_version`, `quarantine_duplicate_mod`, `update_mod`). Rejects any non-predefined action, never runs shell commands, backs up before changing files, rescans afterward, and supports one-click rollback.
- **`core/update_manager.py`**: Matches mods via SHA-512 hashes and stored project IDs, checks compatible updates respecting MC version, loader, and dependencies, previews changes, updates transactionally with backups, and rolls back automatically on failure or manually on demand.
- **`core/cleanup_manager.py`**: Uses graph reachability (BFS from all `user_explicit`, `preexisting_unknown`, and `is_protected` root mods) to find `auto_dependency` mods no longer required by any remaining mod, protecting shared and transitive dependencies and never flagging mods based on filename keywords (`library`, `core`, `api`).

## 3. Background Processing Model

All network, disk-scanning, download, resolution, update, log-analysis, AI, and repair operations run on Qt's `QThreadPool` via `ui/workers.py` (`FunctionWorker` + `WorkerSignals` + `CancellationToken`), keeping the desktop UI responsive with status bar progress updates and clean error reporting.
