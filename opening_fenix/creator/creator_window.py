import sys
import os
import json
from typing import Optional, List, Dict, Any, Tuple, Set
from PyQt6 import sip
import chess
import chess.engine
import chess.pgn
import io
import datetime
import shutil
import multiprocessing
import re
import collections
import heapq
import webbrowser
import time
import stat
import unicodedata

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTreeWidget, QTreeWidgetItem, QLabel, QLineEdit,
    QPushButton, QFileDialog, QMessageBox, QSplitter, QFrame,
    QComboBox, QInputDialog, QCheckBox, QGroupBox, QFormLayout,
    QDialog, QTextEdit, QHeaderView, QMenu, QGridLayout,
    QScrollArea, QSlider, QSpinBox, QDoubleSpinBox, QRadioButton, QButtonGroup,
    QTabWidget, QProgressBar, QProgressDialog, QListWidget,
    QTableWidget, QTableWidgetItem, QApplication, QToolBar, QToolTip, QStyle, QListWidgetItem, QStackedWidget, QPlainTextEdit,
    QGraphicsDropShadowEffect, QAbstractItemView, QSizePolicy, QStyledItemDelegate, QStyleOptionViewItem
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QPoint, QUrl, QRectF, QSize, QEvent, QThread
from PyQt6.QtGui import QIcon, QAction, QColor, QPainter, QBrush, QPen, QPolygonF, QPalette, QFontMetrics, QFont, QPainterPath, QPixmap, QImage
from PyQt6.QtMultimedia import QSoundEffect
from sqlalchemy import or_, func, desc, text
from sqlalchemy.orm import joinedload

from opening_fenix.core.models import DatabaseManager, Position, Move, RepertoireMove, RepertoireLevel, Metadata, LichessData, MovePriority
from opening_fenix.core.db.database import commit_with_retry, DatabaseCorruptedException
from opening_fenix.core.data_tools import get_base_path, get_user_dir, get_repertoire_analysis_status, calculate_local_priority_scores
from opening_fenix.core.utils import get_repertoire_db_path, get_repertoire_dir, initialize_repertoire_assets, localize_san, get_elo_display, get_elo_internal, parse_comment, get_multilingual_comment_dict, combine_comments, format_multilingual_comment, get_repertoire_comment_stats, format_move_notation, natural_sort_key, clean_chessbase_annotations, clean_comment_parentheses, extract_eval_symbol, strip_eval_symbol, has_meaningful_comment, get_lang_display_label, EVAL_SYMBOLS, translate_chess_comment, volume_percent_to_gain, get_default_engine_hash, resolve_engine_hash, migrate_legacy_engine_hash, AUX_PATH_QUALITY_MAX_HASH_MB
from opening_fenix.core.threads import AnalysisThread, LichessImportThread, IslandDetectionThread, BackgroundEnrichmentThread, LichessPositionFetchThread, PGNImportThread, MaintenanceThread, HoleFinderThread, FenIndexBuilderThread, BfsTranspositionThread, InstantMultiPVThread, PathQualityEvalThread

from opening_fenix.core.services.maintenance_service import list_all_repertoires
from opening_fenix.core.engine import EngineThread
from opening_fenix.gui.widgets.board_widget import ChessBoardWidget, THEMES
from opening_fenix.gui.dialogs.export_dialog import ExportDialog
from opening_fenix.gui.widgets.common import AspectRatioFrame, BoardCornerResizeController, WindowArrowKeyFilter
from opening_fenix.gui.dialogs.repo_settings_dialog import RepoSettingsDialog, DiagnosticDialog
from opening_fenix.gui.dialogs.hole_recommendation_dialog import HoleRecommendationSettingsDialog
from opening_fenix.gui.widgets.lichess_lockout_overlay import LichessLockoutOverlay
from opening_fenix.core.services.lichess_lockout_service import LichessLockoutWorker
from opening_fenix.core.logger import logger
from opening_fenix.core.version import APP_VERSION

# Import centralized styles
from opening_fenix.gui.styles import get_creator_window_style, get_creator_toolbar_style, COLORS, set_consistent_icon, get_bw_glass_style, setup_app_palette, get_chevron_icon_path, get_tooltip_style, get_settings_gear_icon, get_audit_icon, get_theme_adapted_icon, bring_window_to_front, install_global_no_wheel_filter
from opening_fenix.gui.widgets.title_bar import CustomTitleBar
from opening_fenix.gui.scaling import scale, scaler, get_available_geometry
from opening_fenix.core.translation import tr_ui

from opening_fenix.core.paths import get_repertoire_cover_path  # noqa: F401
from opening_fenix.core.services.creator.creator_backend import CreatorBackend, LocalizedExporter  # noqa: F401
from opening_fenix.creator.tabs.analysis_database_panel import (
    DatabaseMovesCard,
    EngineEvalBar,
    EnginePvDelegate,
    EngineScoreTextDelegate,
    EngineToggleSwitch,
    SectionDividerSplitter,
)
from opening_fenix.creator.widgets import (  # noqa: F401
    SortableTreeWidgetItem, CandidateMoveItemDelegate, get_rounded_pixmap,
    ActiveRepoButton, ElidedStatusLabel, AutoShrinkPillButton,
    BackParentsMenu, CommentTranslationThread, _ClickableAuditFrame,
)
from opening_fenix.creator.tabs.editor_panel import EditorPanelMixin
from opening_fenix.creator.tabs.repo_lifecycle import RepoLifecycleMixin
from opening_fenix.creator.tabs.hole_finder_tab import HoleFinderTabMixin
from opening_fenix.creator.tabs.transpositions_tab import TranspositionsTabMixin
from opening_fenix.creator.tabs.control_overhaul_tab import ControlOverhaulTabMixin


