from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QAction, QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.markdown_renderer import markdown_to_github_html
from opening_fenix.core.services.engine_downloader_service import StockfishDownloaderWorker
from opening_fenix.core.services.stockfish_update_service import (
    apply_updated_engine_path_to_open_windows,
    release_running_engines_for_update,
    set_stockfish_auto_check,
    set_stockfish_snooze_period,
)
from opening_fenix.core.translation import tr_ui, tr_widget
from opening_fenix.gui.native_close_filter import (
    install_taskbar_close_filter,
    uninstall_taskbar_close_filter,
)
from opening_fenix.gui.scaling import scale, scaler
from opening_fenix.gui.styles import COLORS, get_indicator_style, set_consistent_icon


class StockfishUpdateDialog(QDialog):
    """
    Popup dialog notifying the user about a newer official Stockfish release on GitHub.
    Supports in-app download, atomic replacement, old binary cleanup, snooze, and
    permanent opt-out ("never remind again").
    """

    def __init__(self, release_info: dict, parent=None):
        super().__init__(parent)
        self.release_info = dict(release_info or {})
        self.downloader_worker = None
        self.updated_engine_path = None
        self._released_windows = []
        self._update_completed = False
        self._taskbar_filter = install_taskbar_close_filter(self)

        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle(tr_ui("stockfish_update.window_title", "Stockfish - Update verfügbar"))
        self.setMinimumSize(scale(640), scale(520))
        self.resize(scale(700), scale(560))
        set_consistent_icon(self)

        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(30), scale(30), scale(30), scale(30))
        layout.setSpacing(scale(16))

        remote_v = self.release_info.get("remote_name") or self.release_info.get("version", "")
        local_v = self.release_info.get("local_name") or self.release_info.get("local_version", "")
        title_text = self.release_info.get("title") or remote_v or "Stockfish Update"

        lbl_title = QLabel(f"♞ {title_text}")
        lbl_title.setStyleSheet(f"color: {COLORS['burnt_orange']}; font-size: {scale(22)}px; font-weight: 900;")
        lbl_title.setWordWrap(True)
        layout.addWidget(lbl_title)

        lbl_sub = QLabel(
            tr_ui(
                "stockfish_update.version_sub",
                "Eine neue Stockfish-Version ist verfügbar. (Installiert: {current_v} ➔ Neu: {remote_v})",
                current_v=local_v,
                remote_v=remote_v,
            )
        )
        lbl_sub.setStyleSheet(f"color: #666; font-size: {scale(14)}px; font-weight: bold;")
        lbl_sub.setWordWrap(True)
        layout.addWidget(lbl_sub)

        lbl_replace = QLabel(
            tr_ui(
                "stockfish_update.replace_info",
                "Die neue Version wird automatisch heruntergeladen, eingerichtet und die alte Engine-Datei wird entfernt.",
            )
        )
        lbl_replace.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px;")
        lbl_replace.setWordWrap(True)
        layout.addWidget(lbl_replace)

        lbl_notes_hdr = QLabel(tr_ui("stockfish_update.release_notes_hdr", "📋 Neuerungen & Änderungen:"))
        lbl_notes_hdr.setStyleSheet(f"color: {COLORS['brown_text']}; font-weight: bold; font-size: {scale(14)}px;")
        layout.addWidget(lbl_notes_hdr)

        from opening_fenix.gui.styles import is_dark_mode, transform_html_colors_for_dark_mode
        dark = is_dark_mode()
        self.txt_notes = QTextBrowser()
        self.txt_notes.setOpenExternalLinks(True)
        body_text = (self.release_info.get("body") or "").strip() or tr_ui(
            "stockfish_update.no_notes", "Keine Versionshinweise angegeben."
        )
        rendered_html = markdown_to_github_html(body_text, font_scale=scaler.factor)
        if dark:
            rendered_html = (
                transform_html_colors_for_dark_mode(rendered_html)
                .replace("background-color: #ffffff", "background-color: #1e222a")
                .replace("background-color: #eff1f3", "background-color: #2c323e")
                .replace("#d0d7de", "#353b48")
                .replace("#0969da", "#60a5fa")
            )
        self.txt_notes.setHtml(rendered_html)
        self.txt_notes.setStyleSheet(f"""
            QTextBrowser {{
                background-color: {'#1e222a' if dark else '#ffffff'};
                border: 1px solid {'#353b48' if dark else 'rgba(0, 0, 0, 0.15)'};
                border-radius: {scale(10)}px;
                padding: {scale(10)}px;
                color: {'#e5e7eb' if dark else '#1f2328'};
                selection-background-color: {'#264f78' if dark else '#b4d5fe'};
                selection-color: {'#ffffff' if dark else '#1f2328'};
            }}
        """)
        layout.addWidget(self.txt_notes, 1)

        # Progress bar layout (hidden initially)
        self.progress_container = QWidget()
        v_prog = QVBoxLayout(self.progress_container)
        v_prog.setContentsMargins(0, 0, 0, 0)
        v_prog.setSpacing(scale(6))

        self.lbl_progress_status = QLabel(tr_ui("stockfish_update.starting_download", "Download wird gestartet..."))
        self.lbl_progress_status.setStyleSheet(
            f"color: {COLORS['burnt_orange']}; font-size: {scale(13)}px; font-weight: bold;"
        )
        self.lbl_progress_status.setWordWrap(True)
        v_prog.addWidget(self.lbl_progress_status)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setStyleSheet(f"""
            QProgressBar {{
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(8)}px;
                text-align: center;
                background: white;
                height: {scale(22)}px;
            }}
            QProgressBar::chunk {{
                background-color: {COLORS['burnt_orange']};
                border-radius: {scale(7)}px;
            }}
        """)
        v_prog.addWidget(self.progress_bar)
        self.progress_container.hide()
        layout.addWidget(self.progress_container)

        # Never remind again checkbox
        self.chk_never_remind = QCheckBox(
            tr_widget("stockfish_update.chk_never_remind", "Nie wieder an Stockfish-Updates erinnern")
        )
        self.chk_never_remind.setChecked(False)
        self.chk_never_remind.setStyleSheet(
            f"QCheckBox {{ color: {COLORS['brown_text']}; font-size: {scale(12)}px; spacing: {scale(8)}px; }}"
        )
        self.chk_never_remind.toggled.connect(lambda checked: set_stockfish_auto_check(not checked))
        layout.addWidget(self.chk_never_remind)

        # Action Buttons
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(scale(12))

        self.btn_snooze = QPushButton(tr_widget("update.btn_snooze", "⏳ Später erinnern"))
        self.btn_snooze.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_snooze.setMinimumHeight(scale(40))
        self.btn_snooze.setStyleSheet(f"""
            QPushButton {{
                background-color: white;
                color: #555;
                border: 1px solid rgba(0,0,0,0.2);
                border-radius: {scale(18)}px;
                font-weight: bold;
                font-size: {scale(14)}px;
                padding: {scale(10)}px {scale(32)}px {scale(10)}px {scale(20)}px;
            }}
            QPushButton:hover {{ background-color: #f5f5f5; border-color: #999; }}
            QPushButton::menu-indicator {{
                subcontrol-origin: padding;
                subcontrol-position: center right;
                right: {scale(14)}px;
            }}
        """)
        self.setup_snooze_menu()
        btn_layout.addWidget(self.btn_snooze)

        btn_layout.addStretch()

        self.btn_download = QPushButton(
            tr_widget("stockfish_update.btn_download", "⬇️ Jetzt herunterladen & aktualisieren")
        )
        self.btn_download.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_download.setMinimumHeight(scale(40))
        self.btn_download.setStyleSheet(f"""
            QPushButton {{
                background-color: {COLORS['burnt_orange']};
                color: white;
                border: none;
                border-radius: {scale(18)}px;
                font-weight: bold;
                padding: {scale(10)}px {scale(25)}px;
                font-size: {scale(14)}px;
            }}
            QPushButton:hover {{ background-color: #e67e22; }}
            QPushButton:disabled {{ background-color: #ccc; }}
        """)
        self.btn_download.clicked.connect(self.on_download_clicked)
        btn_layout.addWidget(self.btn_download)

        layout.addLayout(btn_layout)
        self.setStyleSheet(f"""
            QDialog {{ background-color: {COLORS['beige']}; }}
            {get_indicator_style()}
        """)

    def setup_snooze_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: white;
                border: 1px solid rgba(0,0,0,0.15);
                border-radius: {scale(8)}px;
                padding: {scale(4)}px;
            }}
            QMenu::item {{
                padding: {scale(8)}px {scale(16)}px;
                font-size: {scale(13)}px;
                color: {COLORS['brown_text']};
            }}
            QMenu::item:selected {{
                background-color: {COLORS['beige']};
                color: {COLORS['burnt_orange']};
            }}
        """)

        act_next = QAction(tr_ui("update.snooze_next_start", "Beim nächsten Start"), self)
        act_next.triggered.connect(lambda: self.apply_snooze("next_start"))
        menu.addAction(act_next)

        act_week = QAction(tr_ui("update.snooze_1_week", "In 1 Woche"), self)
        act_week.triggered.connect(lambda: self.apply_snooze("1_week"))
        menu.addAction(act_week)

        act_month = QAction(tr_ui("update.snooze_1_month", "In 1 Monat"), self)
        act_month.triggered.connect(lambda: self.apply_snooze("1_month"))
        menu.addAction(act_month)

        act_year = QAction(tr_ui("update.snooze_1_year", "In 1 Jahr"), self)
        act_year.triggered.connect(lambda: self.apply_snooze("1_year"))
        menu.addAction(act_year)

        menu.addSeparator()

        act_ignore = QAction(tr_ui("update.snooze_ignore", "Diese Version ignorieren"), self)
        act_ignore.triggered.connect(lambda: self.apply_snooze("ignore"))
        menu.addAction(act_ignore)

        act_never = QAction(tr_ui("stockfish_update.snooze_never", "Nie wieder erinnern"), self)
        act_never.triggered.connect(lambda: self.apply_snooze("never"))
        menu.addAction(act_never)

        self.btn_snooze.setMenu(menu)

    def apply_snooze(self, snooze_type: str):
        tag_name = self.release_info.get("tag_name") or self.release_info.get("version", "")
        set_stockfish_snooze_period(snooze_type, tag_name)
        self.accept()

    def on_download_clicked(self):
        if self._update_completed:
            self.accept()
            return

        download_url = self.release_info.get("download_url")
        asset_name = self.release_info.get("asset_name") or "stockfish-windows-x86-64-universal.zip"

        if not download_url:
            html_url = self.release_info.get("html_url", "")
            if html_url:
                QDesktopServices.openUrl(QUrl(html_url))
            self.accept()
            return

        # Release any live Stockfish processes before replacing/deleting binaries
        self._released_windows = release_running_engines_for_update()

        self.btn_download.setEnabled(False)
        self.btn_snooze.setEnabled(False)
        self.chk_never_remind.setEnabled(False)
        self.progress_container.show()
        self.lbl_progress_status.setStyleSheet(
            f"color: {COLORS['burnt_orange']}; font-size: {scale(13)}px; font-weight: bold;"
        )
        self.lbl_progress_status.setText(
            tr_ui("stockfish_update.starting_download", "Download wird gestartet...")
        )

        self.downloader_worker = StockfishDownloaderWorker(
            parent=self,
            download_url=download_url,
            asset_name=asset_name,
            old_engine_path=self.release_info.get("local_engine_path"),
            delete_old_engine=True,
        )
        self.downloader_worker.progress.connect(self.on_download_progress)
        self.downloader_worker.status.connect(self.on_download_status)
        self.downloader_worker.finished.connect(self.on_download_finished)
        self.downloader_worker.error.connect(self.on_download_error)
        self.downloader_worker.start()

    def on_download_progress(self, downloaded: int, total: int):
        if total > 0:
            pct = min(100, int((downloaded / total) * 100))
            self.progress_bar.setValue(pct)
            mb_down = downloaded / (1024 * 1024)
            mb_tot = total / (1024 * 1024)
            self.lbl_progress_status.setText(
                tr_ui(
                    "update.progress_fmt",
                    "Wird heruntergeladen... {mb_down:.1f} MB / {mb_tot:.1f} MB ({pct}%)",
                    mb_down=mb_down,
                    mb_tot=mb_tot,
                    pct=pct,
                )
            )
        else:
            self.progress_bar.setValue(0)
            mb_down = downloaded / (1024 * 1024)
            self.lbl_progress_status.setText(
                tr_ui("update.progress_unknown", "Wird heruntergeladen... {mb_down:.1f} MB", mb_down=mb_down)
            )

    def on_download_status(self, text: str):
        if "Extracting" in text:
            self.lbl_progress_status.setText(
                tr_ui("stockfish_update.extracting", "Stockfish wird entpackt & eingerichtet...")
            )
        elif text:
            self.lbl_progress_status.setText(text)

    def on_download_finished(self, local_path: str):
        self.updated_engine_path = local_path
        self._update_completed = True

        apply_updated_engine_path_to_open_windows(local_path, self._released_windows)
        self._released_windows = []

        self.progress_bar.setValue(100)
        old_del_err = getattr(self.downloader_worker, "old_engine_delete_error", None) if self.downloader_worker else None
        if old_del_err:
            self.lbl_progress_status.setText(
                tr_ui(
                    "stockfish_update.update_success_old_locked",
                    "✅ Neue Version installiert! (Die alte Datei im geschützten Ordner konnte nicht automatisch gelöscht werden.)",
                )
            )
        else:
            self.lbl_progress_status.setText(
                tr_ui(
                    "stockfish_update.update_success",
                    "✅ Stockfish erfolgreich aktualisiert und alte Version entfernt!",
                )
            )
        self.lbl_progress_status.setStyleSheet(f"color: #27ae60; font-size: {scale(13)}px; font-weight: bold;")

        self.btn_download.setEnabled(True)
        self.btn_download.setText(tr_widget("stockfish_update.btn_done", "✓ Fertig"))
        self.btn_download.setStyleSheet(f"""
            QPushButton {{
                background-color: #27ae60;
                color: white;
                border: none;
                border-radius: {scale(18)}px;
                font-weight: bold;
                padding: {scale(10)}px {scale(25)}px;
                font-size: {scale(14)}px;
            }}
            QPushButton:hover {{ background-color: #2ea043; }}
        """)

    def on_download_error(self, err_msg: str):
        if self._released_windows:
            old_path = self.release_info.get("local_engine_path") or ""
            if old_path:
                apply_updated_engine_path_to_open_windows(old_path, self._released_windows)
            self._released_windows = []

        self.lbl_progress_status.setText(
            tr_ui("stockfish_update.download_failed", "Download fehlgeschlagen: {err}", err=err_msg)
        )
        self.lbl_progress_status.setStyleSheet(f"color: #e74c3c; font-size: {scale(13)}px; font-weight: bold;")
        self.btn_download.setEnabled(True)
        self.btn_snooze.setEnabled(True)
        self.chk_never_remind.setEnabled(True)
        self.btn_download.setText(tr_widget("update.btn_retry_browser", "🌐 Im Browser herunterladen"))
        self.release_info["download_url"] = None

    def _cleanup_before_close(self):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        if self.downloader_worker and self.downloader_worker.isRunning():
            self.downloader_worker.cancel()
            self.downloader_worker.wait()
        if self._released_windows and not self._update_completed:
            old_path = self.release_info.get("local_engine_path") or ""
            if old_path:
                apply_updated_engine_path_to_open_windows(old_path, self._released_windows)
            self._released_windows = []

    def accept(self):
        self._cleanup_before_close()
        super().accept()

    def reject(self):
        self._cleanup_before_close()
        super().reject()

    def closeEvent(self, event):
        self._cleanup_before_close()
        super().closeEvent(event)
