import os
from typing import Optional, Dict, Any, List

from PyQt6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QProgressBar,
    QFrame,
    QScrollArea,
    QWidget,
    QFileDialog,
    QMessageBox,
    QMenu,
    QApplication,
)
from PyQt6.QtCore import Qt, QUrl, QTimer, QSize, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QAction

from opening_fenix.core.translation import tr_ui
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import COLORS, set_consistent_icon, get_tooltip_style, get_cloud_sync_icon
from opening_fenix.core.services.cloud_sync_service import CloudSyncService, format_relative_time
from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
from opening_fenix.core.threads import CloudSyncThread


class CloudSyncProgressDialog(QDialog):
    """
    Modern non-blocking progress dialog backed by CloudSyncThread.
    Used for startup sync, shutdown push, manual sync, and initial cloud folder connection
    so the application never looks frozen or exits silently before pushing snapshots.
    """

    def __init__(
        self,
        direction: str = "both",
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        set_consistent_icon(self)
        self.direction = direction
        self.summary: Dict[str, Any] = {}
        self._worker: Optional[CloudSyncThread] = None

        self.setWindowTitle(title or tr_ui("cloud_sync.progress_title", "Cloud-Synchronisation"))
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.CustomizeWindowHint
            | Qt.WindowType.WindowTitleHint
        )
        self.setModal(True)
        self.setFixedWidth(scale(440))
        self.setStyleSheet(f"""
            QDialog {{
                background-color: #ffffff;
                border: 1px solid #cbd5e1;
                border-radius: {scale(12)}px;
            }}
            QLabel {{
                color: #0f172a;
                background: transparent;
            }}
            QProgressBar {{
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                background-color: #f1f5f9;
                height: {scale(12)}px;
                text-align: center;
            }}
            QProgressBar::chunk {{
                background-color: {COLORS.get('burnt_orange', '#d35400')};
                border-radius: {scale(5)}px;
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(24), scale(20), scale(24), scale(20))
        layout.setSpacing(scale(12))

        lbl_header = QLabel(title or tr_ui("cloud_sync.progress_title", "☁️ Cloud-Synchronisation"))
        lbl_header.setStyleSheet(f"font-size: {scale(16)}px; font-weight: 700; color: #0f172a;")
        layout.addWidget(lbl_header)

        self.lbl_status = QLabel(
            subtitle
            or tr_ui("cloud_sync.progress_starting", "Synchronisiere Daten mit dem Cloud-Ordner...")
        )
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(f"font-size: {scale(12)}px; color: #475569;")
        layout.addWidget(self.lbl_status)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)  # Indeterminate until first progress tick
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)

    def run_sync(self) -> Dict[str, Any]:
        """Starts the worker thread and executes the dialog until completion."""
        self._worker = CloudSyncThread(direction=self.direction, parent=self)
        self._worker.progress_signal.connect(self._on_progress)
        self._worker.finished_signal.connect(self._on_finished)
        QTimer.singleShot(10, self._worker.start)
        self.exec()
        return self.summary

    def _on_progress(self, msg: str, cur: int, tot: int) -> None:
        if msg:
            self.lbl_status.setText(msg)
        if tot > 0:
            self.progress.setRange(0, tot)
            self.progress.setValue(min(cur, tot))

    def _on_finished(self, summary: dict) -> None:
        self.summary = summary or {}
        CloudSyncManager.instance().refresh_status(syncing=False)
        self.accept()


def run_sync_with_progress(
    direction: str = "both",
    title: Optional[str] = None,
    subtitle: Optional[str] = None,
    parent=None,
) -> Dict[str, Any]:
    """Convenience helper to run CloudSyncService.sync_now inside CloudSyncProgressDialog."""
    dlg = CloudSyncProgressDialog(direction=direction, title=title, subtitle=subtitle, parent=parent)
    return dlg.run_sync()


def _secondary_btn_style() -> str:
    return (
        f"QPushButton {{ background: #ffffff; color: #334155; border: 1px solid #cbd5e1; "
        f"border-radius: {scale(7)}px; padding: {scale(6)}px {scale(14)}px; font-weight: 600; }}"
        f"QPushButton:hover {{ background: #f1f5f9; border-color: #94a3b8; }}"
        f"QPushButton:pressed {{ background: #e2e8f0; }}"
    )


def _primary_btn_style() -> str:
    return (
        f"QPushButton {{ background: {COLORS.get('burnt_orange', '#d35400')}; color: white; "
        f"border: none; border-radius: {scale(8)}px; font-weight: 700; padding: {scale(6)}px {scale(18)}px; }}"
        f"QPushButton:hover {{ background: #e67e22; }}"
        f"QPushButton:pressed {{ background: #c04a00; }}"
    )


def _configure_sync_scroll(scroll: QScrollArea, content: QWidget) -> None:
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setStyleSheet("QScrollArea { background-color: #f8fafc; border: none; }")
    content.setObjectName("SyncScrollContent")
    content.setStyleSheet("#SyncScrollContent { background-color: #f8fafc; }")


def _format_diff_highlights(kind: str, diff: Dict[str, Any]) -> List[str]:
    """Formats concise human-readable diff highlights for CloudSyncDecisionDialog."""
    if not diff:
        return []
    parts: List[str] = []
    if kind == "repertoire":
        c_only = int(diff.get("only_in_cloud") or 0)
        l_only = int(diff.get("only_in_local") or 0)
        lvl = int(diff.get("level_diffs") or 0)
        comm = int(diff.get("comment_diffs") or 0)
        if c_only:
            parts.append(tr_ui("cloud_sync.diff_repo_more_cloud", "+{count} Züge nur in der Cloud", count=c_only))
        if l_only:
            parts.append(tr_ui("cloud_sync.diff_repo_more_local", "+{count} Züge nur auf diesem Gerät", count=l_only))
        if lvl:
            parts.append(tr_ui("cloud_sync.diff_repo_level_diffs", "{count} unterschiedliche Level-Zuweisungen", count=lvl))
        if comm:
            parts.append(tr_ui("cloud_sync.diff_repo_comment_diffs", "{count} geänderte Kommentare", count=comm))
        if not parts:
            parts.append(tr_ui("cloud_sync.diff_summary_none", "Metadaten oder Einstellungen weichen ab (gleiche Zuganzahl)"))
    return parts


class CloudSyncConflictDialog(QDialog):
    """
    Clear, actionable conflict resolution dialog shown whenever:
    - A repertoire had simultaneous offline edits on two devices (lets user Keep Cloud or Restore Local Backup)
    - A profile was automatically smart-merged (reassures user nothing was lost)
    - Google Drive / OneDrive conflict duplicate files (e.g. sync_manifest (1).json) were detected
    """

    def __init__(
        self,
        conflicts: Optional[List[Dict[str, Any]]] = None,
        merged_profiles: Optional[List[str]] = None,
        provider_conflict_files: Optional[List[str]] = None,
        parent=None,
    ):
        super().__init__(parent)
        set_consistent_icon(self)
        self.conflicts = list(conflicts or [])
        self.merged_profiles = list(merged_profiles or [])
        self.provider_conflict_files = list(provider_conflict_files or [])
        self.restored_repertoires: List[str] = []

        self.setWindowTitle(tr_ui("cloud_sync.conflict_title", "Cloud-Sync Hinweise & Konflikte"))
        self.setMinimumWidth(scale(600))
        self.setMaximumHeight(scale(640))
        self.setStyleSheet("""
            QDialog { background-color: #f8fafc; }
            QLabel { color: #0f172a; background: transparent; border: none; }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(scale(22), scale(20), scale(22), scale(18))
        root.setSpacing(scale(14))

        hdr = QLabel(tr_ui("cloud_sync.conflict_header", "☁️ Cloud-Synchronisation: Hinweise"))
        hdr.setStyleSheet(f"font-size: {scale(17)}px; font-weight: 700; color: #0f172a;")
        root.addWidget(hdr)

        scroll = QScrollArea()
        content = QWidget()
        _configure_sync_scroll(scroll, content)
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, scale(4), 0)
        v.setSpacing(scale(12))

        # 1. Repertoire conflicts (cloud won + local backup saved)
        repo_conflicts = [c for c in self.conflicts if c.get("kind") == "repertoire"]
        if repo_conflicts:
            sec_lbl = QLabel(
                tr_ui(
                    "cloud_sync.conflict_repos_intro",
                    "Folgende Repertoires wurden auf zwei Geräten gleichzeitig geändert. "
                    "Die Cloud-Version wurde übernommen und deine lokale Version sicher als Backup gespeichert:",
                )
            )
            sec_lbl.setWordWrap(True)
            sec_lbl.setStyleSheet(f"font-size: {scale(12)}px; color: #334155;")
            v.addWidget(sec_lbl)

            for c in repo_conflicts:
                card = QFrame()
                card.setObjectName("ConflictCardWarn")
                card.setStyleSheet(
                    f"#ConflictCardWarn {{ background: #fffbeb; border: 1px solid #fcd34d; border-radius: {scale(8)}px; }}"
                )
                cl = QVBoxLayout(card)
                cl.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
                cl.setSpacing(scale(8))

                name = c.get("name", "")
                dev = c.get("cloud_updated_by") or "?"
                rel_t = format_relative_time(c.get("cloud_updated_at"))
                title_lbl = QLabel(f"📚 <b>{name}</b>  •  Cloud: {dev} ({rel_t})")
                title_lbl.setWordWrap(True)
                title_lbl.setStyleSheet(f"font-size: {scale(13)}px; color: #92400e;")
                cl.addWidget(title_lbl)

                btn_row = QHBoxLayout()
                status_lbl = QLabel(
                    tr_ui("cloud_sync.conflict_status_cloud_active", "Aktuell aktiv: Cloud-Version (Lokales Backup gespeichert)")
                )
                status_lbl.setStyleSheet(f"font-size: {scale(11)}px; color: #78350f;")
                btn_row.addWidget(status_lbl, 1)

                bk_path = c.get("backup_path")
                if bk_path and os.path.isfile(bk_path):
                    btn_restore = QPushButton(
                        tr_ui("cloud_sync.btn_restore_local", "↩️ Meine lokale Version wiederherstellen")
                    )
                    btn_restore.setMinimumHeight(scale(32))
                    btn_restore.setStyleSheet(
                        f"QPushButton {{ background: #ffffff; border: 1px solid #d97706; color: #92400e; "
                        f"border-radius: {scale(6)}px; padding: {scale(4)}px {scale(10)}px; font-weight: 600; }}"
                        f"QPushButton:hover {{ background: #fef3c7; }}"
                    )
                    btn_restore.clicked.connect(
                        lambda _=False, r=name, bp=bk_path, b=btn_restore, sl=status_lbl: self._restore_local(r, bp, b, sl)
                    )
                    btn_row.addWidget(btn_restore)
                cl.addLayout(btn_row)
                v.addWidget(card)

        # 2. Smart-merged profiles notice
        merged_list = list(self.merged_profiles) or [
            c.get("name") for c in self.conflicts if c.get("kind") == "profile" and c.get("resolution") == "auto_merged"
        ]
        if merged_list:
            m_card = QFrame()
            m_card.setObjectName("ConflictCardMerged")
            m_card.setStyleSheet(
                f"#ConflictCardMerged {{ background: #f0fdf4; border: 1px solid #86efac; border-radius: {scale(8)}px; }}"
            )
            ml = QVBoxLayout(m_card)
            ml.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
            ml.setSpacing(scale(6))
            m_lbl = QLabel(
                tr_ui(
                    "cloud_sync.profiles_merged_msg",
                    "✅ <b>Profile automatisch zusammengeführt ({profiles}):</b><br>"
                    "Offline-Trainingsfortschritte von beiden Geräten wurden verlustfrei kombiniert "
                    "(zusätzlich wurde ein Sicherheits-Backup angelegt).",
                    profiles=", ".join(merged_list),
                )
            )
            m_lbl.setWordWrap(True)
            m_lbl.setStyleSheet(f"font-size: {scale(12)}px; color: #166534;")
            ml.addWidget(m_lbl)
            v.addWidget(m_card)

        # 3. Cloud provider conflict duplicate files
        if self.provider_conflict_files:
            p_card = QFrame()
            p_card.setObjectName("ConflictCardError")
            p_card.setStyleSheet(
                f"#ConflictCardError {{ background: #fef2f2; border: 1px solid #fca5a5; border-radius: {scale(8)}px; }}"
            )
            pl = QVBoxLayout(p_card)
            pl.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
            pl.setSpacing(scale(8))
            files_preview = "<br>".join(f"• {f}" for f in self.provider_conflict_files[:8])
            p_lbl = QLabel(
                tr_ui(
                    "cloud_sync.provider_conflicts_msg",
                    "⚠️ <b>Cloud-Konfliktdateien erkannt (Google Drive / OneDrive):</b><br>"
                    "Dein Cloud-Dienst hat Konfliktkopien angelegt. Bitte prüfe/entferne sie im Cloud-Ordner:<br>{files}",
                    files=files_preview,
                )
            )
            p_lbl.setWordWrap(True)
            p_lbl.setStyleSheet(f"font-size: {scale(12)}px; color: #991b1b;")
            pl.addWidget(p_lbl)

            btn_open = QPushButton(tr_ui("settings.storage_btn_open_cloud", "📁 Cloud-Ordner öffnen"))
            btn_open.setFixedHeight(scale(32))
            btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_open.setStyleSheet(_secondary_btn_style())
            btn_open.clicked.connect(self._open_cloud_folder)
            pl.addWidget(btn_open, alignment=Qt.AlignmentFlag.AlignLeft)
            v.addWidget(p_card)

        v.addStretch()
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        btn_close = QPushButton(tr_ui("common.ok", "OK"))
        btn_close.setMinimumHeight(scale(38))
        btn_close.setMinimumWidth(scale(120))
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setStyleSheet(_primary_btn_style())
        btn_close.clicked.connect(self.accept)
        h_foot = QHBoxLayout()
        h_foot.addStretch()
        h_foot.addWidget(btn_close)
        root.addLayout(h_foot)

    def _restore_local(self, repo_name: str, backup_path: str, btn: QPushButton, status_lbl: QLabel) -> None:
        btn.setEnabled(False)
        QApplication.processEvents()
        ok, msg = CloudSyncService.restore_repertoire_conflict_backup(repo_name, backup_path)
        if ok:
            self.restored_repertoires.append(repo_name)
            status_lbl.setText(
                tr_ui("cloud_sync.conflict_restored_local", "✅ Lokale Version wiederhergestellt & in Cloud hochgeladen.")
            )
            status_lbl.setStyleSheet(f"font-size: {scale(11)}px; color: #166534; font-weight: 600;")
            btn.setText(tr_ui("cloud_sync.btn_restored", "✓ Wiederhergestellt"))
        else:
            btn.setEnabled(True)
            QMessageBox.warning(self, tr_ui("common.error", "Fehler"), str(msg))

    def _open_cloud_folder(self) -> None:
        c_dir = CloudSyncService.get_cloud_dir()
        if c_dir and os.path.exists(c_dir):
            QDesktopServices.openUrl(QUrl.fromLocalFile(c_dir))


class CloudFolderSetupDialog(QDialog):
    """
    1-Click Cloud Sync Setup Dialog with auto-detection of Google Drive, OneDrive,
    Dropbox, iCloud Drive, and Nextcloud, plus manual folder browsing.
    Usable from both LoginDialog (fresh second PC!) and Settings -> Storage.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.selected_folder: Optional[str] = None
        self.setWindowTitle(tr_ui("cloud_sync.setup_title", "☁️ Cloud-Ordner verbinden"))
        self.setMinimumWidth(scale(540))
        self.setStyleSheet("""
            QDialog { background-color: #f8fafc; }
            QLabel { color: #0f172a; background: transparent; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(22), scale(20), scale(22), scale(18))
        layout.setSpacing(scale(12))

        lbl_title = QLabel(tr_ui("cloud_sync.setup_header", "☁️ Cloud-Synchronisation einrichten"))
        lbl_title.setStyleSheet(f"font-size: {scale(17)}px; font-weight: 700; color: #0f172a;")
        layout.addWidget(lbl_title)

        lbl_sub = QLabel(
            tr_ui(
                "cloud_sync.setup_subtitle",
                "Wähle einen erkannten Cloud-Ordner (Google Drive, OneDrive, Dropbox) oder wähle manuell einen eigenen Ordner. "
                "Bestehende Repertoires & Profile werden automatisch abgeglichen.",
            )
        )
        lbl_sub.setWordWrap(True)
        lbl_sub.setStyleSheet(f"font-size: {scale(12)}px; color: #475569;")
        layout.addWidget(lbl_sub)

        detected = CloudSyncService.detect_cloud_folders()
        if detected:
            lbl_det = QLabel(tr_ui("cloud_sync.detected_providers", "Erkannte Cloud-Ordner auf diesem Gerät:"))
            lbl_det.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 700; color: #334155;")
            layout.addWidget(lbl_det)

            for entry in detected:
                card = QPushButton()
                card.setCursor(Qt.CursorShape.PointingHandCursor)
                card.setMinimumHeight(scale(64))
                provider = entry["provider"]
                icon = entry["icon"]
                suggested = entry["suggested_path"]
                if entry["has_existing_sync"]:
                    badge = tr_ui(
                        "cloud_sync.existing_data_badge",
                        "✨ Vorhandene Daten gefunden ({repos} Repertoires, {profs} Profile)",
                        repos=entry["repertoire_count"],
                        profs=entry["profile_count"],
                    )
                    card_text = f"{icon}  {provider}  —  {badge}\n     {suggested}"
                    border_col = "#16a34a"
                    bg_col = "#f0fdf4"
                    hover_col = "#dcfce7"
                else:
                    card_text = f"{icon}  {provider}\n     {suggested}"
                    border_col = "#cbd5e1"
                    bg_col = "#ffffff"
                    hover_col = "#f1f5f9"

                card.setText(card_text)
                card.setStyleSheet(f"""
                    QPushButton {{
                        text-align: left;
                        padding: {scale(10)}px {scale(14)}px;
                        background-color: {bg_col};
                        border: 1px solid {border_col};
                        border-radius: {scale(9)}px;
                        color: #0f172a;
                        font-size: {scale(12)}px;
                        font-weight: 600;
                    }}
                    QPushButton:hover {{
                        background-color: {hover_col};
                        border-color: {COLORS.get('burnt_orange', '#d35400')};
                    }}
                """)
                card.clicked.connect(lambda _=False, p=suggested: self._pick_folder(p))
                layout.addWidget(card)
        else:
            lbl_none = QLabel(
                tr_ui(
                    "cloud_sync.no_providers_detected",
                    "Keine Standard-Cloud-Ordner automatisch erkannt. Wähle unten einfach manuell einen Ordner aus.",
                )
            )
            lbl_none.setWordWrap(True)
            lbl_none.setStyleSheet(
                f"background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: {scale(8)}px; "
                f"padding: {scale(10)}px; font-size: {scale(12)}px; color: #475569;"
            )
            layout.addWidget(lbl_none)

        h_actions = QHBoxLayout()
        h_actions.setSpacing(scale(10))

        btn_browse = QPushButton(tr_ui("cloud_sync.btn_browse_custom", "📁 Anderen Ordner wählen..."))
        btn_browse.setMinimumHeight(scale(38))
        btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_browse.setStyleSheet(_secondary_btn_style())
        btn_browse.clicked.connect(self._browse_manual)
        h_actions.addWidget(btn_browse)

        h_actions.addStretch()

        btn_cancel = QPushButton(tr_ui("common.cancel", "Abbrechen"))
        btn_cancel.setMinimumHeight(scale(38))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.setStyleSheet(_secondary_btn_style())
        btn_cancel.clicked.connect(self.reject)
        h_actions.addWidget(btn_cancel)
        layout.addLayout(h_actions)

    def _pick_folder(self, folder_path: str) -> None:
        self.selected_folder = os.path.abspath(folder_path)
        self.accept()

    def _browse_manual(self) -> None:
        start_dir = CloudSyncService.get_configured_cloud_dir() or os.path.expanduser("~")
        chosen = QFileDialog.getExistingDirectory(
            self,
            tr_ui("settings.storage_title", "📁 Cloud-Sync-Ordner wählen"),
            start_dir,
        )
        if chosen:
            self._pick_folder(chosen)


class CloudSyncStatusPill(QPushButton):
    """
    Subtle, theme-matched Cloud Sync indicator for MainWindow & CreatorWindow.
    - `icon_only=True` (MainWindow): 40x40 flat circular icon matching btn_settings (⚙️),
      sits inside the top-right GlassPill with zero distracting colors.
    - `icon_only=False` (CreatorWindow): neutral GlassPill button matching Resources/Statistics.
    Automatically hides when Cloud Sync is not configured.
    """

    open_settings_requested = pyqtSignal()
    sync_now_requested = pyqtSignal()

    def __init__(self, parent=None, compact_height: int = 40, icon_only: bool = False):
        super().__init__(parent)
        self._compact_height = compact_height
        self._icon_only = icon_only
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if icon_only:
            self.setFixedSize(scale(compact_height), scale(compact_height))
        else:
            self.setFixedHeight(scale(compact_height))
            self.setProperty("class", "GlassPill")
        self.setFlat(True)
        self.clicked.connect(self._show_menu)

        self._mgr = CloudSyncManager.instance()
        self._mgr.status_changed.connect(self.apply_status)
        self.apply_status(self._mgr.get_ui_status_snapshot())

    def apply_status(self, info: Dict[str, Any]) -> None:
        configured = info.get("configured", False)
        self.setVisible(bool(configured))
        if not configured:
            return

        state = info.get("state", "synced")
        rel = info.get("last_sync_rel") or tr_ui("settings.cloud_status_ready", "Bereit")
        dev = info.get("last_sync_device") or ""
        cloud_dir = info.get("cloud_dir") or ""

        icon_px = 20 if self._icon_only else 18
        self.setIconSize(QSize(scale(icon_px), scale(icon_px)))

        # Calm, non-distracting palette matching the settings gear (#a49dae) & warm brown text
        brown_fg = COLORS.get("brown_text", "#3e2723")
        muted_neutral = "#9b93a6"

        if state == "syncing":
            text = "" if self._icon_only else " " + tr_ui("cloud_sync.pill_syncing", "Sync...").replace("☁️", "").strip()
            icon_color = "#64748b"
            fg = brown_fg
            icon_state = "syncing"
            tip = tr_ui("cloud_sync.tip_syncing", "Cloud-Synchronisation läuft...")
        elif state == "offline":
            text = "" if self._icon_only else " " + tr_ui("cloud_sync.pill_offline", "Offline").replace("☁️", "").strip()
            icon_color = "#b45309"
            fg = "#92400e"
            icon_state = "offline"
            tip = tr_ui(
                "cloud_sync.tip_offline",
                "Cloud-Ordner aktuell nicht erreichbar ({path}).\n"
                "Du arbeitest sicher im lokalen Arbeitsordner — es wird automatisch synchronisiert, sobald der Ordner wieder verfügbar ist.",
                path=cloud_dir,
            )
        elif state in ("warning", "other_device"):
            text = "" if self._icon_only else " Sync"
            icon_color = "#b91c1c" if state == "warning" else "#a16207"
            fg = icon_color
            icon_state = state
            if state == "other_device":
                other_dev = (info.get("other_active_session") or {}).get("device_name", "?")
                tip = tr_ui(
                    "cloud_sync.tip_other_device",
                    "Anderes Gerät aktiv: {device}\nKlicken für Optionen & Einstellungen.",
                    device=other_dev,
                )
            else:
                errs = info.get("last_errors") or info.get("provider_conflict_files") or []
                tip = tr_ui(
                    "cloud_sync.tip_warning",
                    "Cloud-Sync Hinweis:\n{details}\nKlicken für Details.",
                    details="\n".join(str(e) for e in errs[:3]),
                )
        else:
            text = "" if self._icon_only else " Sync"
            icon_color = muted_neutral
            fg = brown_fg
            icon_state = "synced"
            dev_str = f" ({dev})" if dev else ""
            tip = tr_ui(
                "cloud_sync.tip_synced",
                "Sicherer Cloud-Sync aktiv\nLetzte Synchronisation: {rel}{dev}\nOrdner: {path}\nKlicken für Sync & Einstellungen.",
                rel=rel,
                dev=dev_str,
                path=cloud_dir,
            )

        self.setIcon(get_cloud_sync_icon(icon_state, size=icon_px, color=icon_color))
        self.setText(text)
        self.setToolTip(tip)

        if self._icon_only:
            self.setStyleSheet(f"""
                QPushButton {{
                    border: none;
                    background: transparent;
                    border-radius: {scale(self._compact_height // 2)}px;
                    padding: 0px;
                }}
                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.7);
                }}
                {get_tooltip_style()}
            """)
        else:
            self.setStyleSheet(f"""
                QPushButton {{
                    font-weight: bold;
                    color: {fg};
                    background-color: {COLORS.get('glass_bg', 'rgba(255, 255, 255, 0.55)')};
                    border: 1px solid {COLORS.get('glass_border', 'rgba(255, 255, 255, 0.75)')};
                    border-radius: {scale(15)}px;
                    padding: 0px {scale(14)}px;
                    font-size: {scale(13)}px;
                }}
                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.78);
                }}
                {get_tooltip_style()}
            """)

    def _show_menu(self) -> None:
        menu = QMenu(self)
        act_sync = QAction(tr_ui("settings.storage_btn_sync_now", "🔄 Jetzt synchronisieren"), self)
        act_sync.setEnabled(CloudSyncService.is_enabled() and not self._mgr.is_syncing())
        act_sync.triggered.connect(self._on_sync_clicked)
        menu.addAction(act_sync)

        act_folder = QAction(tr_ui("settings.storage_btn_open_cloud", "📁 Cloud-Ordner öffnen"), self)
        act_folder.setEnabled(CloudSyncService.is_enabled())
        act_folder.triggered.connect(self._open_cloud_folder)
        menu.addAction(act_folder)

        menu.addSeparator()
        act_settings = QAction(tr_ui("cloud_sync.menu_open_settings", "⚙️ Cloud-Sync Einstellungen..."), self)
        act_settings.triggered.connect(self.open_settings_requested.emit)
        menu.addAction(act_settings)

        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def _on_sync_clicked(self) -> None:
        self.sync_now_requested.emit()
        self._mgr.trigger_sync(direction="both")

    def _open_cloud_folder(self) -> None:
        c_dir = CloudSyncService.get_cloud_dir()
        if c_dir and os.path.exists(c_dir):
            QDesktopServices.openUrl(QUrl.fromLocalFile(c_dir))


def _format_item_timestamp(iso_str: Optional[str]) -> str:
    if not iso_str:
        return "—"
    rel = format_relative_time(iso_str)
    if rel and rel != iso_str:
        return f"{rel} ({str(iso_str)[:16].replace('T', ' ')})"
    return str(iso_str)


class CloudSyncRemoteReloadDialog(QDialog):
    """
    Shown when another device pushed newer data to the cloud and this device has NO unsynced
    local changes. Always asks the user before reloading (never silently replaces open data).
    """

    def __init__(
        self,
        items: List[Dict[str, Any]],
        context: str = "live",
        parent=None,
    ):
        super().__init__(parent)
        set_consistent_icon(self)
        self.items = list(items or [])
        self.context = context  # "live" (ask to reload & restart) or "shutdown" (ask to pull after close)
        self.reload_accepted = False

        self.setWindowTitle(tr_ui("cloud_sync.remote_newer_title", "Neuere Cloud-Daten verfügbar"))
        self.setMinimumWidth(scale(540))
        self.setMaximumHeight(scale(560))
        self.setStyleSheet("""
            QDialog { background-color: #f8fafc; }
            QLabel { color: #0f172a; background: transparent; border: none; }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(scale(22), scale(20), scale(22), scale(18))
        root.setSpacing(scale(14))

        hdr = QLabel(tr_ui("cloud_sync.remote_newer_header", "☁️ Neuere Daten in der Cloud gefunden"))
        hdr.setStyleSheet(f"font-size: {scale(17)}px; font-weight: 700; color: #0f172a;")
        root.addWidget(hdr)

        intro_key = (
            "cloud_sync.remote_newer_intro_shutdown"
            if context == "shutdown"
            else "cloud_sync.remote_newer_intro_live"
        )
        intro_default = (
            "Ein anderes Gerät hat neuere Daten in die Cloud hochgeladen. "
            "Auf diesem Gerät gibt es keine ungespeicherten Änderungen — deine Cloud-Daten werden NICHT überschrieben.\n\n"
            "Möchtest du die neueren Cloud-Daten jetzt herunterladen?"
            if context == "shutdown"
            else "Ein anderes Gerät hat neuere Daten in die Cloud hochgeladen. "
            "Auf diesem Gerät gibt es keine ungespeicherten Änderungen — automatische Uploads wurden pausiert, "
            "damit nichts überschrieben wird.\n\n"
            "Möchtest du die neueren Cloud-Daten jetzt laden (Opening Fenix startet dafür kurz neu)?"
        )
        intro = QLabel(tr_ui(intro_key, intro_default))
        intro.setWordWrap(True)
        intro.setStyleSheet(f"font-size: {scale(12)}px; color: #334155;")
        root.addWidget(intro)

        scroll = QScrollArea()
        content = QWidget()
        _configure_sync_scroll(scroll, content)
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, scale(4), 0)
        v.setSpacing(scale(8))

        for it in self.items:
            card = QFrame()
            card.setObjectName("RemoteNewerCard")
            card.setStyleSheet(
                f"#RemoteNewerCard {{ background: #eff6ff; border: 1px solid #93c5fd; border-radius: {scale(8)}px; }}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(scale(14), scale(10), scale(14), scale(10))
            cl.setSpacing(scale(4))
            icon = "👤" if it.get("kind") == "profile" else "📚"
            title = QLabel(f"{icon} <b>{it.get('name', '')}</b>")
            title.setStyleSheet(f"font-size: {scale(13)}px; color: #1e3a8a;")
            cl.addWidget(title)
            meta = QLabel(
                tr_ui(
                    "cloud_sync.remote_newer_meta",
                    "Cloud: {device}  •  {time}",
                    device=it.get("cloud_updated_by") or "?",
                    time=_format_item_timestamp(it.get("cloud_updated_at")),
                )
            )
            meta.setWordWrap(True)
            meta.setStyleSheet(f"font-size: {scale(11)}px; color: #1e40af;")
            cl.addWidget(meta)
            v.addWidget(card)

        v.addStretch()
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        h_foot = QHBoxLayout()
        h_foot.addStretch()

        btn_later = QPushButton(tr_ui("cloud_sync.btn_later", "Später"))
        btn_later.setMinimumHeight(scale(36))
        btn_later.setMinimumWidth(scale(110))
        btn_later.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_later.setStyleSheet(_secondary_btn_style())
        btn_later.clicked.connect(self.reject)
        h_foot.addWidget(btn_later)

        btn_label = (
            tr_ui("cloud_sync.btn_pull_now", "☁️ Cloud-Daten jetzt laden")
            if context == "shutdown"
            else tr_ui("cloud_sync.btn_reload_now", "🔄 Jetzt neu laden")
        )
        btn_reload = QPushButton(btn_label)
        btn_reload.setMinimumHeight(scale(36))
        btn_reload.setMinimumWidth(scale(180))
        btn_reload.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reload.setStyleSheet(_primary_btn_style())
        btn_reload.clicked.connect(self._on_accept)
        h_foot.addWidget(btn_reload)
        root.addLayout(h_foot)

    def _on_accept(self) -> None:
        self.reload_accepted = True
        self.accept()


class CloudSyncDecisionDialog(QDialog):
    """
    3-way interactive conflict resolution dialog shown whenever BOTH this device and the cloud
    have unsynced changes. For each item the user chooses:
      1. Smart-Merge Both (profiles only — recommended default)
      2. Use Cloud Version (backs up local copy first)
      3. Use This Device (backs up cloud snapshot to _cloud_history first)
    """

    def __init__(
        self,
        items: List[Dict[str, Any]],
        context: str = "live",
        parent=None,
    ):
        super().__init__(parent)
        set_consistent_icon(self)
        self.items = list(items or [])
        self.context = context  # "live" (queue + restart) or "shutdown" (apply after close)
        self.choices: Dict[str, str] = {}
        self.confirmed = False

        self.setWindowTitle(tr_ui("cloud_sync.decision_title", "Cloud-Sync: Version wählen"))
        self.setMinimumWidth(scale(680))
        self.setMaximumHeight(scale(820))
        self.resize(scale(720), scale(720))
        self.setStyleSheet("""
            QDialog { background-color: #f8fafc; }
            QLabel { color: #0f172a; background: transparent; border: none; }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(scale(22), scale(20), scale(22), scale(18))
        root.setSpacing(scale(14))

        hdr = QLabel(tr_ui("cloud_sync.decision_header", "⚠️ Abweichende Versionen erkannt"))
        hdr.setStyleSheet(f"font-size: {scale(17)}px; font-weight: 700; color: #0f172a;")
        root.addWidget(hdr)

        intro = QLabel(
            tr_ui(
                "cloud_sync.decision_intro",
                "Sowohl die Cloud als auch dieses Gerät haben ungespeicherte Änderungen. "
                "Nichts wird automatisch überschrieben. Wähle für jedes Element, welche Version übernommen werden soll "
                "(vor dem Überschreiben wird automatisch ein Sicherheits-Backup erstellt):",
            )
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"font-size: {scale(12)}px; color: #334155;")
        root.addWidget(intro)

        scroll = QScrollArea()
        content = QWidget()
        _configure_sync_scroll(scroll, content)
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, scale(4), 0)
        v.setSpacing(scale(12))

        from opening_fenix.core.services.cloud_sync_safety import (
            RESOLUTION_CLOUD,
            RESOLUTION_LOCAL,
            RESOLUTION_MERGE,
        )

        self._btn_groups: Dict[str, List[Any]] = {}

        for it in self.items:
            key = it.get("key") or f"{it.get('kind')}:{it.get('name')}"
            kind = it.get("kind", "profile")
            is_profile = kind == "profile"
            default_choice = RESOLUTION_MERGE if is_profile else RESOLUTION_CLOUD
            self.choices[key] = default_choice

            card = QFrame()
            card.setObjectName("DecisionCard")
            card.setStyleSheet(
                f"#DecisionCard {{ background: #fffbeb; border: 1px solid #fcd34d; border-radius: {scale(10)}px; }}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(scale(16), scale(14), scale(16), scale(14))
            cl.setSpacing(scale(10))

            icon = "👤" if is_profile else "📚"
            title = QLabel(f"{icon} <b>{it.get('name', '')}</b>")
            title.setStyleSheet(f"font-size: {scale(14)}px; color: #92400e; border: none; background: transparent;")
            cl.addWidget(title)

            # Side-by-side comparison box
            comp_row = QHBoxLayout()
            comp_row.setSpacing(scale(10))

            diff = it.get("diff_summary") or {}
            cloud_lines: List[str] = [_format_item_timestamp(it.get("cloud_updated_at"))]
            local_lines: List[str] = [_format_item_timestamp(it.get("local_modified_at"))]
            if is_profile:
                c_st = it.get("cloud_stats") or {}
                l_st = it.get("local_stats") or {}
                if c_st.get("reviews") or c_st.get("last_review"):
                    cloud_lines.append(
                        tr_ui(
                            "cloud_sync.decision_profile_stats",
                            "{reviews} Züge trainiert  •  Zuletzt: {last}",
                            reviews=c_st.get("reviews", 0),
                            last=_format_item_timestamp(c_st.get("last_review")),
                        )
                    )
                if l_st.get("reviews") or l_st.get("last_review"):
                    local_lines.append(
                        tr_ui(
                            "cloud_sync.decision_profile_stats",
                            "{reviews} Züge trainiert  •  Zuletzt: {last}",
                            reviews=l_st.get("reviews", 0),
                            last=_format_item_timestamp(l_st.get("last_review")),
                        )
                    )
                c_badges = []
                if diff.get("only_in_cloud"):
                    c_badges.append(tr_ui("cloud_sync.diff_profile_only", "+{count} neue Züge", count=diff["only_in_cloud"]))
                if diff.get("newer_in_cloud"):
                    c_badges.append(tr_ui("cloud_sync.diff_profile_newer", "{count} neuere Wiederholungen", count=diff["newer_in_cloud"]))
                if c_badges:
                    cloud_lines.append(f"<span style='color:#0f766e; font-weight:600;'>{'  •  '.join(c_badges)}</span>")

                l_badges = []
                if diff.get("only_in_local"):
                    l_badges.append(tr_ui("cloud_sync.diff_profile_only", "+{count} neue Züge", count=diff["only_in_local"]))
                if diff.get("newer_in_local"):
                    l_badges.append(tr_ui("cloud_sync.diff_profile_newer", "{count} neuere Wiederholungen", count=diff["newer_in_local"]))
                if l_badges:
                    local_lines.append(f"<span style='color:#0f766e; font-weight:600;'>{'  •  '.join(l_badges)}</span>")
            else:
                if diff.get("cloud_moves") is not None:
                    cloud_lines.append(
                        tr_ui("cloud_sync.diff_repo_total_moves", "{count} Züge im Repertoire", count=diff["cloud_moves"])
                    )
                if diff.get("local_moves") is not None:
                    local_lines.append(
                        tr_ui("cloud_sync.diff_repo_total_moves", "{count} Züge im Repertoire", count=diff["local_moves"])
                    )
                if diff.get("only_in_cloud"):
                    cloud_lines.append(
                        f"<span style='color:#0f766e; font-weight:600;'>"
                        + tr_ui("cloud_sync.diff_repo_more_cloud", "+{count} Züge nur in der Cloud", count=diff["only_in_cloud"])
                        + "</span>"
                    )
                if diff.get("only_in_local"):
                    local_lines.append(
                        f"<span style='color:#0f766e; font-weight:600;'>"
                        + tr_ui("cloud_sync.diff_repo_more_local", "+{count} Züge nur auf diesem Gerät", count=diff["only_in_local"])
                        + "</span>"
                    )

            c_box = QLabel(
                f"☁️ <b>Cloud ({it.get('cloud_updated_by') or '?'})</b><br>"
                + "<br>".join(cloud_lines)
            )
            c_box.setObjectName("SyncCompareBox")
            c_box.setWordWrap(True)
            c_box.setStyleSheet(
                f"#SyncCompareBox {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: {scale(7)}px; "
                f"padding: {scale(9)}px {scale(11)}px; font-size: {scale(11)}px; color: #0f172a; }}"
            )
            l_box = QLabel(
                f"💻 <b>{tr_ui('cloud_sync.this_device', 'Dieses Gerät')} ({it.get('local_device') or '?'})</b><br>"
                + "<br>".join(local_lines)
            )
            l_box.setObjectName("SyncCompareBox")
            l_box.setWordWrap(True)
            l_box.setStyleSheet(
                f"#SyncCompareBox {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: {scale(7)}px; "
                f"padding: {scale(9)}px {scale(11)}px; font-size: {scale(11)}px; color: #0f172a; }}"
            )
            comp_row.addWidget(c_box, 1)
            comp_row.addWidget(l_box, 1)
            cl.addLayout(comp_row)

            # Concise diff summary bar for repertoires (level/comment differences)
            if not is_profile and diff:
                highlights = _format_diff_highlights(kind, diff)
                if highlights:
                    diff_lbl = QLabel("🔍  " + "  •  ".join(highlights))
                    diff_lbl.setObjectName("SyncDiffBadge")
                    diff_lbl.setWordWrap(True)
                    diff_lbl.setStyleSheet(
                        f"#SyncDiffBadge {{ background: #fef3c7; color: #78350f; border: 1px solid #fde68a; "
                        f"border-radius: {scale(6)}px; padding: {scale(6)}px {scale(10)}px; font-size: {scale(11)}px; font-weight: 600; }}"
                    )
                    cl.addWidget(diff_lbl)

            # 3-way choice buttons
            btn_row = QHBoxLayout()
            btn_row.setSpacing(scale(8))
            options = []
            if is_profile:
                options.append((
                    RESOLUTION_MERGE,
                    tr_ui("cloud_sync.choice_merge", "✨ Beide zusammenführen (Empfohlen)"),
                ))
            options.append((
                RESOLUTION_CLOUD,
                tr_ui("cloud_sync.choice_cloud", "☁️ Cloud übernehmen"),
            ))
            options.append((
                RESOLUTION_LOCAL,
                tr_ui("cloud_sync.choice_local", "💻 Dieses Gerät behalten"),
            ))

            group_btns = []
            for choice_id, label in options:
                b = QPushButton(label)
                b.setCheckable(True)
                b.setMinimumHeight(scale(36))
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setChecked(choice_id == default_choice)
                b.clicked.connect(lambda _=False, k=key, cid=choice_id: self._select_choice(k, cid))
                group_btns.append((choice_id, b))
                btn_row.addWidget(b)
            self._btn_groups[key] = group_btns
            self._style_group(key)
            cl.addLayout(btn_row)
            v.addWidget(card)

        v.addStretch()
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        h_foot = QHBoxLayout()
        h_foot.addStretch()

        btn_later = QPushButton(tr_ui("cloud_sync.btn_decide_later", "Später entscheiden"))
        btn_later.setMinimumHeight(scale(36))
        btn_later.setMinimumWidth(scale(140))
        btn_later.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_later.setStyleSheet(_secondary_btn_style())
        btn_later.clicked.connect(self.reject)
        h_foot.addWidget(btn_later)

        apply_lbl = (
            tr_ui("cloud_sync.btn_apply_decision", "Auswahl anwenden")
            if context == "shutdown"
            else tr_ui("cloud_sync.btn_apply_and_restart", "Auswahl anwenden && neu starten")
        )
        btn_apply = QPushButton(apply_lbl)
        btn_apply.setMinimumHeight(scale(36))
        btn_apply.setMinimumWidth(scale(210))
        btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_apply.setStyleSheet(_primary_btn_style())
        btn_apply.clicked.connect(self._on_confirm)
        h_foot.addWidget(btn_apply)
        root.addLayout(h_foot)

    def _select_choice(self, key: str, choice_id: str) -> None:
        self.choices[key] = choice_id
        self._style_group(key)

    def _style_group(self, key: str) -> None:
        sel = self.choices.get(key)
        for cid, btn in self._btn_groups.get(key, []):
            active = cid == sel
            btn.setChecked(active)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background: #0f766e; color: white; border: 1px solid #0f766e; "
                    f"border-radius: {scale(6)}px; padding: {scale(4)}px {scale(10)}px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: #ffffff; color: #334155; border: 1px solid #cbd5e1; "
                    f"border-radius: {scale(6)}px; padding: {scale(4)}px {scale(10)}px; font-weight: 600; }}"
                    f"QPushButton:hover {{ background: #f1f5f9; }}"
                )

    def _on_confirm(self) -> None:
        self.confirmed = True
        self.accept()


class CloudHistoryDialog(QDialog):
    """Shows archived cross-device cloud snapshots (backups/_cloud_history) and lets the user restore one."""

    def __init__(self, kind: str, name: str, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.kind = kind
        self.name = name
        self.restored = False

        self.setWindowTitle(
            tr_ui("cloud_sync.history_title", "Cloud-Verlauf: {name}", name=name)
        )
        self.setMinimumWidth(scale(540))
        self.setMaximumHeight(scale(540))
        self.setStyleSheet("""
            QDialog { background-color: #f8fafc; }
            QLabel { color: #0f172a; background: transparent; border: none; }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(scale(22), scale(20), scale(22), scale(18))
        root.setSpacing(scale(12))

        hdr = QLabel(tr_ui("cloud_sync.history_header", "🕘 Vorherige Cloud-Versionen: {name}", name=name))
        hdr.setStyleSheet(f"font-size: {scale(16)}px; font-weight: 700; color: #0f172a;")
        root.addWidget(hdr)

        from opening_fenix.core.services import cloud_sync_safety as safety
        entries = safety.list_cloud_history(kind, name)

        scroll = QScrollArea()
        content = QWidget()
        _configure_sync_scroll(scroll, content)
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, scale(4), 0)
        v.setSpacing(scale(8))

        if not entries:
            lbl_empty = QLabel(
                tr_ui("cloud_sync.history_empty", "Keine vorherigen Cloud-Snapshots vorhanden.")
            )
            lbl_empty.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px; padding: {scale(12)}px;")
            v.addWidget(lbl_empty)
        else:
            for e in entries:
                card = QFrame()
                card.setObjectName("HistoryCard")
                card.setStyleSheet(
                    f"#HistoryCard {{ background: #ffffff; border: 1px solid #cbd5e1; border-radius: {scale(8)}px; }}"
                )
                cl = QHBoxLayout(card)
                cl.setContentsMargins(scale(14), scale(11), scale(14), scale(11))
                cl.setSpacing(scale(12))

                info_lbl = QLabel(
                    f"<b>{e.get('updated_by') or '?'}</b>  •  {_format_item_timestamp(e.get('updated_at'))}<br>"
                    f"<span style='color:#64748b;'>"
                    + tr_ui(
                        "cloud_sync.history_archived_meta",
                        "Gesichert am {time} durch {dev}",
                        time=_format_item_timestamp(e.get("archived_at")),
                        dev=e.get("archived_by") or "?",
                    )
                    + "</span>"
                )
                info_lbl.setWordWrap(True)
                info_lbl.setStyleSheet(f"font-size: {scale(12)}px; color: #0f172a;")
                cl.addWidget(info_lbl, 1)

                btn_restore = QPushButton(tr_ui("cloud_sync.history_btn_restore", "↩️ Wiederherstellen"))
                btn_restore.setMinimumHeight(scale(32))
                btn_restore.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_restore.setStyleSheet(_secondary_btn_style())
                btn_restore.clicked.connect(
                    lambda _=False, hp=e["path"]: self._restore(hp)
                )
                cl.addWidget(btn_restore)
                v.addWidget(card)

        v.addStretch()
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        btn_close = QPushButton(tr_ui("common.close", "Schließen"))
        btn_close.setMinimumHeight(scale(34))
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setStyleSheet(_secondary_btn_style())
        btn_close.clicked.connect(self.accept)
        h_foot = QHBoxLayout()
        h_foot.addStretch()
        h_foot.addWidget(btn_close)
        root.addLayout(h_foot)

    def _restore(self, history_path: str) -> None:
        from opening_fenix.core.services import cloud_sync_safety as safety
        reply = QMessageBox.warning(
            self,
            tr_ui("cloud_sync.history_confirm_title", "Cloud-Version wiederherstellen"),
            tr_ui(
                "cloud_sync.history_confirm_msg",
                "Möchtest du diese ältere Version von '{name}' als aktuelle Cloud-Version wiederherstellen "
                "und lokal übernehmen? (Die aktuelle Version wird vorher gesichert.)",
                name=self.name,
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        ok, reason = safety.restore_cloud_history(self.kind, self.name, history_path)
        if ok:
            # Also try pulling locally (or queue for restart if DB is locked)
            pulled_ok, pull_reason = CloudSyncService.force_pull_item(self.kind, self.name)
            if not pulled_ok and pull_reason == "file_locked":
                safety.queue_pending_resolution(self.kind, self.name, safety.RESOLUTION_CLOUD)
            self.restored = True
            QMessageBox.information(
                self,
                tr_ui("cloud_sync.history_title", "Cloud-Verlauf: {name}", name=self.name),
                tr_ui(
                    "cloud_sync.history_restored_msg",
                    "Cloud-Version erfolgreich wiederhergestellt!"
                    + ("" if pulled_ok else " (Wird beim nächsten Neustart lokal geladen.)"),
                ),
            )
            self.accept()
        else:
            QMessageBox.warning(self, tr_ui("common.error", "Fehler"), str(reason))