class CreatorWindow(
    EditorPanelMixin,
    RepoLifecycleMixin,
    HoleFinderTabMixin,
    TranspositionsTabMixin,
    ControlOverhaulTabMixin,
    QMainWindow,
):
    closed = pyqtSignal()

    def _is_ui_valid(self):
        """Robust check if the UI widgets are initialized and not deleted."""
        try:
            return all([
                self.i_v1 is not None and not sip.isdeleted(self.i_v1),
                self.i_v2 is not None and not sip.isdeleted(self.i_v2),
                self.i_v3 is not None and not sip.isdeleted(self.i_v3),
                self.txt_c is not None and not sip.isdeleted(self.txt_c)
            ])
        except (AttributeError, RuntimeError):
            return False

    def __init__(self, repertoire_name=None, initial_fen=None, training_manager=None, is_test=False, target_screen=None):
        super().__init__()
        install_global_no_wheel_filter()
        self.setWindowTitle(tr_ui("creator.window_title", "Opening Fenix v{version} - Repertoire Creator", version=APP_VERSION))
        set_consistent_icon(self)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
        self.resize(scale(1400), scale(900))
        # Prevent premature painting / resizing flash before first layout pass
        self.setUpdatesEnabled(False)
        preferred_screen = target_screen
        if preferred_screen is None and training_manager and hasattr(training_manager, 'main_window') and training_manager.main_window:
            try:
                preferred_screen = training_manager.main_window.screen()
            except Exception:
                pass
        from opening_fenix.gui.display_utils import position_window_on_screen
        position_window_on_screen(self, screen=preferred_screen)
        self.setMinimumSize(scale(960), scale(600))

        self.backend = CreatorBackend(is_test=is_test)
        self.backend.window = self
        self.active_repo_name = None
        self.training_manager = training_manager
        self.profile_name = getattr(training_manager, 'profile_name', None) if training_manager else None
        self.is_test = is_test
        self._processing_event = False  # Re-entrancy guard for eventFilter
        self.engine_thread = None
        self.sounds, self.piece_icons = {}, {}
        self.enrichment_threads = []
        self.enrichment_queue = []
        self._auto_size_board = True
        
        # UI references for guards
        self.i_v1 = None
        self.i_v2 = None
        self.i_v3 = None
        self.txt_c = None
        
        # Hole Finder Async
        self.hole_thread = None
        self.hole_anim_timer = QTimer(self)
        self.hole_anim_timer.timeout.connect(self._animate_hole_button)
        self._hole_dots = 0
        self._preset_transposition = None
        self._transposition_highlight_fen = None
        self._transposition_highlight_move = None
        self._search_highlight_fen = None
        self._search_highlight_move = None
        self._pending_back_select_uci = None
        self._pending_back_select_fen = None


        cp = os.path.join(get_user_dir(), "config.json")
        if os.path.exists(cp):
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    self.config = json.load(f)
            except Exception:
                self.config = {}
        else:
            self.config = {}

        if migrate_legacy_engine_hash(self.config):
            self.save_config()

        self._app_state_connected = False
        app = QApplication.instance()
        if app is not None:
            try:
                app.applicationStateChanged.connect(self._on_application_state_changed)
                self._app_state_connected = True
            except Exception:
                pass

        from opening_fenix.gui.widgets.board_widget import normalize_text_encoding
        for k in ["theme", "highlight_color"]:
            if k in self.config and isinstance(self.config[k], str):
                self.config[k] = normalize_text_encoding(self.config[k])

        # Debounce Timer for saving details
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(500)
        self.save_timer.timeout.connect(self.save_current_details_now)
        self.details_changed = False

        # Debounced engine eval DB persistence (avoid SQLite commit on every live UI tick)
        self._pending_db_eval = None
        self._db_eval_flush_timer = QTimer(self)
        self._db_eval_flush_timer.setSingleShot(True)
        self._db_eval_flush_timer.setInterval(1000)
        self._db_eval_flush_timer.timeout.connect(self._flush_pending_db_eval)

        # Overhaul Session State
        self.overhaul_active = False
        self.overhaul_paused = True
        self.overhaul_start = None

        # Multilingual Comment & Variation Editor State
        self.active_comment_lang = self.get_notation_lang() or "de"
        self.current_position_comments = {}
        self.current_position_variations = {1: {}, 2: {}, 3: {}}
        self.current_position_inherited_variations = {1: {}, 2: {}, 3: {}}
        self.current_position_v_inherited = {1: False, 2: False, 3: False}
        self.dual_comment_mode = False
        self.dual_source_lang = "en"
        self.dual_target_lang = "de"
        self.symbol_buttons = {}

        # Tab visibility defaults with persistent one-time migration
        if "creator_active_tabs" not in self.config:
            self.config["creator_active_tabs"] = ["DETAILS", "ANALYSIS", "TRANSPOSITIONS"]
            self.config["transpositions_tab_migrated"] = True
            self.save_config()
        elif not self.config.get("transpositions_tab_migrated", False):
            # One-time migration to enable Transpositions by default for existing installs
            if "TRANSPOSITIONS" not in self.config["creator_active_tabs"]:
                self.config["creator_active_tabs"].append("TRANSPOSITIONS")
            self.config["transpositions_tab_migrated"] = True
            self.save_config()
        
        self.init_icons()
        self.init_ui()
        # Engine is spawned lazily when analysis is toggled on

        # Lazy load sounds and pre-warm openings + spellcheck in background threads
        QTimer.singleShot(200, self.init_sounds)
        QTimer.singleShot(250, self._warmup_creator_services)

        st = self.get_setting("theme")
        c_light = self.get_setting("custom_board_light")
        c_dark = self.get_setting("custom_board_dark")
        c_themes = self.get_setting("custom_board_themes")
        if st:
            self.board_widget.set_theme(st, custom_light=c_light, custom_dark=c_dark, custom_themes=c_themes)
        shl = self.get_setting("highlight_color")
        c_hl_hex = self.get_setting("custom_highlight_color")
        c_hl_op = self.get_setting("custom_highlight_opacity")
        if shl:
            self.board_widget.set_highlight_color(shl, custom_hex=c_hl_hex, custom_opacity_pct=c_hl_op)
        p_set = self.get_setting("piece_set") or "merida"
        p_scale = self.get_setting("piece_scale", 100)
        if hasattr(self.board_widget, "set_piece_set"):
            self.board_widget.set_piece_set(p_set, piece_scale=p_scale)
        slm = self.get_setting("show_legal_moves")
        self.board_widget.set_show_legal_moves(True if slm is None else bool(slm))
        d_pal = self.get_setting("drawing_palette") or "modern"
        d_custom = self.get_setting("drawing_custom_colors")
        d_hl = self.get_setting("drawing_highlight_style") or "frame"
        d_ff = self.get_setting("drawing_frame_fill_enabled")
        d_ffo = self.get_setting("drawing_frame_fill_opacity")
        d_aop = self.get_setting("drawing_arrow_opacity")
        d_hop = self.get_setting("drawing_highlight_opacity")
        d_thk = self.get_setting("drawing_arrow_thickness")
        d_ast = self.get_setting("drawing_arrow_style") or "lichess"
        self.board_widget.set_drawing_style(
            palette=d_pal,
            custom_colors=d_custom,
            highlight_style=d_hl,
            frame_fill_enabled=False if d_ff is None else bool(d_ff),
            frame_fill_opacity=15 if d_ffo is None else d_ffo,
            arrow_opacity=100 if d_aop is None else d_aop,
            highlight_opacity=100 if d_hop is None else d_hop,
            arrow_thickness=7 if d_thk is None else d_thk,
            arrow_style=d_ast,
        )
        if hasattr(self.board_widget, "set_drawing_keybindings"):
            self.board_widget.set_drawing_keybindings(self.get_setting("drawing_keybindings"))
        cma_col = self.get_setting("creator_move_arrow_color") or "#143C96"
        cma_op = self.get_setting("creator_move_arrow_opacity")
        cma_thk = self.get_setting("creator_move_arrow_thickness")
        cma_st = self.get_setting("creator_move_arrow_style") or "lichess"
        cma_out = self.get_setting("creator_move_arrow_outline")
        cma_out_w = self.get_setting("creator_move_arrow_outline_width")
        cma_pm = self.get_setting("creator_move_arrow_prio_mode") or "opacity"
        cma_pos = self.get_setting("creator_move_arrow_prio_opacity_strength")
        cma_pts = self.get_setting("creator_move_arrow_prio_thickness_strength")
        if hasattr(self.board_widget, "set_creator_move_arrow_style"):
            self.board_widget.set_creator_move_arrow_style(
                color=cma_col,
                opacity=87 if cma_op is None else cma_op,
                thickness=50 if cma_thk is None else cma_thk,
                style=cma_st,
                outline=True if cma_out is None else bool(cma_out),
                outline_width=40 if cma_out_w is None else cma_out_w,
                prio_mode=cma_pm,
                prio_opacity_strength=80 if cma_pos is None else cma_pos,
                prio_thickness_strength=55 if cma_pts is None else cma_pts,
            )

        # Install eventFilter on CreatorWindow and track focused child shortcuts
        self.installEventFilter(self)
        self._arrow_key_filter = WindowArrowKeyFilter(
            self, self._handle_arrow_key, watch_window=False, intercept_all_keys=True
        )
        self.reload_keybindings()

        rtl = repertoire_name or self.config.get("last_active_repertoire")
        self.is_test = is_test

        if rtl and isinstance(rtl, str):
            # Probe is_test if not explicitly provided (for backward compatibility / last_active)
            if self.is_test is None:
                db_path_reg = get_repertoire_db_path(rtl, is_test=False)
                db_path_test = get_repertoire_db_path(rtl, is_test=True)
                if os.path.exists(db_path_test): self.is_test = True
                elif os.path.exists(db_path_reg): self.is_test = False
            
            self.load_repertoire(rtl, training_manager, self.is_test)
            self.set_board_to_fen(initial_fen or chess.STARTING_FEN)
            
            # Load persistent overhaul session if exists
            session_dt = self.backend.get_overhaul_session_start()
            if session_dt:
                self.overhaul_start = session_dt
                self.overhaul_active = True
                self.overhaul_paused = True

            self.setWindowTitle(tr_ui("creator.window_title_with_repo", "Creator - {repo}", repo=rtl))
            self.board_widget.flipped = (self.backend.get_repertoire_color() == 'b')
            self.board_widget.update()
        else:
            # If no repertoire is found, default to creating a new one or opening empty state
            self.setWindowTitle(tr_ui("creator.window_title_no_repo", "Creator - Kein Repertoire"))
            # We can automatically prompt to select or create a repertoire if none is found
            QTimer.singleShot(100, self.load_repertoire_dialog)

        # Trigger background update check 2 seconds after startup
        QTimer.singleShot(2000, self.check_for_updates)

        # Initialize Fair Play / Lichess Lockout Overlay
        self.lockout_overlay = LichessLockoutOverlay(self)
        self.lockout_overlay.recheck_requested.connect(lambda: self.trigger_lichess_lockout_check(manual=True))
        self.lockout_overlay.open_settings_requested.connect(self.open_settings_from_lockout)
        self.lockout_worker = None

        # Delayed Fair Play check on Creator startup (2.5 seconds delay)
        QTimer.singleShot(2500, self.trigger_lichess_lockout_check)

        # Start the Creator onboarding tour if not shown yet for this profile
        QTimer.singleShot(600, self.check_for_creator_onboarding)

        # Trigger automatic Lichess To-Do import list (if enabled) 4 seconds after startup
        QTimer.singleShot(4000, self._maybe_run_lichess_todo_autostart)

        # Support dropping .pgn / .zip files onto the Creator window
        self.setAcceptDrops(True)

        # Re-enable updates before showMaximized() so Windows never maps an unpainted blank surface
        self.setUpdatesEnabled(True)

    def _maybe_run_lichess_todo_autostart(self):
        import sys
        if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
            return
        if sip.isdeleted(self) or getattr(self, "_is_closing", False):
            return
        if self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return
        try:
            from opening_fenix.core.services.lichess_todo_service import trigger_startup_autostart
            trigger_startup_autostart()
        except Exception as e:
            logger.warning(f"CreatorWindow Lichess To-Do autostart failed: {e}")

    def check_for_creator_onboarding(self):
        """Show the Creator onboarding tour once per profile when first opening the Creator."""
        import sys
        from opening_fenix.core.utils import is_free_training_profile
        if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ or getattr(self, "is_test", False):
            return
        if sip.isdeleted(self) or getattr(self, "_is_closing", False) or not self.isVisible():
            return
        if self.training_manager and is_free_training_profile(getattr(self.training_manager, "profile_name", "")):
            return
        if not self.get_setting("creator_guide_shown"):
            self.start_creator_tour()

    def start_creator_tour(self):
        """Initializes and starts the step-by-step guided tour for the Creator."""
        from opening_fenix.gui.widgets.tour_overlay import GuidedTourOverlay

        self.creator_tour = GuidedTourOverlay(self)

        self.creator_tour.add_step(
            None,
            tr_ui("tour.creator_step1_title", "Willkommen im Repertoire Creator!"),
            tr_ui(
                "tour.creator_step1_text",
                "Hier kannst du deine eigenen Schach-Repertoires erstellen, bearbeiten und strukturieren – Züge hinzufügen, Varianten benennen, Kommentare schreiben sowie Stellungen mit der Engine und Lichess-Daten analysieren.",
            ),
        )
        self.creator_tour.add_step(
            getattr(self, "btn_load_repo", None),
            tr_ui("tour.creator_step2_title", "Repertoires laden & erstellen"),
            tr_ui(
                "tour.creator_step2_text",
                "Wechsle hier zwischen deinen Repertoires oder erstelle ein neues. In den Einstellungen daneben findest du PGN-Import/Export, Engine-Tools und Kursoptionen.",
            ),
        )
        self.creator_tour.add_step(
            getattr(self, "board_panel", None),
            tr_ui("tour.creator_step3_title", "Züge am Brett aufbauen"),
            tr_ui(
                "tour.creator_step3_text",
                "Spiele Züge direkt auf dem Brett, um sie zu deinem Repertoire hinzuzufügen. Über den Variantenbaum und die Tabs rechts verwaltest du Varianten, Kommentare sowie Engine- und Lichess-Vorschläge.",
            ),
        )
        self.creator_tour.add_step(
            None,
            tr_ui("tour.creator_step4_title", "Video-Anleitung: Repertoire erstellen"),
            tr_ui(
                "tour.creator_step4_text",
                'Du möchtest Schritt für Schritt sehen, wie man in Opening Fenix ein Schach-Repertoire erstellt?<br><br>Schau dir das Video auf YouTube an:<br><a href="https://www.youtube.com/watch?v=uw5ULoCOrCU&t=5s">https://www.youtube.com/watch?v=uw5ULoCOrCU&t=5s</a>',
            ),
        )

        from opening_fenix.gui.dialogs.lichess_token_dialog import add_lichess_token_tour_step_if_missing
        add_lichess_token_tour_step_if_missing(self.creator_tour, self, target_widget=None)

        self.creator_tour.finished.connect(self.on_creator_tour_finished)
        self.creator_tour.start_tour()

    def on_creator_tour_finished(self):
        """Mark the Creator onboarding tour as shown for the current profile."""
        self.set_setting("creator_guide_shown", True)

    def check_for_updates(self):
        import sys
        from PyQt6.QtCore import Qt
        if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ or getattr(self, "is_test", False):
            return
        if sip.isdeleted(self) or getattr(self, "_is_closing", False):
            return
        if self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return

        self.update_checker = None
        QTimer.singleShot(3000, self._start_background_workers)

    def _warmup_creator_services(self):
        if sip.isdeleted(self) or getattr(self, "_is_closing", False):
            return
        try:
            from opening_fenix.core.services.opening_name_service import preload_openings_database_async
            preload_openings_database_async()
        except Exception:
            pass
        try:
            from opening_fenix.core.spellcheck_service import get_spellcheck_service
            get_spellcheck_service().warm_up_async()
        except Exception:
            pass

    def _start_background_workers(self):
        from PyQt6.QtCore import Qt
        if sip.isdeleted(self) or getattr(self, "_is_closing", False):
            return
        try:
            if not self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
                from opening_fenix.core.services.update_service import start_session_update_check
                start_session_update_check(self, self.on_update_found)
                from opening_fenix.core.services.stockfish_update_service import start_session_stockfish_update_check
                start_session_stockfish_update_check(self, self.on_stockfish_update_found)
        except Exception as e:
            logger.warning(f"CreatorWindow error starting background workers: {e}")

    def on_update_found(self, release_info: dict):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication
        if (
            sip.isdeleted(self)
            or getattr(self, "_is_closing", False)
            or not self.isVisible()
            or self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        ):
            return
        tour = getattr(self, "creator_tour", None)
        if QApplication.activeModalWidget() is not None or (tour and not sip.isdeleted(tour) and tour.isVisible()):
            QTimer.singleShot(1000, lambda info=release_info: self.on_update_found(info))
            return
        from opening_fenix.core.services.update_service import consume_session_update_prompt
        if not consume_session_update_prompt():
            return
        from opening_fenix.gui.dialogs.update_dialog import UpdateDialog
        UpdateDialog(release_info, self).exec()

    def on_stockfish_update_found(self, release_info: dict):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication
        if (
            sip.isdeleted(self)
            or getattr(self, "_is_closing", False)
            or not self.isVisible()
            or self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        ):
            return
        tour = getattr(self, "creator_tour", None)
        if QApplication.activeModalWidget() is not None or (tour and not sip.isdeleted(tour) and tour.isVisible()):
            QTimer.singleShot(1000, lambda info=release_info: self.on_stockfish_update_found(info))
            return
        from opening_fenix.core.services.stockfish_update_service import consume_session_stockfish_update_prompt
        if not consume_session_stockfish_update_prompt():
            return
        from opening_fenix.gui.dialogs.stockfish_update_dialog import StockfishUpdateDialog
        StockfishUpdateDialog(release_info, self).exec()

    def apply_visual_settings(self):
        """Applies effective board theme, highlight, piece set, comment drawings, and Creator move arrow settings."""
        if not hasattr(self, "board_widget") or self.board_widget is None:
            return
        st = self.get_setting("theme")
        c_light = self.get_setting("custom_board_light")
        c_dark = self.get_setting("custom_board_dark")
        c_themes = self.get_setting("custom_board_themes")
        if st:
            self.board_widget.set_theme(st, custom_light=c_light, custom_dark=c_dark, custom_themes=c_themes)
        shl = self.get_setting("highlight_color")
        c_hl_hex = self.get_setting("custom_highlight_color")
        c_hl_op = self.get_setting("custom_highlight_opacity")
        if shl:
            self.board_widget.set_highlight_color(shl, custom_hex=c_hl_hex, custom_opacity_pct=c_hl_op)
        p_set = self.get_setting("piece_set") or "merida"
        p_scale = self.get_setting("piece_scale", 100)
        if hasattr(self.board_widget, "set_piece_set"):
            self.board_widget.set_piece_set(p_set, piece_scale=p_scale)
        slm = self.get_setting("show_legal_moves")
        self.board_widget.set_show_legal_moves(True if slm is None else bool(slm))
        d_pal = self.get_setting("drawing_palette") or "modern"
        d_custom = self.get_setting("drawing_custom_colors")
        d_hl = self.get_setting("drawing_highlight_style") or "frame"
        d_ff = self.get_setting("drawing_frame_fill_enabled")
        d_ffo = self.get_setting("drawing_frame_fill_opacity")
        d_aop = self.get_setting("drawing_arrow_opacity")
        d_hop = self.get_setting("drawing_highlight_opacity")
        d_thk = self.get_setting("drawing_arrow_thickness")
        d_ast = self.get_setting("drawing_arrow_style") or "lichess"
        self.board_widget.set_drawing_style(
            palette=d_pal,
            custom_colors=d_custom,
            highlight_style=d_hl,
            frame_fill_enabled=False if d_ff is None else bool(d_ff),
            frame_fill_opacity=15 if d_ffo is None else d_ffo,
            arrow_opacity=100 if d_aop is None else d_aop,
            highlight_opacity=100 if d_hop is None else d_hop,
            arrow_thickness=7 if d_thk is None else d_thk,
            arrow_style=d_ast,
        )
        if hasattr(self.board_widget, "set_drawing_keybindings"):
            self.board_widget.set_drawing_keybindings(self.get_setting("drawing_keybindings"))
        cma_col = self.get_setting("creator_move_arrow_color") or "#143C96"
        cma_op = self.get_setting("creator_move_arrow_opacity")
        cma_thk = self.get_setting("creator_move_arrow_thickness")
        cma_st = self.get_setting("creator_move_arrow_style") or "lichess"
        cma_out = self.get_setting("creator_move_arrow_outline")
        cma_out_w = self.get_setting("creator_move_arrow_outline_width")
        cma_pm = self.get_setting("creator_move_arrow_prio_mode") or "opacity"
        cma_pos = self.get_setting("creator_move_arrow_prio_opacity_strength")
        cma_pts = self.get_setting("creator_move_arrow_prio_thickness_strength")
        if hasattr(self.board_widget, "set_creator_move_arrow_style"):
            self.board_widget.set_creator_move_arrow_style(
                color=cma_col,
                opacity=87 if cma_op is None else cma_op,
                thickness=50 if cma_thk is None else cma_thk,
                style=cma_st,
                outline=True if cma_out is None else bool(cma_out),
                outline_width=40 if cma_out_w is None else cma_out_w,
                prio_mode=cma_pm,
                prio_opacity_strength=80 if cma_pos is None else cma_pos,
                prio_thickness_strength=55 if cma_pts is None else cma_pts,
            )

    def get_setting(self, key, default=None):
        if self.training_manager:
            # TrainingManager.get_setting returns the setting value directly
            val = self.training_manager.get_setting(key)
            if val is None:
                val = self.config.get(key, default)
        else:
            val = self.config.get(key, default)
        from opening_fenix.gui.styles import DARK_MODE_DESIGN_KEYS, get_effective_design_setting
        if key in DARK_MODE_DESIGN_KEYS:
            return get_effective_design_setting(key, val, self.config)
        return val

    def set_setting(self, key, value):
        if self.training_manager:
            self.training_manager.set_setting(key, value)
        self.config[key] = value
        self.save_config()

    def get_notation_lang(self):
        return self.get_setting("notation_language", "en")

    def save_config(self):
        config_path = os.path.join(get_user_dir(), "config.json")
        try:
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=4, ensure_ascii=False)
        except Exception: pass

    def apply_theme_stylesheet(self):
        self.setStyleSheet(get_creator_window_style())
        if hasattr(self, "toolbar") and self.toolbar is not None:
            self.toolbar.setStyleSheet(get_creator_toolbar_style())
        if hasattr(self, "btn_structure") and self.btn_structure is not None:
            tree_icon_path = os.path.join(get_base_path(), "assets", "Icons", "decision_tree.svg")
            if os.path.exists(tree_icon_path):
                self._tree_structure_icon = get_theme_adapted_icon(tree_icon_path, 18)
                self.btn_structure.setIcon(self._tree_structure_icon)
        if hasattr(self, "btn_lichess") and self.btn_lichess is not None:
            lichess_icon_path = os.path.join(get_base_path(), "assets", "Icons", "lichess.png")
            if os.path.exists(lichess_icon_path):
                self.btn_lichess.setIcon(get_theme_adapted_icon(lichess_icon_path, 26))
        self.apply_visual_settings()

    def init_ui(self):
        self.setStyleSheet(get_creator_window_style())

        central = QWidget()
        self.setCentralWidget(central)
        main_layout_v = QVBoxLayout(central)
        main_layout_v.setContentsMargins(0, 0, 0, 0)
        main_layout_v.setSpacing(0)

        # Custom Title Bar
        rtl = self.config.get("last_active_repertoire", "") if getattr(self, "config", None) else ""
        self.custom_title_bar = CustomTitleBar(self, title=f" {rtl}" if rtl else " Kein Rep")
        self.custom_title_bar.setFixedHeight(scale(65))
        main_layout_v.addWidget(self.custom_title_bar)

        from PyQt6.QtGui import QKeySequence, QShortcut
        from opening_fenix.gui.dialogs.help_dialog import open_help_handbook
        self.help_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F1), self)
        self.help_shortcut.activated.connect(lambda: open_help_handbook(self, topic_id="creator_overview"))


        top_layout = QHBoxLayout()
        top_layout.setContentsMargins(scale(10), scale(2), scale(20), scale(2))
        top_layout.setSpacing(0)


        # Toolbar Container
        self.toolbar = self.addToolBar("Main Toolbar")
        self.toolbar.setMovable(False)
        self.toolbar.setStyleSheet(get_creator_toolbar_style())

        # Active Repertoire Button (Cover Image + Name + "📂 Laden")
        self.btn_load_repo = ActiveRepoButton(self)
        self.repolish(self.btn_load_repo)
        self.btn_load_repo.clicked.connect(self.load_repertoire_dialog)
        self.toolbar.addWidget(self.btn_load_repo)

        settings_label = tr_ui("creator.toolbar_settings", "⚙ Einstellungen").lstrip("⚙️ ").strip()
        btn_repo = QPushButton(settings_label)
        btn_repo.setProperty("class", "GlassPill")
        btn_repo.setFixedHeight(scale(40))
        self.repolish(btn_repo)
        fm_repo = QFontMetrics(btn_repo.font())
        gear_y_offset = (fm_repo.ascent() - fm_repo.capHeight() / 2.0) - (fm_repo.height() / 2.0)
        btn_repo.setIcon(get_settings_gear_icon(18, y_offset=gear_y_offset))
        btn_repo.setIconSize(QSize(scale(18), scale(18)))
        btn_repo.setToolTip(tr_ui("creator.toolbar_settings_tooltip", "Repertoire-Einstellungen öffnen"))
        btn_repo.clicked.connect(self.open_repo_settings)
        self.toolbar.addWidget(btn_repo)

        self.btn_structure = QPushButton(f"{tr_ui('creator.toolbar_structure', 'Variantenbaum')}  ▾")
        self.btn_structure.setMinimumWidth(scale(200))
        self.btn_structure.setFixedHeight(scale(40))
        tree_icon_path = os.path.join(get_base_path(), "assets", "Icons", "decision_tree.svg")
        if os.path.exists(tree_icon_path):
            self._tree_structure_icon = get_theme_adapted_icon(tree_icon_path, 18)
            self.btn_structure.setIcon(self._tree_structure_icon)
            self.btn_structure.setIconSize(QSize(scale(18), scale(18)))
        else:
            self._tree_structure_icon = QIcon()
        self.btn_structure.setProperty("class", "GlassPill")
        self.repolish(self.btn_structure)
        self.btn_structure.clicked.connect(self.open_structure_popover)
        self.toolbar.addWidget(self.btn_structure)

        # Lichess Button (NEW)
        self.btn_lichess = QPushButton()
        self.btn_lichess.setProperty("class", "GlassPill")
        self.btn_lichess.setFixedHeight(scale(40))
        self.btn_lichess.setMinimumWidth(scale(50))
        lichess_icon_path = os.path.join(get_base_path(), "assets", "Icons", "lichess.png")
        if os.path.exists(lichess_icon_path):
            self.btn_lichess.setIcon(get_theme_adapted_icon(lichess_icon_path, 26))
            self.btn_lichess.setIconSize(QSize(scale(26), scale(26)))
        else:
            self.btn_lichess.setText("🔬")
        self.btn_lichess.setToolTip(tr_ui("creator.toolbar_lichess_tooltip", "<b>Lichess Analyse</b><br>Öffne die aktuelle Stellung in der Lichess-Analyse."))
        self.btn_lichess.clicked.connect(self.open_lichess_analysis)
        self.repolish(self.btn_lichess)
        self.toolbar.addWidget(self.btn_lichess)

        # Repertoire Resources Button
        self.btn_resources = QPushButton(tr_ui("creator.toolbar_resources", "📁 Ressourcen"))
        self.btn_resources.setProperty("class", "GlassPill")
        self.btn_resources.setFixedHeight(scale(40))
        self.repolish(self.btn_resources)
        self.btn_resources.setToolTip(tr_ui("creator.toolbar_resources_tooltip", "Öffne den Repertoire-Ordner für weitere Ressourcen (Model Games, Tactics, etc.)"))
        self.btn_resources.clicked.connect(self.open_repertoire_folder)
        self.toolbar.addWidget(self.btn_resources)

        # Repertoire Statistics Button
        self.btn_stats = QPushButton(tr_ui("creator.toolbar_stats", "Statistiken"))
        self.btn_stats.setProperty("class", "GlassPill")
        self.btn_stats.setFixedHeight(scale(40))
        stats_icon_path = os.path.join(get_base_path(), "assets", "Icons", "stats_bars.svg")
        if os.path.exists(stats_icon_path):
            self._stats_icon = get_theme_adapted_icon(stats_icon_path, 18)
            self.btn_stats.setIcon(self._stats_icon)
            self.btn_stats.setIconSize(QSize(scale(18), scale(18)))
        else:
            self._stats_icon = QIcon()
        self.repolish(self.btn_stats)
        self.btn_stats.setToolTip(tr_ui("creator.toolbar_stats_tooltip", "Öffne Repertoire-Statistiken & Insights"))
        self.btn_stats.clicked.connect(self.open_repertoire_statistics)
        self.toolbar.addWidget(self.btn_stats)

        top_layout.addWidget(self.toolbar)

        top_layout.addStretch()

        self.custom_title_bar.layout.insertLayout(1, top_layout, 1)

        inner_widget = QWidget()
        l = QHBoxLayout(inner_widget)
        l.setContentsMargins(scale(10), scale(10), scale(10), scale(10)) # Uniform 10px margins on all sides
        l.setSpacing(scale(10))
        main_layout_v.addWidget(inner_widget, 1)


        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)

        # Board Container
        self.board_container = QWidget()
        cl = QVBoxLayout(self.board_container)
        cl.setContentsMargins(0, 0, scale(10), 0) # 0 left (inner_widget provides 10px), 10 right gap to splitter, 0 bottom (inner_widget provides 10px)
        cl.setSpacing(scale(10))

        self.board_panel = AspectRatioFrame()
        self.board_panel.setObjectName("BoardPanel")
        board_layout = QVBoxLayout(self.board_panel)
        board_layout.setContentsMargins(0, 0, 0, 0)
        self.board_widget = ChessBoardWidget(self)
        self.board_widget.clear_drawings_on_left_click = False
        self.board_widget.move_executed.connect(self.on_board_move)
        self.board_widget.drag_finished.connect(self._on_board_drag_finished)
        self.board_widget.drawings_changed.connect(self.on_board_drawings_changed)
        board_layout.addWidget(self.board_widget)
        
        # Symmetrical vertical layout - board maximized
        cl.addWidget(self.board_panel, 1)

        self.main_splitter.addWidget(self.board_container)

        # Right Side - Now using a Vertical Splitter for Tree vs Tabs
        self.right_splitter = QSplitter(Qt.Orientation.Vertical)
        
        # Upper Right - Tree
        self.tree_group = QWidget()
        self.tree_group.setObjectName("KandidatenPill")
        t_layout = QVBoxLayout(self.tree_group)
        t_layout.setContentsMargins(scale(10), scale(10), scale(10), scale(10)) # Reverted to 10px in previous step
        t_layout.setSpacing(scale(10))

        h_header = QHBoxLayout()
        h_header.setContentsMargins(0, 0, 0, 0) # Margins handled by parent layout
        lbl_title = QLabel(tr_ui("creator.candidate_moves_title", "KANDIDATENZÜGE"))
        lbl_title.setStyleSheet("font-weight: bold; border: none;")
        lbl_title.setWordWrap(True)
        
        self.chk_a = QPushButton(tr_ui("creator.btn_show_arrows", "Zug-Pfeile anzeigen"))
        self.chk_a.setCheckable(True)
        self.chk_a.setProperty("class", "GlassPill")
        self.repolish(self.chk_a)
        self.chk_a.toggled.connect(self.update_board_arrows)
        
        self.btn_back = QPushButton("←")
        self.btn_back.setObjectName("BtnBack")
        self.btn_back.setProperty("class", "GlassPill")
        self.repolish(self.btn_back)
        self.btn_back.setStyleSheet(f"""
            QPushButton#BtnBack {{
                font-size: {scale(24)}px;
                font-weight: bold;
                padding-top: 0px;
                padding-bottom: {scale(6)}px;
                padding-left: {scale(15)}px;
                padding-right: {scale(15)}px;
                min-height: {scale(32)}px;
                max-height: {scale(32)}px;
            }}
        """)
        self.btn_back.setToolTip(tr_ui("creator.btn_back_tooltip", "Einen Zug zurück"))
        self.btn_back.clicked.connect(self.on_back_button_clicked)

        h_header.addWidget(lbl_title)
        h_header.addWidget(self.btn_back)
        h_header.addStretch()
        h_header.addWidget(self.chk_a)
        from opening_fenix.gui.dialogs.help_dialog import create_help_topic_button
        self.btn_tree_prio_help = create_help_topic_button("priorities", parent=self, size=26)
        h_header.addWidget(self.btn_tree_prio_help)
        t_layout.addLayout(h_header)

        self.tree_widget = QTreeWidget()
        self.tree_widget.setObjectName("CandidateMovesTree")
        self.tree_widget.setItemDelegate(CandidateMoveItemDelegate(self.tree_widget))
        self.tree_widget.setRootIsDecorated(False)
        self.tree_widget.setIndentation(0)
        self.tree_widget.setHeaderLabels([
            tr_ui("creator.tree_col_move", "Zug"),
            tr_ui("creator.tree_col_prio", "Prio"),
            tr_ui("creator.tree_col_pos_prio", "Pos-Prio"),
            tr_ui("creator.tree_col_comment", "Kommentar"),
            tr_ui("creator.tree_col_level", "Level"),
            tr_ui("creator.tree_col_active", "Aktiv")
        ])
        header = self.tree_widget.header()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)  # Pos-Prio
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)  # Kommentar
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tree_widget.itemClicked.connect(self.on_tree_click)
        self.tree_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree_widget.customContextMenuRequested.connect(self.show_tree_context_menu)
        self.tree_widget.setStyleSheet("border: none;")
        t_layout.addWidget(self.tree_widget)
        self.right_splitter.addWidget(self.tree_group)

        # Lower Right - Tabs
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.setMinimumWidth(scale(260))
        self._last_tab_index = 0
        
        self.tabs.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self.show_tab_context_menu)
        
        # Tab 1: Stellungs Details
        self.tab_details = QWidget()
        dl = QVBoxLayout(self.tab_details)
        dl.setContentsMargins(0, scale(5), 0, 0) # Use 0 horizontal margin to align with parent tab width


        # Combined Glass Container for Details & Variants
        self.details_panel = QFrame()
        self.details_panel.setObjectName("SidePanel")
        dv = QVBoxLayout(self.details_panel)
        dv.setContentsMargins(scale(10), scale(10), scale(10), scale(10)) # Standard internal padding for the glass pill
        dv.setSpacing(scale(10))


        # Kommentar Section (Supports Single & Space-Optimal Dual Translation Split View)
        self.comment_container = QWidget()
        cc_layout = QVBoxLayout(self.comment_container)
        cc_layout.setContentsMargins(0, 0, 0, 0)
        cc_layout.setSpacing(scale(2))

        # Primary / Source Text Edit
        self.txt_c = QPlainTextEdit()
        self.txt_c.setPlaceholderText(tr_ui("creator.comment_placeholder", "Stellungs-Kommentar hier eingeben..."))
        self.txt_c.setMinimumHeight(scale(150))
        self.txt_c.textChanged.connect(self.on_details_changed)
        cc_layout.addWidget(self.txt_c, 1)

        from opening_fenix.gui.widgets.spell_text_edit import attach_spell_check
        self.txt_c_highlighter = attach_spell_check(
            self.txt_c,
            get_lang_fn=lambda: (
                self.dual_source_lang
                if getattr(self, "dual_comment_mode", False)
                else (self.active_comment_lang if getattr(self, "active_comment_lang", "de") != "all" else "de")
            )
        )

        # Sleek 24px Bridge Action Bar (Visible between Box 1 and Box 2 in Dual Mode)
        self.dual_bridge_bar = QWidget()
        self.dual_bridge_bar.setFixedHeight(scale(24))
        self.dual_bridge_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        bb_layout = QHBoxLayout(self.dual_bridge_bar)
        bb_layout.setContentsMargins(0, 0, 0, 0)
        bb_layout.setSpacing(scale(4))

        action_btn_style = f"""
            QPushButton {{
                background-color: {COLORS['glass_bg']};
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(4)}px;
                font-size: {scale(11)}px;
                font-weight: 500;
                color: {COLORS['brown_text']};
                padding: {scale(2)}px {scale(7)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.7);
            }}
            QPushButton:disabled {{
                color: #94a3b8;
                background-color: rgba(0, 0, 0, 0.02);
                border-color: rgba(0, 0, 0, 0.08);
            }}
        """

        self.lbl_dual_pair = QLabel(f"{self.dual_source_lang.upper()} ➜ {self.dual_target_lang.upper()}")
        self.lbl_dual_pair.setStyleSheet(f"""
            QLabel {{
                font-weight: 600;
                font-size: {scale(11)}px;
                color: {COLORS['brown_text']};
                background: transparent;
                border: none;
                padding: 0px;
            }}
        """)
        bb_layout.addWidget(self.lbl_dual_pair)

        self.btn_swap_dual = QPushButton("⇄")
        self.btn_swap_dual.setFixedSize(scale(22), scale(22))
        self.btn_swap_dual.setStyleSheet(action_btn_style)
        self.btn_swap_dual.setToolTip(tr_ui("creator.tooltip_swap_languages", "Sprachen tauschen (Quelle ⇄ Ziel)"))
        self.btn_swap_dual.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_swap_dual.clicked.connect(self.swap_dual_comment_languages)
        bb_layout.addWidget(self.btn_swap_dual)

        bb_layout.addStretch()

        self.btn_auto_translate = QPushButton(tr_ui("creator.btn_translate", "⚡ Übersetzen"))
        self.btn_auto_translate.setFixedHeight(scale(22))
        self.btn_auto_translate.setStyleSheet(action_btn_style)
        self.btn_auto_translate.setToolTip(tr_ui("creator.tooltip_translate", "Automatisch mit Google Translate übersetzen"))
        self.btn_auto_translate.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auto_translate.clicked.connect(self.auto_translate_comment)
        bb_layout.addWidget(self.btn_auto_translate)

        self.btn_copy_source = QPushButton(tr_ui("creator.btn_copy", "📋 Kopieren"))
        self.btn_copy_source.setFixedHeight(scale(22))
        self.btn_copy_source.setStyleSheet(action_btn_style)
        self.btn_copy_source.setToolTip(tr_ui("creator.tooltip_copy_to_translation", "Quelltext in Übersetzungsfeld kopieren"))
        self.btn_copy_source.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_source.clicked.connect(self.copy_source_comment_to_dual)
        bb_layout.addWidget(self.btn_copy_source)

        close_btn_style = f"""
            QPushButton {{
                background-color: transparent;
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(4)}px;
                font-size: {scale(11)}px;
                color: {COLORS['brown_text']};
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.6);
                color: #c0392b;
            }}
        """
        self.btn_close_dual = QPushButton("✕")
        self.btn_close_dual.setFixedSize(scale(22), scale(22))
        self.btn_close_dual.setStyleSheet(close_btn_style)
        self.btn_close_dual.setToolTip(tr_ui("creator.tooltip_close_split", "Split-View schließen (Einzelsprache)"))
        self.btn_close_dual.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close_dual.clicked.connect(self.disable_dual_comment_mode)
        bb_layout.addWidget(self.btn_close_dual)

        self.dual_bridge_bar.setVisible(False)
        cc_layout.addWidget(self.dual_bridge_bar, 0)

        # Bottom / Target Dual Box (Visible in Dual Mode)
        self.txt_c_dual = QPlainTextEdit()
        self.txt_c_dual.setPlaceholderText(f"{self.dual_target_lang.upper()} ({tr_ui('creator.target_label', 'Übersetzung')})...")
        self.txt_c_dual.setMinimumHeight(scale(75))
        self.txt_c_dual.textChanged.connect(self.on_details_changed)
        self.txt_c_dual.setVisible(False)
        cc_layout.addWidget(self.txt_c_dual, 1)

        self.txt_c_dual_highlighter = attach_spell_check(
            self.txt_c_dual,
            get_lang_fn=lambda: getattr(self, "dual_target_lang", "de")
        )

        dv.addWidget(self.comment_container)

        sym_layout = QHBoxLayout()
        sym_layout.setSpacing(scale(8))
        syms = [("+−", tr_ui("creator.sym_white_much_better", "Weiß steht deutlich besser")),
                ("±", tr_ui("creator.sym_white_better", "Weiß steht besser")),
                ("⩲", tr_ui("creator.sym_white_slightly_better", "Weiß steht etwas besser")),
                ("=", tr_ui("creator.sym_equal", "Stellung ist ausgeglichen")),
                ("∞", tr_ui("creator.sym_unclear", "Stellung ist unklar")),
                ("⇆", tr_ui("creator.sym_counterplay", "Stellung mit Gegenspiel")),
                ("⩱", tr_ui("creator.sym_black_slightly_better", "Schwarz steht etwas besser")),
                ("∓", tr_ui("creator.sym_black_better", "Schwarz steht besser")),
                ("−+", tr_ui("creator.sym_black_much_better", "Schwarz steht deutlich besser"))]
        self.symbol_buttons = {}
        for s, tooltip in syms:
            btn = QPushButton(s)
            btn.setFixedSize(scale(30), scale(30))
            btn.setToolTip(tooltip)

            btn.setProperty("class", "SymbolButton")
            self.repolish(btn)
            btn.clicked.connect(lambda _, x=s: self.toggle_symbol(x))
            sym_layout.addWidget(btn)
            self.symbol_buttons[s] = btn
        sym_layout.addStretch()

        # Auto-Collapse Comment Toggle Button (minimal square ⋯ matching SymbolButton)
        self.btn_explanatory_comment = QPushButton("⋯")
        self.btn_explanatory_comment.setObjectName("BtnExplanatoryComment")
        self.btn_explanatory_comment.setCheckable(True)
        self.btn_explanatory_comment.setFixedSize(scale(30), scale(30))
        self.btn_explanatory_comment.setProperty("class", "SymbolButton")
        self.btn_explanatory_comment.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_explanatory_comment.setToolTip(
            tr_ui(
                "creator.btn_explanatory_comment_tooltip",
                "Im Trainer nach 1. Ansicht einklappen (wird beim ersten Mal vollständig gezeigt, danach auf eine Zeile mit „...“ verkürzt)",
            )
        )
        self.btn_explanatory_comment.setStyleSheet(
            f"#BtnExplanatoryComment {{ color: {COLORS['light_text']}; font-size: {scale(15)}px; padding: 0px; }}"
            f"#BtnExplanatoryComment:hover {{ color: {COLORS['brown_text']}; }}"
            f"#BtnExplanatoryComment:checked {{ background-color: {COLORS['selection_soft_hover_bg']}; "
            f"color: {COLORS['selection_soft_text']}; border: 1px solid {COLORS['burnt_orange']}; font-weight: bold; }}"
            f"#BtnExplanatoryComment:disabled {{ color: {COLORS['text_muted']}; }}"
        )
        self.repolish(self.btn_explanatory_comment)
        self.btn_explanatory_comment.clicked.connect(self.on_toggle_explanatory_comment)
        sym_layout.addWidget(self.btn_explanatory_comment)

        # Multilingual Comment Language Selector Button (positioned on the right side of sym_layout)
        self.btn_lang_comment = QPushButton(f"🌐 {self.active_comment_lang.upper()}")
        self.btn_lang_comment.setFixedHeight(scale(30))
        self.btn_lang_comment.setMinimumWidth(scale(65))
        self.btn_lang_comment.setProperty("class", "SymbolButton")
        self.btn_lang_comment.setCursor(Qt.CursorShape.PointingHandCursor)
        self.repolish(self.btn_lang_comment)
        self.btn_lang_comment.clicked.connect(self.show_comment_lang_menu)
        sym_layout.addWidget(self.btn_lang_comment)

        dv.addLayout(sym_layout)


        # Variant Name Section (Dynamic)
        self.variant_layout = QFormLayout()
        self.variant_layout.setSpacing(scale(10))

        self.i_v1 = QLineEdit()
        self.i_v2 = QLineEdit()
        self.i_v3 = QLineEdit()
        self.i_v1.setPlaceholderText(tr_ui("creator.variant_placeholder_1", "Variante 1"))
        self.i_v2.setPlaceholderText(tr_ui("creator.variant_placeholder_2", "Variante 2"))
        self.i_v3.setPlaceholderText(tr_ui("creator.variant_placeholder_3", "Variante 3"))

        self.i_v1.textChanged.connect(self.on_details_changed)
        self.i_v1.textChanged.connect(self._update_variant_visibility)
        self.i_v2.textChanged.connect(self.on_details_changed)
        self.i_v2.textChanged.connect(self._update_variant_visibility)
        self.i_v3.textChanged.connect(self.on_details_changed)

        def make_variant_row(line_edit, idx):
            row_widget = QWidget()
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(scale(4))
            row_layout.addWidget(line_edit, 1)

            btn = QPushButton("💡")
            btn.setFixedSize(scale(26), scale(26))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent;
                    border: 1px solid rgba(211, 84, 0, 0.45);
                    border-radius: {scale(4)}px;
                    font-size: {scale(12)}px;
                    padding: 0px;
                }}
                QPushButton:hover {{
                    background-color: rgba(211, 84, 0, 0.18);
                    border-color: {COLORS['burnt_orange']};
                }}
            """)
            btn.setVisible(False)
            btn.clicked.connect(lambda _, i=idx: self.apply_suggested_variation_name(i))
            row_layout.addWidget(btn)
            return row_widget, btn

        self.row_v1, self.btn_suggest_v1 = make_variant_row(self.i_v1, 1)
        self.row_v2, self.btn_suggest_v2 = make_variant_row(self.i_v2, 2)
        self.row_v3, self.btn_suggest_v3 = make_variant_row(self.i_v3, 3)

        self.variant_layout.addRow(self.row_v1)
        self.variant_layout.addRow(self.row_v2)
        self.variant_layout.addRow(self.row_v3)
        dv.addLayout(self.variant_layout)
        
        # Initial Visibility
        self._update_variant_visibility()
        dl.addWidget(self.details_panel)
        

        # Analysis Tab (Merged Engine & Common Moves)
        self.tab_analysis = QWidget()
        al = QHBoxLayout(self.tab_analysis)
        al.setContentsMargins(0, scale(5), 0, 0)
        al.setSpacing(0)

        self.analysis_splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Column: Lichess-inspired Engine Panel (Opening Fenix warm palette)
        engine_container = QFrame()
        engine_container.setObjectName("EngineAnalysisPill")
        engine_container.setMinimumWidth(scale(250))
        self.repolish(engine_container)
        evl = QVBoxLayout(engine_container)
        evl.setContentsMargins(scale(8), scale(8), scale(8), scale(8))
        evl.setSpacing(scale(6))

        # Top Header Bar: [Switch] [Big Score] [Stockfish / Tiefe] ... [Gear ⚙]
        engine_header = QFrame()
        engine_header.setStyleSheet(
            f"QFrame {{ background-color: transparent; border: none; border-bottom: 1px solid rgba(62, 39, 35, 0.10); }}"
        )
        h_eng_header = QHBoxLayout(engine_header)
        h_eng_header.setContentsMargins(scale(2), scale(2), scale(2), scale(8))
        h_eng_header.setSpacing(scale(10))

        self.btn_engine_toggle = EngineToggleSwitch(tr_ui("creator.btn_engine_start", "▶ Analyse starten"))
        self.btn_engine_toggle.setToolTip(tr_ui("creator.btn_engine_start", "▶ Analyse starten"))
        self.btn_engine_toggle.toggled.connect(self._on_engine_toggle_toggled)
        h_eng_header.addWidget(self.btn_engine_toggle, 0, Qt.AlignmentFlag.AlignVCenter)

        self.lbl_engine_big_score = QLabel("")
        self.lbl_engine_big_score.setStyleSheet(
            f"font-size: {scale(20)}px; font-weight: 800; color: {COLORS['brown_text']}; background: transparent; border: none;"
        )
        self.lbl_engine_big_score.hide()
        h_eng_header.addWidget(self.lbl_engine_big_score, 0, Qt.AlignmentFlag.AlignVCenter)

        meta_col = QVBoxLayout()
        meta_col.setContentsMargins(0, 0, 0, 0)
        meta_col.setSpacing(scale(1))
        self.lbl_engine_meta_title = QLabel(tr_ui("creator.engine_title_local", "Stockfish"))
        self.lbl_engine_meta_title.setStyleSheet(
            f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent; border: none;"
        )
        self.lbl_engine_meta_sub = QLabel(tr_ui("creator.engine_status_idle", "Lokale Engine"))
        self.lbl_engine_meta_sub.setStyleSheet(
            f"font-size: {scale(13)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent; border: none;"
        )
        self.btn_engine_go_deeper = QPushButton("+")
        self.btn_engine_go_deeper.setFixedSize(scale(20), scale(20))
        self.btn_engine_go_deeper.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_engine_go_deeper.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_engine_go_deeper.setToolTip(
            tr_ui("creator.engine_go_deeper_tooltip", "Tiefer analysieren (unbegrenzte lokale Analyse)")
        )
        self.btn_engine_go_deeper.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                color: {COLORS['text_muted']};
                font-size: {scale(14)}px;
                font-weight: 500;
                border: 1px solid transparent;
                border-radius: {scale(5)}px;
                padding: 0px;
                padding-bottom: {scale(1)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(62, 39, 35, 0.06);
                color: {COLORS['brown_text']};
                border-color: rgba(62, 39, 35, 0.14);
            }}
            QPushButton:pressed {{
                background-color: rgba(62, 39, 35, 0.12);
                color: {COLORS['brown_text']};
            }}
            {get_tooltip_style()}
        """)
        self.btn_engine_go_deeper.clicked.connect(self._on_engine_go_deeper_clicked)
        self.btn_engine_go_deeper.hide()

        self.lbl_engine_source_badge = QLabel("")
        self.lbl_engine_source_badge.setStyleSheet(
            f"background: transparent; color: {COLORS['text_muted']}; "
            f"font-size: {scale(11)}px; font-weight: 500; "
            f"padding: 0px; border: none;"
        )
        self.lbl_engine_source_badge.hide()

        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(scale(4))
        sub_row.addWidget(self.lbl_engine_meta_sub, 0, Qt.AlignmentFlag.AlignVCenter)
        sub_row.addWidget(self.lbl_engine_source_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        sub_row.addWidget(self.btn_engine_go_deeper, 0, Qt.AlignmentFlag.AlignVCenter)
        sub_row.addStretch(1)

        meta_col.addWidget(self.lbl_engine_meta_title)
        meta_col.addLayout(sub_row)
        h_eng_header.addLayout(meta_col, 1)

        self.btn_engine_settings = QPushButton()
        self.btn_engine_settings.setCheckable(True)
        self.btn_engine_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_engine_settings.setFixedSize(scale(34), scale(34))
        self.btn_engine_settings.setIcon(get_settings_gear_icon(size=24, color=COLORS["light_text"]))
        self.btn_engine_settings.setIconSize(QSize(scale(22), scale(22)))
        self.btn_engine_settings.setToolTip(tr_ui("creator.engine_settings_tooltip", "Engine-Einstellungen"))
        self.btn_engine_settings.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                border: 1px solid transparent;
                border-radius: {scale(8)}px;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: rgba(62, 39, 35, 0.06);
                border-color: rgba(62, 39, 35, 0.14);
            }}
            QPushButton:checked {{
                background-color: {COLORS['selection_soft_bg']};
                border: 1px solid {COLORS['burnt_orange']};
            }}
            {get_tooltip_style()}
        """)
        h_eng_header.addWidget(self.btn_engine_settings, 0, Qt.AlignmentFlag.AlignVCenter)
        evl.addWidget(engine_header)

        # Thin Lichess-style eval bar right beneath the header
        self.engine_eval_bar = EngineEvalBar()
        evl.addWidget(self.engine_eval_bar)

        # Engine Settings (Dropdowns — housed in clean Lichess-style Settings page toggled by ⚙)
        self.combo_depth = QComboBox()
        self.combo_depth.setProperty("allow_wheel", True)
        self.combo_depth.setEditable(True)
        self.combo_depth.lineEdit().setReadOnly(True)
        self.combo_depth.lineEdit().setAlignment(Qt.AlignmentFlag.AlignCenter)
        depth_items = [str(i) for i in range(10, 21, 2)] + [str(i) for i in range(25, 51, 5)]
        self.combo_depth.addItems(depth_items)
        saved_depth = str(self.config.get("engine_depth", "20"))
        if self.combo_depth.findText(saved_depth) != -1:
            self.combo_depth.setCurrentText(saved_depth)
        else:
            self.combo_depth.setCurrentText("20")
        self.combo_depth.view().setMinimumWidth(scale(75))
        self.combo_depth.setProperty("class", "SmallCombo")
        self.repolish(self.combo_depth)
        self._fit_small_combo(self.combo_depth, min_width=scale(74))
        self.combo_depth.lineEdit().setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_depth.lineEdit().installEventFilter(self)

        self.combo_threads = QComboBox()
        self.combo_threads.setProperty("allow_wheel", True)
        self.combo_threads.setEditable(True)
        self.combo_threads.lineEdit().setReadOnly(True)
        self.combo_threads.lineEdit().setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.combo_threads.lineEdit().setCursor(Qt.CursorShape.PointingHandCursor)
        max_threads = multiprocessing.cpu_count()
        self.combo_threads.addItems([str(i) for i in range(1, max_threads + 1)])
        saved_threads = str(self.config.get("engine_threads", ""))
        if self.combo_threads.findText(saved_threads) != -1:
            self.combo_threads.setCurrentText(saved_threads)
        else:
            self.combo_threads.setCurrentText(str(max(1, min(4, max_threads))))
        self.combo_threads.view().setMinimumWidth(scale(75))
        self.combo_threads.setProperty("class", "SmallCombo")
        self.repolish(self.combo_threads)
        self._fit_small_combo(self.combo_threads, min_width=scale(74))
        self.combo_threads.lineEdit().installEventFilter(self)

        self.combo_hash = QComboBox()
        self.combo_hash.setProperty("allow_wheel", True)
        self.combo_hash.setEditable(True)
        self.combo_hash.lineEdit().setReadOnly(True)
        self.combo_hash.lineEdit().setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.combo_hash.lineEdit().setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_hash.addItems(["16", "64", "128", "256", "512", "1024", "2048", "4096"])
        default_hash = str(get_default_engine_hash())
        saved_hash = str(resolve_engine_hash(self.config.get("engine_hash")))
        if self.combo_hash.findText(saved_hash) != -1:
            self.combo_hash.setCurrentText(saved_hash)
        elif self.combo_hash.findText(default_hash) != -1:
            self.combo_hash.setCurrentText(default_hash)
        else:
            self.combo_hash.setCurrentText("256")
        self.combo_hash.view().setMinimumWidth(scale(85))
        self.combo_hash.setProperty("class", "SmallCombo")
        self.repolish(self.combo_hash)
        self._fit_small_combo(self.combo_hash, min_width=scale(74))
        self.combo_hash.lineEdit().installEventFilter(self)

        self.combo_lines = QComboBox()
        self.combo_lines.setProperty("allow_wheel", True)
        self.combo_lines.setEditable(True)
        self.combo_lines.lineEdit().setReadOnly(True)
        self.combo_lines.lineEdit().setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.combo_lines.lineEdit().setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_lines.addItems([str(i) for i in range(1, 11)])
        saved_lines = str(self.config.get("engine_multipv", "3"))
        if self.combo_lines.findText(saved_lines) != -1:
            self.combo_lines.setCurrentText(saved_lines)
        else:
            self.combo_lines.setCurrentText("3")
        self.combo_lines.view().setMinimumWidth(scale(75))
        self.combo_lines.setProperty("class", "SmallCombo")
        self.repolish(self.combo_lines)
        self._fit_small_combo(self.combo_lines, min_width=scale(74))
        self.combo_lines.lineEdit().installEventFilter(self)

        self.combo_depth.currentTextChanged.connect(self._on_engine_setting_changed)
        self.combo_threads.currentTextChanged.connect(self._on_engine_setting_changed)
        self.combo_lines.currentTextChanged.connect(self._on_engine_setting_changed)
        self.combo_hash.currentTextChanged.connect(self._on_engine_setting_changed)

        # Stacked body: Page 0 = Variation lines, Page 1 = Clean Engine Settings form
        self.engine_body_stack = QStackedWidget()
        self.engine_body_stack.setObjectName("EngineBodyStack")
        self.engine_body_stack.setStyleSheet("#EngineBodyStack { background-color: transparent; }")

        self.table_engine = QTableWidget(0, 3)
        self.table_engine.setWordWrap(False)
        self.table_engine.setHorizontalHeaderLabels([
            tr_ui("creator.engine_col_score", "Bewertung"),
            tr_ui("creator.engine_col_depth", "Tiefe"),
            tr_ui("creator.engine_col_move", "Zug")
        ])
        for _c in range(3):
            _hi = self.table_engine.horizontalHeaderItem(_c)
            if _hi:
                if _c == 2:
                    _hi.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                else:
                    _hi.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_engine.verticalHeader().setVisible(False)
        self.table_engine.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table_engine.verticalHeader().setDefaultSectionSize(scale(35))
        self.table_engine.setAlternatingRowColors(True)
        self.table_engine.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_engine.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_engine.cellDoubleClicked.connect(self.on_engine_move_double_click)
        header_e = self.table_engine.horizontalHeader()
        header_e.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header_e.setMinimumSectionSize(scale(25))
        header_e.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header_e.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header_e.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header_e.setVisible(False)
        self.table_engine.setColumnWidth(0, scale(74))
        self.table_engine.setColumnWidth(1, scale(54))
        self.table_engine.setColumnHidden(1, True)
        self.table_engine.setItemDelegateForColumn(0, EngineScoreTextDelegate(self.table_engine))
        self.table_engine.setItemDelegateForColumn(2, EnginePvDelegate(self.table_engine))
        self.table_engine.setShowGrid(False)
        self.table_engine.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_engine.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table_engine.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        
        # Apply premium glassmorphic styling to match common moves
        self.table_engine.setStyleSheet(f"""
            QTableWidget {{
                background-color: transparent;
                alternate-background-color: rgba(62, 39, 35, 0.03);
                border: none;
            }}
            QHeaderView::section {{
                background-color: transparent;
                color: {COLORS['brown_text']};
                padding-left: {scale(6)}px;
                padding-right: {scale(6)}px;
                padding-top: {scale(4)}px;
                padding-bottom: {scale(4)}px;
                font-weight: bold;
                border: none;
                border-bottom: {scale(2)}px solid {COLORS['glass_border']};
            }}
            QTableWidget::item {{
                padding-left: {scale(6)}px;
                padding-right: {scale(6)}px;
                padding-top: {scale(4)}px;
                padding-bottom: {scale(4)}px;
                border-bottom: 1px solid rgba(62, 39, 35, 0.08);
            }}
            QTableWidget::item:hover {{
                background-color: rgba(211, 84, 0, 0.08);
            }}
            QTableWidget::item:selected {{
                background-color: rgba(211, 84, 0, 0.15);
                color: {COLORS['brown_text']};
            }}
            {get_tooltip_style()}
        """)
        self.table_engine.installEventFilter(self)
        self.engine_body_stack.addWidget(self.table_engine)

        # Page 1: Clean Lichess-style Engine Settings Panel (our own settings)
        settings_page = QWidget()
        settings_page.setObjectName("EngineSettingsPage")
        settings_page.setStyleSheet("#EngineSettingsPage { background-color: transparent; }")
        sp_layout = QVBoxLayout(settings_page)
        sp_layout.setContentsMargins(scale(8), scale(10), scale(8), scale(10))
        sp_layout.setSpacing(scale(10))

        def _add_engine_setting_row(label_text: str, widget: QWidget, suffix: str = ""):
            row_l = QHBoxLayout()
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(scale(8))
            lbl = QLabel(label_text)
            lbl.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 600; color: {COLORS['brown_text']};")
            row_l.addWidget(lbl, 1)
            row_l.addWidget(widget, 0)
            if suffix:
                lbl_s = QLabel(suffix)
                lbl_s.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']};")
                row_l.addWidget(lbl_s, 0)
            sp_layout.addLayout(row_l)

        _add_engine_setting_row(tr_ui("creator.engine_depth_label", "Tiefe:"), self.combo_depth)
        _add_engine_setting_row(tr_ui("creator.engine_lines_label", "Züge:"), self.combo_lines)
        _add_engine_setting_row(tr_ui("creator.engine_cores_label", "Kerne:"), self.combo_threads)
        _add_engine_setting_row(tr_ui("creator.engine_hash_label", "Arbeitsspeicher:"), self.combo_hash, "MB")

        self.chk_engine_use_cache = QCheckBox(
            tr_ui("creator.engine_use_cache", "Gespeicherte Analysen nutzen")
        )
        self.chk_engine_use_cache.setChecked(bool(self.config.get("engine_use_cache", True)))
        self.chk_engine_use_cache.setStyleSheet(
            f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['brown_text']};"
        )
        self.chk_engine_use_cache.toggled.connect(self._on_engine_setting_changed)
        sp_layout.addWidget(self.chk_engine_use_cache)

        self.chk_engine_cloud_eval = QCheckBox(
            tr_ui("creator.engine_use_cloud_eval", "Lichess Cloud-Analyse nutzen")
        )
        self.chk_engine_cloud_eval.setChecked(bool(self.config.get("engine_use_cloud_eval", True)))
        self.chk_engine_cloud_eval.setStyleSheet(
            f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['brown_text']};"
        )
        self.chk_engine_cloud_eval.toggled.connect(self._on_engine_setting_changed)
        sp_layout.addWidget(self.chk_engine_cloud_eval)

        self.btn_clear_engine_cache = QPushButton(
            tr_ui("creator.engine_clear_cache", "Analyse-Cache leeren")
        )
        self.btn_clear_engine_cache.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_engine_cache.setStyleSheet(f"""
            QPushButton {{
                font-size: {scale(12)}px;
                font-weight: 600;
                color: {COLORS['brown_text']};
                background-color: rgba(62, 39, 35, 0.06);
                border: 1px solid rgba(62, 39, 35, 0.16);
                border-radius: {scale(6)}px;
                padding: {scale(4)}px {scale(10)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(62, 39, 35, 0.12);
            }}
        """)
        self.btn_clear_engine_cache.clicked.connect(self._on_clear_engine_cache_clicked)
        sp_layout.addWidget(self.btn_clear_engine_cache)

        sp_layout.addStretch(1)

        self.engine_body_stack.addWidget(settings_page)
        self.engine_body_stack.setCurrentIndex(0)
        self.btn_engine_settings.toggled.connect(
            lambda checked: self.engine_body_stack.setCurrentIndex(1 if checked else 0)
        )
        evl.addWidget(self.engine_body_stack, 1)
        self.analysis_splitter.addWidget(engine_container)
        
        # Right Column: Single Unified Opening Databases Card (Primary + optional Secondary)
        common_container = QFrame()
        common_container.setObjectName("CommonMovesPill")
        self.repolish(common_container)
        cvl = QVBoxLayout(common_container)
        cvl.setContentsMargins(scale(6), scale(6), scale(6), scale(6))
        cvl.setSpacing(0)

        self.db_splitter = SectionDividerSplitter(Qt.Orientation.Vertical)
        self.db_splitter.setChildrenCollapsible(False)
        self.db_splitter.setHandleWidth(scale(14))
        self.db_splitter.setStyleSheet("QSplitter { background-color: transparent; }")

        # Keep hidden internal repertoire Elo combo & display label for backwards compatibility
        self.lbl_lichess_cat_display = QLabel(tr_ui("creator.db_label", "Datenbank: {elo}", elo=get_elo_display('high')))
        self.lbl_lichess_cat_display.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_lichess_cat_display.hide()

        self.combo_lichess_cat = QComboBox()
        self.combo_lichess_cat.setProperty("allow_wheel", True)
        self.combo_lichess_cat.addItems(["low", "mid", "high", "masters"])
        self.combo_lichess_cat.setCurrentText("high")
        self.combo_lichess_cat.currentTextChanged.connect(self.update_ui_from_fen)
        self.combo_lichess_cat.currentTextChanged.connect(
            lambda t: self.lbl_lichess_cat_display.setText(
                tr_ui("creator.db_label", "Datenbank: {elo}", elo=get_elo_display(t))
            )
        )
        self.combo_lichess_cat.hide()

        self.primary_db_card = DatabaseMovesCard(is_primary=True)
        self.primary_db_card.set_category("high", block_signals=True)
        self.primary_db_card.category_changed.connect(self._on_primary_db_changed)
        self.primary_db_card.toggle_second_db_requested.connect(self._toggle_second_db)
        self.primary_db_card.move_double_clicked.connect(self._play_common_move_uci)
        self.primary_db_card.fetch_requested.connect(self._on_manual_db_fetch)
        self.primary_db_card.token_setup_requested.connect(self._on_db_token_setup_requested)

        self.secondary_db_card = DatabaseMovesCard(is_primary=False)
        saved_second_elo = str(self.config.get("analysis_second_db_elo", "masters"))
        if saved_second_elo not in ("low", "mid", "high", "masters"):
            saved_second_elo = "masters"
        self.secondary_db_card.set_category(saved_second_elo, block_signals=True)
        self.secondary_db_card.category_changed.connect(self._on_secondary_db_changed)
        self.secondary_db_card.close_requested.connect(self._hide_second_db)
        self.secondary_db_card.move_double_clicked.connect(self._play_common_move_uci)
        self.secondary_db_card.fetch_requested.connect(self._on_manual_db_fetch)
        self.secondary_db_card.token_setup_requested.connect(self._on_db_token_setup_requested)

        second_db_enabled = bool(self.config.get("analysis_second_db_enabled", False))
        self.secondary_db_card.setVisible(second_db_enabled)
        self.primary_db_card.set_second_db_open(second_db_enabled)

        # Keep legacy table_common_moves attribute pointing at the primary DB card's table
        self.table_common_moves = self.primary_db_card.table
        self.primary_db_card.table.installEventFilter(self)
        self.secondary_db_card.table.installEventFilter(self)

        self.db_splitter.addWidget(self.primary_db_card)
        self.db_splitter.addWidget(self.secondary_db_card)
        self.db_splitter.setStretchFactor(0, 1)
        self.db_splitter.setStretchFactor(1, 1)
        cvl.addWidget(self.db_splitter, 1)

        self._lichess_live_threads = []
        self._lichess_live_fetched = set()
        self._lichess_live_pending = set()
        self._lichess_live_timer = QTimer(self)
        self._lichess_live_timer.setSingleShot(True)
        self._lichess_live_timer.setInterval(250)
        self._lichess_live_timer.timeout.connect(self._dispatch_live_db_fetches)

        self.analysis_splitter.addWidget(common_container)
        self.analysis_splitter.setStretchFactor(0, 1)
        self.analysis_splitter.setStretchFactor(1, 1)
        self.analysis_splitter.setSizes([scale(340), scale(340)])
        al.addWidget(self.analysis_splitter)
        
        # Rep. Loch Finder Tab
        self.tab_holes = QWidget()
        self.init_hole_finder_tab()
        
        # Rep. KONTROLLE Tab
        self.tab_kontrolle = QWidget()
        self.init_kontrolle_tab()
        
        # Transposition Finder Tab
        self.tab_transpositions = QWidget()
        self.init_transpositions_tab()
        
        # Store all possible tabs in a mapping
        self._all_tabs = {
            "DETAILS": (self.tab_details, tr_ui("creator.tab_details", "Details")),
            "ANALYSIS": (self.tab_analysis, tr_ui("creator.tab_analysis", "Analyse")),
            "HOLES": (self.tab_holes, tr_ui("creator.tab_holes", "Check")),
            "KONTROLLE": (self.tab_kontrolle, tr_ui("creator.tab_kontrolle", "Kontrollgang")),
            "TRANSPOSITIONS": (self.tab_transpositions, tr_ui("creator.tab_transpositions", "Transpositionen"))
        }
        
        self.apply_tab_visibility()
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self.right_splitter.addWidget(self.tabs)
        # Symmetrical layout for bottoms: Ensure tabs (Details panel) is flushed to bottom
        self.tabs.setContentsMargins(0, 0, 0, 0)
        
        # Set initial sizes so it looks like before (e.g., split 50/50 vertically)
        self.right_splitter.setSizes([scale(200), scale(260)])

        # Ensure "DETAILS" tab is selected by default on initial startup if visible
        for i in range(self.tabs.count()):
            if self.tabs.widget(i) == self.tab_details:
                self.tabs.setCurrentIndex(i)
                break

        self.main_splitter.addWidget(self.right_splitter)
        self.main_splitter.setStretchFactor(0, 1)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.splitterMoved.connect(self._on_splitter_moved)
        self._board_corner_controller = BoardCornerResizeController(
            self,
            self.board_container,
            self.board_panel,
            self.board_widget,
            self.main_splitter,
            adjust_callback=self.trigger_board_adjust,
            min_panel_width=scale(280),
        )
        h_handle = self.main_splitter.handle(1)
        if h_handle:
            h_handle.installEventFilter(self)

        # Pre-calculate initial splitter sizes to prevent startup resize snapping
        init_total_w = self.width() if self.width() > 100 else scale(1400)
        init_total_h = self.height() if self.height() > 100 else scale(900)
        init_board_w = max(scale(300), min(init_total_h - scale(70), init_total_w - scale(480)))
        init_tools_w = max(scale(480), init_total_w - init_board_w)
        self.main_splitter.setSizes([int(init_board_w), int(init_tools_w)])

        l.addWidget(self.main_splitter)

        # Floating Background Task Progress Indicator
        from opening_fenix.gui.widgets.task_progress_indicator import TaskProgressIndicator
        from opening_fenix.core.services.task_manager_service import get_task_manager
        self.task_indicator = TaskProgressIndicator(self)
        self.task_indicator.clicked.connect(self.open_task_center)
        get_task_manager().task_finished.connect(self._on_background_task_finished)

    def closeEvent(self, event):
        """Clean up background resources before closing."""
        self._is_closing = True
        try:
            from opening_fenix.gui.display_utils import save_last_display
            save_last_display(self)
        except Exception:
            pass
        arrow_flt = getattr(self, '_arrow_key_filter', None)
        if arrow_flt is not None:
            try:
                arrow_flt.detach()
            except Exception:
                pass
        from PyQt6.QtWidgets import QDialog, QApplication
        try:
            app = QApplication.instance()
            if app:
                app.removeEventFilter(self)
                if getattr(self, "_app_state_connected", False):
                    try:
                        app.applicationStateChanged.disconnect(self._on_application_state_changed)
                    except Exception:
                        pass
                    self._app_state_connected = False
        except Exception:
            pass
        for w in list(QApplication.topLevelWidgets()):
            if isinstance(w, QDialog) and w != self:
                try:
                    w.reject()
                except Exception:
                    try: w.close()
                    except Exception: pass

        if hasattr(self, 'save_timer') and self.save_timer:
            try:
                self.save_timer.stop()
                if getattr(self, 'details_changed', False):
                    self.save_current_details_now()
            except Exception:
                pass
        cloud_worker = getattr(self, '_cloud_eval_worker', None)
        if cloud_worker is not None:
            try:
                cloud_worker.stop()
                cloud_worker.wait(1000)
            except Exception:
                pass
            self._cloud_eval_worker = None
        eng_cache = getattr(self, '_engine_cache_service', None)
        if eng_cache is not None:
            try:
                eng_cache.close()
            except Exception:
                pass
            self._engine_cache_service = None

        self._flush_pending_db_eval()

        for timer_attr in (
            'hole_anim_timer',
            '_transpos_badge_timer',
            '_engine_analysis_debounce_timer',
            '_move_enrichment_timer',
            '_lichess_live_timer',
        ):
            tmr = getattr(self, timer_attr, None)
            if tmr:
                try:
                    tmr.stop()
                except Exception:
                    pass

        if not hasattr(CreatorWindow, '_detached_threads'):
            CreatorWindow._detached_threads = []

        def _retain_if_still_running(t):
            if t is not None and t.isRunning():
                if t not in CreatorWindow._detached_threads:
                    CreatorWindow._detached_threads.append(t)
                    try:
                        from opening_fenix.core.thread_registry import register_detached_thread, unregister_detached_thread
                        register_detached_thread(t)
                        t.finished.connect(lambda _t=t: unregister_detached_thread(_t))
                    except Exception:
                        pass
                    try:
                        t.setParent(None)
                    except Exception:
                        pass
                    try:
                        t.finished.connect(
                            lambda _t=t: CreatorWindow._detached_threads.remove(_t)
                            if _t in CreatorWindow._detached_threads else None
                        )
                    except Exception:
                        pass

        for attr_name in (
            'hole_thread', 'update_checker', 'lockout_worker', 'translation_thread',
            '_fen_index_thread', '_bfs_thread', '_path_quality_thread',
            '_instant_multipv_thread', '_global_transpos_thread'
        ):
            w = getattr(self, attr_name, None)
            if w and w.isRunning():
                try:
                    if hasattr(w, 'stop'):
                        w.stop()
                    if hasattr(w, 'cancel'):
                        w.cancel()
                    w.requestInterruption()
                    w.wait(2000)
                except Exception:
                    pass
                _retain_if_still_running(w)

        if hasattr(self, 'engine_thread') and self.engine_thread:
            try:
                self.engine_thread.stop_engine()
                self.engine_thread.running = False
                if not self.engine_thread.wait(1000):
                    if hasattr(self.engine_thread, 'engine') and self.engine_thread.engine:
                        try:
                            self.engine_thread.engine.close()
                        except Exception:
                            pass
                    self.engine_thread.terminate()
                    self.engine_thread.wait(500)
            except Exception:
                pass

        if hasattr(self, 'global_transpos_thread') and self.global_transpos_thread and self.global_transpos_thread.isRunning():
            try:
                self.global_transpos_thread.stop()
                self.global_transpos_thread.wait(200)
            except Exception:
                pass
            _retain_if_still_running(self.global_transpos_thread)

        if hasattr(self, 'enrichment_queue'):
            self.enrichment_queue.clear()
        if hasattr(self, 'enrichment_threads'):
            for t in list(self.enrichment_threads):
                try:
                    t.finished_signal.disconnect()
                except Exception:
                    pass
                try:
                    if t.isRunning():
                        t.requestInterruption()
                        t.wait(100)
                except Exception:
                    pass
                _retain_if_still_running(t)
            self.enrichment_threads.clear()

        for pool_attr in ('_retired_threads', '_dying_hole_threads'):
            pool = getattr(self, pool_attr, None)
            if pool:
                for t in list(pool):
                    try:
                        if t.isRunning():
                            if hasattr(t, 'stop'):
                                t.stop()
                            t.requestInterruption()
                            t.wait(200)
                    except Exception:
                        pass
                    _retain_if_still_running(t)
                pool.clear()
            
        if hasattr(self, 'backend') and self.backend:
            try:
                self.backend.close()
            except Exception:
                pass

        try:
            self.closed.emit()
        except Exception:
            pass
        super().closeEvent(event)

if __name__ == "__main__":
    app = QApplication(sys.argv)
    setup_app_palette(app)
    window = CreatorWindow()
    window.show()
    sys.exit(app.exec())
