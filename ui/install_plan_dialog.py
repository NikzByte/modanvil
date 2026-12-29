"""Installation plan confirmation dialog displaying required deps, optional deps, and conflicts."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialogButtonBox,
    QGroupBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from database.models import InstallOrigin, InstallPlan, RepoProject, RepoVersion
from ui.dialogs import FramelessDialog


class InstallPlanDialog(FramelessDialog):
    """Presents a preview of mods & dependencies to install and asks for explicit approval."""

    def __init__(self, plan: InstallPlan, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            f"Installation Plan — {plan.target_project.title}",
            icon_name="download",
            parent=parent,
        )
        self.plan = plan
        self._optional_checks: list[tuple[QCheckBox, RepoProject, RepoVersion]] = []
        self.set_dialog_min_size(620, 520)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = self.body_layout
        layout.setSpacing(10)

        header = QLabel(
            f"Target Mod: {self.plan.target_project.title} ({self.plan.target_version.version_number})"
        )
        header.setObjectName("SectionTitle")
        layout.addWidget(header)

        # Planned installations
        install_group = QGroupBox(f"Mods & Required Dependencies to Install ({len(self.plan.to_install)})")
        ig_layout = QVBoxLayout(install_group)
        install_list = QListWidget()
        for item in self.plan.to_install:
            tag = "[TARGET]" if item.origin == InstallOrigin.USER_EXPLICIT else "[REQUIRED DEP]"
            replace_note = f" (replaces v{item.replaces_version})" if item.replaces_file else ""
            install_list.addItem(
                f"{tag} {item.project.title} v{item.version.version_number} — {item.file.filename}{replace_note}\n"
                f"    Reason: {item.reason}"
            )
        ig_layout.addWidget(install_list)
        layout.addWidget(install_group, 2)

        # Already satisfied
        if self.plan.already_satisfied:
            sat_group = QGroupBox("Already Installed Dependencies")
            sg_layout = QVBoxLayout(sat_group)
            sat_list = QListWidget()
            sat_list.setMaximumHeight(85)
            for s in self.plan.already_satisfied:
                sat_list.addItem(s)
            sg_layout.addWidget(sat_list)
            layout.addWidget(sat_group)

        # Optional / recommended dependencies (unchecked by default!)
        if self.plan.optional_dependencies:
            opt_group = QGroupBox("Optional / Recommended Dependencies (Not Installed Automatically)")
            og_layout = QVBoxLayout(opt_group)
            for opt_proj, opt_ver, kind in self.plan.optional_dependencies:
                if opt_ver is not None and opt_ver.primary_file is not None:
                    cb = QCheckBox(
                        f"[{kind.value.upper()}] {opt_proj.title} (v{opt_ver.version_number}) — {opt_proj.description[:80]}"
                    )
                    cb.setChecked(False)
                    og_layout.addWidget(cb)
                    self._optional_checks.append((cb, opt_proj, opt_ver))
                else:
                    lbl = QLabel(
                        f"[{kind.value.upper()}] {opt_proj.title} — no compatible version available"
                    )
                    lbl.setObjectName("MutedLabel")
                    og_layout.addWidget(lbl)
            layout.addWidget(opt_group)

        # Conflicts & Warnings
        if self.plan.conflicts or self.plan.warnings:
            conf_group = QGroupBox("Conflicts & Warnings")
            cg_layout = QVBoxLayout(conf_group)
            conf_list = QListWidget()
            conf_list.setMaximumHeight(120)
            for c in self.plan.conflicts:
                conf_list.addItem(QListWidgetItem(f"[{c.conflict_type.upper()}] {c.message}"))
            for w in self.plan.warnings:
                conf_list.addItem(QListWidgetItem(f"[WARNING] {w}"))
            cg_layout.addWidget(conf_list)
            layout.addWidget(conf_group)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        if ok_btn is not None:
            ok_btn.setText("Confirm && Install")
            ok_btn.setObjectName("PrimaryButton")
            if self.plan.has_blocking_conflicts:
                ok_btn.setEnabled(False)
                ok_btn.setToolTip("Resolve blocking dependency conflicts before installing.")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_selected_optional(self) -> list[tuple[RepoProject, RepoVersion]]:
        return [
            (proj, ver)
            for cb, proj, ver in self._optional_checks
            if cb.isChecked()
        ]
