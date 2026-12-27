_detached_threads_keepalive = []
import os
import sqlite3
import threading
from collections import OrderedDict
from typing import Optional, Dict, Tuple

from PyQt6 import sip
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QWidget, QFormLayout, QLabel, QScrollArea, QFrame, QGroupBox, QPushButton, QLineEdit, QFileDialog, 
    QMessageBox, QStackedWidget, QTextEdit, QApplication, QSizePolicy, QHeaderView, QTableWidget, QTableWidgetItem, QRadioButton,
    QInputDialog, QAbstractItemView
)
from PyQt6.QtCore import Qt, QSize, pyqtSignal, QTimer, QThread
from PyQt6.QtGui import QFont, QFontMetrics, QPixmap, QColor, QImageReader

from opening_fenix.core.data_tools import (
    get_base_path, get_user_dir
)
from opening_fenix.core.utils import (
    get_repertoire_db_path
)
from opening_fenix.core.translation import tr_ui, tr_widget, translator
from opening_fenix.core.services.repertoire_core_service import (
    get_repertoire_levels_fast
)
from opening_fenix.core.services.backup_service import (
    import_repertoire_from_external_zip, validate_backup_zip,
)
from opening_fenix.gui.styles import COLORS, get_bw_glass_style, set_consistent_icon
from opening_fenix.gui.scaling import scale


from opening_fenix.gui.widgets.controls import (
    NoWheelComboBox, NoWheelSpinBox, ToggleSwitch,
)

def _fmt_int(value: int) -> str:
    """Formats an integer with locale-appropriate thousands separators."""
    s = f"{int(value):,}"
    return s.replace(",", ".") if translator.current_lang == "de" else s


def _fmt_float(value: float, decimals: int = 1) -> str:
    """Formats a float with locale-appropriate decimal separator."""
    s = f"{float(value):.{decimals}f}"
    return s.replace(".", ",") if translator.current_lang == "de" else s

_scaled_pixmap_cache: OrderedDict = OrderedDict()
_predecoded_qimage_cache: OrderedDict = OrderedDict()
_MAX_PIXMAP_CACHE = 96


def invalidate_scaled_pixmap_cache(path: Optional[str] = None) -> None:
    try:
        from opening_fenix.creator.repo_selection_dialog import invalidate_cover_path_cache
        invalidate_cover_path_cache()
    except Exception:
        pass
    if path is None:
        _scaled_pixmap_cache.clear()
        _predecoded_qimage_cache.clear()
    else:
        for k in [k for k in _scaled_pixmap_cache if k[0] == path]:
            _scaled_pixmap_cache.pop(k, None)
        for k in [k for k in _predecoded_qimage_cache if k[0] == path]:
            _predecoded_qimage_cache.pop(k, None)


def predecode_scaled_qimage(path_or_default: Optional[str], width: int, height: int) -> None:
    """Thread-safe background pre-decoder that loads and scales a QImage into _predecoded_qimage_cache."""
    key = (path_or_default or "__default_logo__", width, height)
    if key in _scaled_pixmap_cache or key in _predecoded_qimage_cache:
        return
    target_size = QSize(width, height)
    target_path = path_or_default if (path_or_default and path_or_default != "__default_logo__") else os.path.join(get_base_path(), "assets", "Logo", "Logo.png")
    if not target_path or not os.path.exists(target_path):
        return
    try:
        reader = QImageReader(target_path)
        reader.setAutoTransform(True)
        orig_size = reader.size()
        if orig_size.isValid() and not orig_size.isEmpty():
            scaled_size = orig_size.scaled(target_size, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            reader.setScaledSize(scaled_size)
            img = reader.read()
            if not img.isNull():
                _predecoded_qimage_cache[key] = img
                while len(_predecoded_qimage_cache) > _MAX_PIXMAP_CACHE:
                    _predecoded_qimage_cache.popitem(last=False)
    except Exception:
        pass


_PREWARM_ASSETS_LOCK = threading.Lock()


def get_priority_prewarm_repertoires(profile_name: Optional[str] = None, explicit_active: Optional[list] = None) -> list:
    """
    Returns an ordered, deduplicated list of priority repertoires to prewarm:
    1) Active/visible repertoires of the specified or last-used profile (ordered by due count / rating)
    2) Creator favorite repertoires from config.json
    """
    from opening_fenix.core.services.repertoire_core_service import RepertoireService
    from opening_fenix.creator.repo_selection_dialog import _load_favorite_repertoires
    from opening_fenix.core.utils import get_last_active_profile_name, is_free_training_profile

    try:
        all_existing = set(RepertoireService().get_all_repertoires())
    except Exception:
        all_existing = set()
    if not all_existing:
        return []

    active_repos = []
    if explicit_active is not None:
        active_repos = [r for r in explicit_active if r in all_existing]
    else:
        target_profile = profile_name or get_last_active_profile_name()
        if target_profile and not is_free_training_profile(target_profile):
            prof_db = os.path.join(get_user_dir(), "profiles", f"{target_profile}.db")
            if os.path.exists(prof_db):
                conn = None
                try:
                    conn = sqlite3.connect(prof_db, timeout=2.0)
                    rows = conn.execute(
                        "SELECT repertoire_name FROM user_repertoire_settings "
                        "ORDER BY COALESCE(last_due_count, 0) DESC, COALESCE(rating, 800.0) DESC, repertoire_name ASC"
                    ).fetchall()
                    active_repos = [r[0] for r in rows if r and r[0] in all_existing]
                except Exception:
                    pass
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass

    favorites = sorted([r for r in _load_favorite_repertoires() if r in all_existing], key=str.lower)

    seen = set()
    ordered = []
    for r in active_repos:
        if r not in seen:
            seen.add(r)
            ordered.append(r)
    for r in favorites:
        if r not in seen:
            seen.add(r)
            ordered.append(r)
    return ordered


def prewarm_priority_repertoire_assets(
    profile_name: Optional[str] = None,
    explicit_active: Optional[list] = None,
    first_stat_repo: Optional[str] = None,
) -> list:
    """
    Thread-safe background prewarmer for targeted priority repertoires (active profile + Creator favorites):
    - Loads assets/openings.json (~1.5 MB) for instant Creator opening detection
    - Warms fast card metadata (levels + comment languages)
    - Pre-decodes cover QImages once at 140px and derives 48px in memory
    - Optionally warms full stats for `first_stat_repo`
    """
    with _PREWARM_ASSETS_LOCK:
        try:
            from opening_fenix.core.services.opening_name_service import load_openings_database
            load_openings_database()
        except Exception:
            pass

        priority_repos = get_priority_prewarm_repertoires(
            profile_name=profile_name,
            explicit_active=explicit_active,
        )
        try:
            from opening_fenix.core.services.repertoire_core_service import get_repertoire_card_meta_fast
            from opening_fenix.core.paths import get_repertoire_cover_path
            from opening_fenix.creator.repo_selection_dialog import (
                predecode_repo_thumb_qimage, _REPO_THUMB_QIMAGE_CACHE
            )
            sz_card = scale(48)
            sz_thumb = scale(140)
            predecode_scaled_qimage(None, sz_card, sz_card)
            for repo_name in priority_repos:
                get_repertoire_card_meta_fast(repo_name)
                try:
                    from opening_fenix.core.services.repertoire_core_service import get_repertoire_lichess_elos_fast
                    get_repertoire_lichess_elos_fast(repo_name)
                except Exception:
                    pass
                cov = get_repertoire_cover_path(repo_name)
                if cov:
                    predecode_repo_thumb_qimage(cov, sz_thumb, sz_thumb)
                    card_key = (cov, sz_card, sz_card)
                    if card_key not in _predecoded_qimage_cache:
                        thumb_img = _REPO_THUMB_QIMAGE_CACHE.get((cov, sz_thumb, sz_thumb))
                        if thumb_img is not None and not thumb_img.isNull():
                            _predecoded_qimage_cache[card_key] = thumb_img.scaled(
                                sz_card, sz_card,
                                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                Qt.TransformationMode.SmoothTransformation
                            )
                            while len(_predecoded_qimage_cache) > _MAX_PIXMAP_CACHE:
                                _predecoded_qimage_cache.popitem(last=False)
                        else:
                            predecode_scaled_qimage(cov, sz_card, sz_card)

            if first_stat_repo:
                TrainerRepoStatsWorker(None, first_stat_repo).run()
        except Exception:
            pass
        return priority_repos


def get_cached_scaled_pixmap(path_or_default: Optional[str], width: int, height: int) -> QPixmap:
    """Returns a cached QPixmap scaled to width x height, avoiding repeated disk reads and bilinear scaling."""
    key = (path_or_default or "__default_logo__", width, height)
    cached = _scaled_pixmap_cache.get(key)
    if cached is not None and not cached.isNull():
        _scaled_pixmap_cache.move_to_end(key)
        return cached

    pre_img = _predecoded_qimage_cache.get(key)
    if pre_img is not None and not pre_img.isNull():
        pix = QPixmap.fromImage(pre_img)
        _scaled_pixmap_cache[key] = pix
        _scaled_pixmap_cache.move_to_end(key)
        while len(_scaled_pixmap_cache) > _MAX_PIXMAP_CACHE:
            _scaled_pixmap_cache.popitem(last=False)
        return pix

    target_size = QSize(width, height)
    if path_or_default and path_or_default != "__default_logo__" and os.path.exists(path_or_default):
        reader = QImageReader(path_or_default)
        reader.setAutoTransform(True)
        orig_size = reader.size()
        if orig_size.isValid() and not orig_size.isEmpty():
            scaled_size = orig_size.scaled(target_size, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            reader.setScaledSize(scaled_size)
            img = reader.read()
            if not img.isNull():
                pix = QPixmap.fromImage(img)
            else:
                pix = QPixmap(path_or_default).scaled(
                    width, height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation
                )
        else:
            pix = QPixmap(path_or_default).scaled(
                width, height,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            )
    else:
        logo_path = os.path.join(get_base_path(), "assets", "Logo", "Logo.png")
        if os.path.exists(logo_path):
            reader = QImageReader(logo_path)
            reader.setAutoTransform(True)
            orig_size = reader.size()
            if orig_size.isValid() and not orig_size.isEmpty():
                scaled_size = orig_size.scaled(target_size, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
                reader.setScaledSize(scaled_size)
                img = reader.read()
                pix = QPixmap.fromImage(img) if not img.isNull() else QPixmap(logo_path)
            else:
                pix = QPixmap(logo_path)
        else:
            pix = QPixmap()

    _scaled_pixmap_cache[key] = pix
    _scaled_pixmap_cache.move_to_end(key)
    while len(_scaled_pixmap_cache) > _MAX_PIXMAP_CACHE:
        _scaled_pixmap_cache.popitem(last=False)
    return pix


_trainer_repo_stats_cache: "OrderedDict[Tuple[str, str], Tuple[Tuple[int, int, int, int], str, dict]]" = OrderedDict()


class TrainerRepoStatsWorker(QThread):
    stats_ready = pyqtSignal(dict)

    def __init__(self, main_window, repo_name):
        super().__init__()
        self.repo_name = repo_name

    def run(self):
        from opening_fenix.core.db.database import DatabaseManager
        from opening_fenix.core.utils import get_repertoire_db_path, get_repertoire_comment_stats
        from opening_fenix.core.services.repertoire_core_service import fetch_repertoire_info, _get_db_file_sig
        from opening_fenix.core.translation import translator
        
        if self.isInterruptionRequested():
            return

        db_path = get_repertoire_db_path(self.repo_name)
        abs_db_path = os.path.abspath(db_path) if db_path else ""
        sig = _get_db_file_sig(abs_db_path) if abs_db_path else (0, 0, 0, 0)
        cur_lang = getattr(translator, "current_lang", "de")
        cache_key = (self.repo_name, abs_db_path)
        if sig != (0, 0, 0, 0):
            cached = _trainer_repo_stats_cache.get(cache_key)
            if cached is not None and cached[0] == sig and cached[1] == cur_lang:
                if not self.isInterruptionRequested():
                    self.stats_ready.emit(dict(cached[2]))
                return

        if not db_path or not os.path.isfile(db_path):
            return

        db_manager = DatabaseManager(db_path, read_only=True)
        session = db_manager.get_session()
        
        try:
            if self.isInterruptionRequested():
                return
            try:
                info = fetch_repertoire_info(session, self.repo_name, fast_only=False)
            except Exception as ro_err:
                if "no such column" in str(ro_err).lower() or "no such table" in str(ro_err).lower():
                    session.close()
                    db_manager.close()
                    db_manager = DatabaseManager(db_path, read_only=False)
                    session = db_manager.get_session()
                    info = fetch_repertoire_info(session, self.repo_name, fast_only=False)
                else:
                    raise
            if self.isInterruptionRequested():
                return
            info["comment_stats"] = get_repertoire_comment_stats(session)
            if self.isInterruptionRequested():
                return
            if sig != (0, 0, 0, 0):
                _trainer_repo_stats_cache[cache_key] = (sig, cur_lang, dict(info))
                while len(_trainer_repo_stats_cache) > 64:
                    _trainer_repo_stats_cache.popitem(last=False)
            self.stats_ready.emit(info)
        except Exception as e:
            from opening_fenix.core.logger import logger
            logger.error(f"TrainerRepoStatsWorker error for {self.repo_name}: {e}")
            if not self.isInterruptionRequested():
                self.stats_ready.emit({"name": self.repo_name, "levels": [], "moves": "Fehler", "level_details": []})
        finally:
            try: session.close()
            except Exception: pass
            try: db_manager.close()
            except Exception: pass


_TITLE_FONTS_CACHE: Dict[int, QFontMetrics] = {}


def _get_title_font_metrics(px_size: int) -> QFontMetrics:
    fm = _TITLE_FONTS_CACHE.get(px_size)
    if fm is None:
        f = QFont("Segoe UI")
        f.setBold(True)
        f.setPixelSize(px_size)
        fm = QFontMetrics(f)
        _TITLE_FONTS_CACHE[px_size] = fm
    return fm


class RepertoireConfigCard(QFrame):
    clicked = pyqtSignal()
    
    def __init__(self, repo_name, is_active, parent_dlg):
        super().__init__()
        self.repo_name = repo_name
        self.is_active = is_active
        self.parent_dlg = parent_dlg
        self.main_window = parent_dlg.main_window
        self._last_title_best_pt = 15
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.init_ui()
        self.update_style()
        
    def init_ui(self):
        from opening_fenix.core.paths import get_repertoire_cover_path
        
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(scale(14), scale(10), scale(14), scale(10))
        self.layout.setSpacing(scale(14))
        
        # 1. Cover Image
        self.lbl_cover = QLabel()
        self.lbl_cover.setObjectName("RepoCover")
        self.lbl_cover.setFixedSize(scale(48), scale(48))
        cover_path = get_repertoire_cover_path(self.repo_name)
        pix = get_cached_scaled_pixmap(cover_path, scale(48), scale(48))
        self.lbl_cover.setPixmap(pix)
        self.layout.addWidget(self.lbl_cover)
        
        # 2. Info Container (direct layout to avoid 2 extra QWidgets per card)
        self.info_widget = self
        self.info_layout = QVBoxLayout()
        self.info_layout.setContentsMargins(0, 0, 0, 0)
        self.info_layout.setSpacing(scale(4))
        
        self.lbl_name = QLabel(self.repo_name)
        self.lbl_name.setObjectName("RepoName")
        self.lbl_name.setWordWrap(True)
        self.lbl_name.setMinimumWidth(0)
        self.lbl_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.info_layout.addWidget(self.lbl_name)
        
        self.levels_elo_map = {}

        self.elo_layout = QHBoxLayout()
        self.elo_layout.setContentsMargins(0, 0, 0, 0)
        self.elo_layout.setSpacing(scale(8))
        
        self.lbl_elo = QLabel("🎓 1500 Elo")
        self.lbl_elo.setObjectName("RepoElo")
        self.elo_layout.addWidget(self.lbl_elo)
        
        self.btn_toggle = ToggleSwitch()
        self.btn_toggle.setChecked(self.is_active)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.clicked.connect(self.toggle_active)
        self.elo_layout.addWidget(self.btn_toggle)
        self.elo_layout.addStretch()
        self.info_layout.addLayout(self.elo_layout)
        
        self.combo_level = NoWheelComboBox()
        self.combo_level.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_level.setMinimumWidth(scale(120))
        self.combo_level.setFixedHeight(scale(32))
        self.combo_lang = NoWheelComboBox()
        self.combo_lang.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_lang.setMinimumWidth(scale(120))
        self.combo_lang.setFixedHeight(scale(32))
        # Opponent-Elo switch: only exists for multi-Elo courses, single-Elo cards look unchanged
        self.combo_prio_elo = NoWheelComboBox()
        self.combo_prio_elo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_prio_elo.setMinimumWidth(scale(120))
        self.combo_prio_elo.setFixedHeight(scale(32))
        self.combo_prio_elo.setToolTip(tr_ui(
            "open_training.card_prio_elo_tooltip",
            "Gegner-Stärke, nach der die Zugreihenfolge gewichtet wird."
        ))

        self._meta_loaded = False
        if self.is_active:
            self.ensure_meta_loaded()
        self.combo_level.currentIndexChanged.connect(self.on_level_changed)
        self.info_layout.addWidget(self.combo_level)
        self.combo_lang.currentIndexChanged.connect(self.on_lang_changed)
        self.info_layout.addWidget(self.combo_lang)
        self.combo_prio_elo.currentIndexChanged.connect(self.on_prio_elo_changed)
        self.info_layout.addWidget(self.combo_prio_elo)
        
        self.layout.addLayout(self.info_layout, 1)
        
        self.lbl_elo.setVisible(self.is_active)
        self.combo_level.setVisible(self.is_active)
        self.combo_lang.setVisible(self.is_active)
        self._apply_prio_elo_visibility()
        
        self._apply_active_card_height()
        self.adjust_title_font()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not getattr(self, "_title_font_pending", False):
            self._title_font_pending = True
            QTimer.singleShot(0, self._run_deferred_adjust_title_font)

    def _run_deferred_adjust_title_font(self):
        self._title_font_pending = False
        if not sip.isdeleted(self):
            self.adjust_title_font()

    def adjust_title_font(self):
        if not hasattr(self, 'lbl_name'):
            return
        w = self.width()
        if not self.isVisible() and w >= 500:
            avail_w = scale(185)
        else:
            avail_w = max(50, w - scale(48) - scale(42))
        cache_key = (avail_w, self.is_active)
        if getattr(self, '_last_title_font_key', None) == cache_key:
            return
        self._last_title_font_key = cache_key
        if not self.is_active:
            avail_h = self.height() - scale(16) - scale(22) - scale(4)
            if avail_h <= 10 or (not self.isVisible() and self.height() >= 200):
                avail_h = scale(34)
            max_pt = 15
            min_pt = 9
        else:
            avail_h = scale(44)
            max_pt = 15
            min_pt = 11

        text = self.repo_name
        best_pt = min_pt
        for pt in range(max_pt, min_pt - 1, -1):
            fm = _get_title_font_metrics(scale(pt))
            rect = fm.boundingRect(0, 0, avail_w, 1000, Qt.TextFlag.TextWordWrap, text)
            if rect.height() <= avail_h and rect.width() <= avail_w:
                best_pt = pt
                break
        if getattr(self, '_last_title_best_pt', None) != best_pt:
            self._last_title_best_pt = best_pt
            if best_pt == 15:
                self.lbl_name.setStyleSheet("")
            else:
                self.lbl_name.setStyleSheet(f"font-weight: 700; font-size: {scale(best_pt)}px;")

    def get_selected_level_elo(self):
        level = self.combo_level.currentData() if hasattr(self, 'combo_level') else None
        tm = getattr(self.main_window, 'training_manager', None)
        if level is None and tm and hasattr(tm, 'get_active_level'):
            level = tm.get_active_level(self.repo_name)
        if hasattr(self, 'levels_elo_map') and level in self.levels_elo_map:
            return self.levels_elo_map[level]
        return 1500

    def populate_levels(self, prefetched_levels=None):
        self.levels_elo_map = {}
        levels = prefetched_levels if prefetched_levels is not None else get_repertoire_levels_fast(self.repo_name)
        active_lvl = 1
        tm = getattr(self.main_window, 'training_manager', None)
        if tm and hasattr(tm, 'get_active_level'):
            active_lvl = tm.get_active_level(self.repo_name)

        self.combo_level.blockSignals(True)
        self.combo_level.clear()
        for lvl in levels:
            lvl_order = lvl['order']
            self.levels_elo_map[lvl_order] = int(lvl.get('target_elo') or 1500)
            self.combo_level.addItem(f"Lvl {lvl_order}: {lvl['name']}", lvl_order)
        
        idx = self.combo_level.findData(active_lvl)
        if idx != -1: self.combo_level.setCurrentIndex(idx)
        self.combo_level.blockSignals(False)

    def toggle_active(self):
        self.is_active = not self.is_active
        self.btn_toggle.blockSignals(True)
        self.btn_toggle.setChecked(self.is_active)
        self.btn_toggle.blockSignals(False)
        
        self.lbl_elo.setVisible(self.is_active)
        self.combo_level.setVisible(self.is_active)
        self.combo_lang.setVisible(self.is_active)
        self._apply_prio_elo_visibility()
        
        self._apply_active_card_height()
        self.adjust_title_font()
        
        if self.main_window and hasattr(self.main_window, 'training_manager'):
            self.main_window.training_manager.set_repo_visibility(self.repo_name, self.is_active)
            if hasattr(self.main_window, 'refresh_repertoire_buttons'):
                self.main_window.refresh_repertoire_buttons()
        self.update_style()
        self.clicked.emit()
        self.parent_dlg.refresh_trainer_repertoire_cards()

    def _has_multiple_prio_elos(self) -> bool:
        return hasattr(self, 'combo_prio_elo') and self.combo_prio_elo.count() > 1

    def _apply_prio_elo_visibility(self):
        if hasattr(self, 'combo_prio_elo'):
            self.combo_prio_elo.setVisible(self.is_active and self._has_multiple_prio_elos())

    def _apply_active_card_height(self):
        extra = scale(40) if (self.is_active and self._has_multiple_prio_elos()) else 0
        if self.is_active:
            self.setMinimumHeight(scale(168) + extra)
            self.setMaximumHeight(scale(198) + extra)
        else:
            self.setMinimumHeight(scale(78))
            self.setMaximumHeight(scale(78))

    def ensure_meta_loaded(self):
        """Lazily loads level, comment language, and priority-Elo metadata on first activation."""
        if getattr(self, "_meta_loaded", False):
            return
        self._meta_loaded = True
        from opening_fenix.core.services.repertoire_core_service import get_repertoire_card_meta_fast
        prefetched_levels, prefetched_langs = get_repertoire_card_meta_fast(self.repo_name)
        self.combo_level.blockSignals(True)
        self.combo_lang.blockSignals(True)
        self.populate_levels(prefetched_levels=prefetched_levels)
        self.lbl_elo.setText(f"🎓 {self.get_selected_level_elo()} Elo")
        self.populate_comment_languages(prefetched_langs=prefetched_langs)
        self.combo_level.blockSignals(False)
        self.combo_lang.blockSignals(False)
        self.populate_priority_elos()

    def populate_priority_elos(self):
        from opening_fenix.core.services.repertoire_core_service import get_repertoire_lichess_elos_fast
        from opening_fenix.core.utils import get_elo_display
        default_elo, available = get_repertoire_lichess_elos_fast(self.repo_name)
        tm = getattr(self.main_window, 'training_manager', None)
        current = default_elo
        if tm and hasattr(tm, 'get_active_lichess_elo') and len(available) > 1:
            try:
                current = tm.get_active_lichess_elo(self.repo_name) or default_elo
            except Exception:
                current = default_elo
        self.combo_prio_elo.blockSignals(True)
        self.combo_prio_elo.clear()
        if len(available) > 1:
            for k in available:
                self.combo_prio_elo.addItem(f"🎯 {get_elo_display(k)}", k)
            idx = self.combo_prio_elo.findData(current)
            self.combo_prio_elo.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_prio_elo.blockSignals(False)

    def on_prio_elo_changed(self):
        elo = self.combo_prio_elo.currentData()
        tm = getattr(self.main_window, 'training_manager', None)
        if elo and tm and hasattr(tm, 'set_active_lichess_elo'):
            tm.set_active_lichess_elo(elo, self.repo_name)
            if hasattr(self.main_window, 'repertoire_manager') and getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) == self.repo_name:
                if hasattr(self.main_window, 'update_notation_display'):
                    self.main_window.update_notation_display()

    def on_level_changed(self):
        level = self.combo_level.currentData()
        if level is not None and self.main_window and hasattr(self.main_window, 'training_manager'):
            self.main_window.training_manager.set_active_level(level, self.repo_name)
            self.lbl_elo.setText(f"🎓 {self.get_selected_level_elo()} Elo")
            self.populate_comment_languages()
            if hasattr(self.main_window, 'repertoire_manager') and getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) == self.repo_name:
                if hasattr(self.main_window, 'update_notation_display'):
                    self.main_window.update_notation_display()

    def populate_comment_languages(self, prefetched_langs=None, prefetched_stats=None):
        from opening_fenix.core.services.repertoire_core_service import (
            get_repertoire_comment_languages_fast,
            get_repertoire_comment_language_stats_fast,
            get_cached_repertoire_comment_language_stats,
        )
        from opening_fenix.core.translation import tr_ui, translator
        from opening_fenix.core.utils import (
            resolve_auto_comment_language,
            get_comment_lang_counts_for_level,
        )

        if prefetched_langs is None:
            available = get_repertoire_comment_languages_fast(self.repo_name)
            comment_stats = (
                prefetched_stats
                if prefetched_stats is not None
                else get_repertoire_comment_language_stats_fast(self.repo_name)
            )
        else:
            available = prefetched_langs
            if prefetched_stats is not None:
                comment_stats = prefetched_stats
            else:
                cached_stats = get_cached_repertoire_comment_language_stats(self.repo_name)
                if isinstance(cached_stats, dict):
                    overall_langs = (cached_stats.get("overall") or {}).get("langs") or {}
                    if {str(k).lower() for k in overall_langs.keys()} == {str(l).lower() for l in available}:
                        comment_stats = cached_stats
                    else:
                        comment_stats = None
                else:
                    comment_stats = None

        curr_lang = "auto"
        tm = getattr(self.main_window, 'training_manager', None)
        if tm and hasattr(tm, 'get_comment_language'):
            curr_lang = tm.get_comment_language(self.repo_name) or "auto"

        selected_level = self.combo_level.currentData() if hasattr(self, 'combo_level') else None
        if selected_level is None and tm and hasattr(tm, 'get_active_level'):
            try:
                selected_level = tm.get_active_level(self.repo_name)
            except Exception:
                selected_level = None

        raw_app_lang = (getattr(translator, "current_lang", None) or "de").lower()
        app_lang_upper = raw_app_lang.upper()
        resolved_lang = resolve_auto_comment_language(
            app_lang=raw_app_lang,
            available_langs=available,
            comment_stats=comment_stats,
            active_level=selected_level,
        ).upper()
        if available and resolved_lang != app_lang_upper:
            total_in_scope, counts_in_scope = get_comment_lang_counts_for_level(comment_stats, selected_level)
            app_count = counts_in_scope.get(raw_app_lang, 0)
            if total_in_scope > 0 and app_count > 0:
                pct = int(round((app_count / total_in_scope) * 100))
                self.combo_lang.setToolTip(
                    tr_ui(
                        "open_training.card_comment_lang_tooltip_low_coverage",
                        "Sprache der Zugkommentare für dieses Repertoire.\nAuto folgt der Programmsprache ({app_lang}), nutzt aber {resolved_lang}, da in diesem Level nur {pct}% der Kommentare auf {app_lang} vorliegen.",
                    ).format(app_lang=app_lang_upper, resolved_lang=resolved_lang, pct=pct)
                )
            else:
                self.combo_lang.setToolTip(
                    tr_ui(
                        "open_training.card_comment_lang_tooltip_fallback",
                        "Sprache der Zugkommentare für dieses Repertoire.\nAuto folgt der Programmsprache ({app_lang}), nutzt aber {resolved_lang}, da keine {app_lang}-Kommentare vorhanden sind.",
                    ).format(app_lang=app_lang_upper, resolved_lang=resolved_lang)
                )
        else:
            self.combo_lang.setToolTip(
                tr_ui(
                    "open_training.card_comment_lang_tooltip",
                    "Sprache der Zugkommentare für dieses Repertoire.\nAuto folgt der Programmsprache (aktuell: {lang}).",
                ).format(lang=resolved_lang)
            )

        self.combo_lang.blockSignals(True)
        self.combo_lang.clear()

        if not available:
            self.combo_lang.addItem(tr_ui("open_training.card_no_comments", "💬 Keine Kommentare"), "auto")
            self.combo_lang.setEnabled(False)
        else:
            self.combo_lang.setEnabled(True)
            auto_label = tr_ui("open_training.card_comment_lang_auto", "💬 Kommentare: Auto ({lang})").format(lang=resolved_lang)
            self.combo_lang.addItem(auto_label, "auto")
            if len(available) > 1 or curr_lang == "all":
                self.combo_lang.addItem(tr_ui("open_training.card_comment_lang_all", "💬 Kommentare: Alle"), "all")
            for lang_code in available:
                code_lower = lang_code.lower()
                if code_lower == "de":
                    label = tr_ui("open_training.card_comment_lang_de", "💬 Kommentare: Deutsch")
                elif code_lower == "en":
                    label = tr_ui("open_training.card_comment_lang_en", "💬 Kommentare: Englisch")
                else:
                    label = tr_ui("open_training.card_comment_lang_other", "💬 Kommentare: {lang}").format(lang=code_lower.upper())
                self.combo_lang.addItem(label, code_lower)

        idx = self.combo_lang.findData(curr_lang)
        if idx != -1:
            self.combo_lang.setCurrentIndex(idx)
        else:
            self.combo_lang.setCurrentIndex(0)
        self.combo_lang.blockSignals(False)

    def on_lang_changed(self):
        lang = self.combo_lang.currentData()
        if lang is not None and self.main_window and hasattr(self.main_window, 'training_manager'):
            self.main_window.training_manager.set_comment_language(lang, self.repo_name)
            if hasattr(self.main_window, 'repertoire_manager') and getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) == self.repo_name:
                if hasattr(self.main_window, 'update_notation_display'):
                    self.main_window.update_notation_display()

    def update_style(self):
        is_selected = (hasattr(self.parent_dlg, "selected_trainer_repo") and self.parent_dlg.selected_trainer_repo == self.repo_name)
        state = (is_selected, self.is_active)
        if getattr(self, '_current_style_state', None) == state:
            return
        prev_state = getattr(self, '_current_style_state', None)
        self._current_style_state = state

        active_str = "true" if self.is_active else "false"
        selected_str = "true" if is_selected else "false"
        self.setProperty("active", active_str)
        self.setProperty("selected", selected_str)
        if hasattr(self, 'lbl_name'):
            self.lbl_name.setProperty("active", active_str)
        if hasattr(self, 'lbl_cover'):
            self.lbl_cover.setProperty("active", active_str)

        if prev_state is not None:
            if hasattr(self, 'lbl_name') and prev_state[1] != self.is_active:
                self.lbl_name.style().unpolish(self.lbl_name)
                self.lbl_name.style().polish(self.lbl_name)
            if hasattr(self, 'lbl_cover') and prev_state[1] != self.is_active:
                self.lbl_cover.style().unpolish(self.lbl_cover)
                self.lbl_cover.style().polish(self.lbl_cover)
            self.style().unpolish(self)
            self.style().polish(self)

    def mousePressEvent(self, event):
        child = self.childAt(event.position().toPoint())
        if child and (child == self.combo_level or self.combo_level.isAncestorOf(child) or child == self.btn_toggle):
            super().mousePressEvent(event)
            return
        
        self.parent_dlg.selected_trainer_repo = self.repo_name
        self.parent_dlg.on_trainer_repo_selected(self.repo_name)
        self.parent_dlg.update_trainer_card_selection_highlights()
        self.clicked.emit()
        super().mousePressEvent(event)


# ─── Diagnostic & Delete Level Dialogs (Preserved from RepoSettingsDialog) ─

class DiagnosticDialog(QDialog):
    def __init__(self, backend, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.setWindowTitle(tr_ui("repo_settings.diag_title", "Datenbank-Diagnose"))
        self.setMinimumSize(scale(560), scale(470))
        self.backend = backend
        self.setStyleSheet(get_bw_glass_style())
        self.init_ui()
        self.run_diagnostic()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(scale(15))
        layout.setContentsMargins(scale(20), scale(20), scale(20), scale(20))

        self.lbl_info = QLabel(tr_ui("repo_settings.diag_checking", "Überprüfe Repertoire-Struktur..."))
        self.lbl_info.setStyleSheet(f"font-weight: bold; font-size: {scale(16)}px;")
        layout.addWidget(self.lbl_info)
        
        self.txt_results = QTextEdit()
        self.txt_results.setReadOnly(True)
        self.txt_results.setMinimumHeight(scale(340))
        self.txt_results.setStyleSheet(
            f"QTextEdit {{ background-color: white; border-radius: {scale(8)}px; border: 1px solid rgba(0,0,0,0.1); padding: {scale(10)}px; }}"
        )
        layout.addWidget(self.txt_results)
        
        h_btn = QHBoxLayout()
        self.btn_repair = QPushButton(tr_widget("repo_settings.btn_repair_issues", "🔧 Probleme beheben"))
        self.btn_repair.setProperty("class", "Primary")
        self.btn_repair.clicked.connect(self.repair)
        self.btn_repair.setEnabled(False)
        self.btn_repair.setVisible(False)
        
        btn_close = QPushButton(tr_widget("repo_settings.btn_close", "Schließen"))
        btn_close.clicked.connect(self.accept)
        
        h_btn.addStretch()
        h_btn.addWidget(btn_close)
        h_btn.addWidget(self.btn_repair)
        layout.addLayout(h_btn)

    def run_diagnostic(self):
        self.issues = self.backend.run_diagnostic()
        msg = tr_ui("repo_settings.diag_result_title", "<h3 style='margin-bottom: 10px;'>Diagnose-Ergebnis:</h3>")
        has_issues = False
        
        if self.issues['schema']:
            msg += tr_ui("repo_settings.diag_schema_outdated", "<p style='color: #e74c3c;'><b>⚠️ Veraltetes Datenbankschema</b><br>Fehlende Spalten: {cols}</p>", cols=', '.join(self.issues['schema']))
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_schema_ok", "<p style='color: #27ae60;'><b>✅ Datenbankschema</b><br>Das Schema ist aktuell.</p>")
            
        if self.issues['gaps'] > 0:
            msg += tr_ui("repo_settings.diag_gaps_warn", "<p style='color: #e74c3c;'><b>⚠️ Zug-Lücken</b><br>{count} fehlende Repertoire-Links gefunden.</p>", count=self.issues['gaps'])
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_gaps_ok", "<p style='color: #27ae60;'><b>✅ Zug-Kette</b><br>Keine Lücken gefunden.</p>")
            
        if self.issues['duplicates'] > 0:
            msg += tr_ui("repo_settings.diag_dups_warn", "<p style='color: #e74c3c;'><b>⚠️ FEN-Duplikate</b><br>{count} doppelte Stellungen gefunden.</p>", count=self.issues['duplicates'])
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_dups_ok", "<p style='color: #27ae60;'><b>✅ Eindeutigkeit</b><br>Keine FEN-Duplikate gefunden.</p>")
            
        orphans = self.issues.get('orphans', 0)
        if orphans == 1:
            msg += tr_ui(
                "repo_settings.diag_orphans_info_single",
                "<p style='color: #f39c12;'><b>ℹ️ Isolierte Stellungen</b><br>1 Stellung ist nicht erreichbar.</p>"
            )
        elif orphans > 1:
            msg += tr_ui(
                "repo_settings.diag_orphans_info",
                "<p style='color: #f39c12;'><b>ℹ️ Isolierte Stellungen</b><br>{count} Stellungen sind nicht erreichbar.</p>",
                count=orphans
            )
        else:
            msg += tr_ui("repo_settings.diag_orphans_ok", "<p style='color: #27ae60;'><b>✅ Erreichbarkeit</b><br>Alle Stellungen sind verknüpft.</p>")

        if self.issues.get('orphaned_lichess', 0) > 0:
            msg += tr_ui("repo_settings.diag_orphaned_lichess_warn", "<p style='color: #e67e22;'><b>⚠️ Verwaiste Lichess-Daten</b><br>{count} Cache-Einträge ohne zugehörige Stellung gefunden.</p>", count=self.issues['orphaned_lichess'])
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_orphaned_lichess_ok", "<p style='color: #27ae60;'><b>✅ Lichess-Cache</b><br>Keine verwaisten Daten gefunden.</p>")

        lvl_issues = self.issues.get('level_inconsistencies', 0)
        if lvl_issues > 0:
            lvl_iso = self.issues.get('level_isolated', lvl_issues)
            lvl_gaps = self.issues.get('level_gaps', 0)
            iso_part = (
                tr_ui("repo_settings.diag_level_isolated_one", "1 isolierter Zug")
                if lvl_iso == 1
                else tr_ui("repo_settings.diag_level_isolated_many", "{count} isolierte Züge", count=lvl_iso)
            )
            gap_part = (
                tr_ui("repo_settings.diag_level_gap_one", "1 Level-Lücke")
                if lvl_gaps == 1
                else tr_ui("repo_settings.diag_level_gap_many", "{count} Level-Lücken", count=lvl_gaps)
            )
            msg += tr_ui(
                "repo_settings.diag_level_health_warn_parts",
                "<p style='color: #e74c3c;'><b>⚠️ Level-Gesundheit</b><br>{isolated_part} und {gaps_part} gefunden.</p>",
                isolated_part=iso_part,
                gaps_part=gap_part,
            )
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_level_health_ok", "<p style='color: #27ae60;'><b>✅ Level-Gesundheit</b><br>Alle Level-Übergänge sind konsistent.</p>")
            
        self.txt_results.setHtml(msg)
        if has_issues:
            self.lbl_info.setText(tr_ui("repo_settings.diag_issues_found", "Probleme identifiziert! 🛠️"))
            self.btn_repair.setEnabled(True)
            self.btn_repair.setVisible(True)
        else:
            self.lbl_info.setText(tr_ui("repo_settings.diag_all_healthy", "Alles gesund! ✨"))
            self.btn_repair.setVisible(False)

    def repair(self):
        self.btn_repair.setEnabled(False)
        self.lbl_info.setText(tr_ui("repo_settings.diag_repairing", "Repariere Datenbank... ⌛"))
        QApplication.processEvents()
        self.backend.repair_diagnostic_issues()
        self.txt_results.append(tr_ui("repo_settings.diag_repair_done_title", "<br><hr><br><p style='color: #27ae60; font-weight: bold;'>Reparatur erfolgreich abgeschlossen!</p>"))
        self.lbl_info.setText(tr_ui("repo_settings.diag_repair_finished", "Reparatur fertig! ✅"))
        if hasattr(self.parent(), 'refresh_creator_info'):
            self.parent().refresh_creator_info()


class AddLevelDialog(QDialog):
    def __init__(self, levels, default_order=None, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.setWindowTitle(tr_ui("repo_settings.add_level_dialog_title", "Level hinzufügen"))
        self.setMinimumWidth(scale(560))
        self.setStyleSheet(get_bw_glass_style())
        self.levels = sorted(levels, key=lambda x: x['order'])
        self.default_order = default_order
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(scale(14))
        layout.setContentsMargins(scale(22), scale(20), scale(22), scale(20))

        from opening_fenix.gui.dialogs.help_dialog import create_help_topic_button
        hdr_row = QHBoxLayout()
        hdr_row.addStretch()
        self.btn_help = create_help_topic_button("levels", parent=self, size=26)
        hdr_row.addWidget(self.btn_help)
        layout.addLayout(hdr_row)

        form = QFormLayout()
        form.setSpacing(scale(10))

        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText(tr_ui("repo_settings.add_level_name_placeholder", "z. B. Hauptvarianten"))
        self.txt_name.textChanged.connect(self._on_input_changed)
        form.addRow(tr_ui("repo_settings.add_level_name_label", "Name des Levels:"), self.txt_name)

        self.spin_elo = NoWheelSpinBox()
        self.spin_elo.setRange(500, 3000)
        self.spin_elo.setSingleStep(25)
        self.spin_elo.setValue(1500)
        self.spin_elo.setSuffix(" Elo")
        self.spin_elo.valueChanged.connect(self._on_input_changed)
        form.addRow(tr_ui("repo_settings.add_level_elo_label", "Ziel-Elo (Trainer):"), self.spin_elo)

        self.combo_pos = NoWheelComboBox()
        n = len(self.levels)
        if n > 0:
            first_name = self.levels[0]['name']
            self.combo_pos.addItem(tr_ui("repo_settings.pos_item_start", "Position 1 (Ganz am Anfang, vor '{name}')", name=first_name), 1)
            for i in range(1, n):
                lvl_name = self.levels[i]['name']
                pos = i + 1
                self.combo_pos.addItem(tr_ui("repo_settings.pos_item_before", "Position {pos} (Vor '{name}')", pos=pos, name=lvl_name), pos)
            end_pos = n + 1
            self.combo_pos.addItem(tr_ui("repo_settings.pos_item_end", "Position {pos} (Am Ende – Höchstes Level)", pos=end_pos), end_pos)
        else:
            self.combo_pos.addItem(tr_ui("repo_settings.pos_item_default", "Position 1 (Erstes Level)"), 1)

        if self.default_order is not None:
            idx = self.combo_pos.findData(self.default_order)
            if idx >= 0:
                self.combo_pos.setCurrentIndex(idx)
            else:
                self.combo_pos.setCurrentIndex(self.combo_pos.count() - 1)
        else:
            self.combo_pos.setCurrentIndex(self.combo_pos.count() - 1)

        self.combo_pos.currentIndexChanged.connect(self._on_position_changed)
        form.addRow(tr_ui("repo_settings.add_level_pos_label", "Position / Platzierung:"), self.combo_pos)
        layout.addLayout(form)

        # Move Handling Group
        self.g_moves = QGroupBox(tr_widget("repo_settings.add_level_move_group", "Zuweisung bestehender Züge:"))
        v_moves = QVBoxLayout(self.g_moves)
        v_moves.setSpacing(scale(6))

        self.radio_take_moves = QRadioButton()
        self.radio_take_moves.setChecked(True)
        self.radio_take_moves.toggled.connect(self._on_input_changed)
        v_moves.addWidget(self.radio_take_moves)

        self.lbl_take_moves_desc = QLabel()
        self.lbl_take_moves_desc.setWordWrap(True)
        self.lbl_take_moves_desc.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: {scale(12)}px; margin-left: {scale(22)}px;")
        v_moves.addWidget(self.lbl_take_moves_desc)

        self.radio_keep_moves = QRadioButton()
        self.radio_keep_moves.toggled.connect(self._on_input_changed)
        v_moves.addWidget(self.radio_keep_moves)

        self.lbl_keep_moves_desc = QLabel()
        self.lbl_keep_moves_desc.setWordWrap(True)
        self.lbl_keep_moves_desc.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: {scale(12)}px; margin-left: {scale(22)}px;")
        v_moves.addWidget(self.lbl_keep_moves_desc)

        self.lbl_end_note = QLabel(tr_ui("repo_settings.add_level_at_end_note", "Neues Level wird am Ende angelegt und startet leer."))
        self.lbl_end_note.setStyleSheet(f"color: {COLORS['text_muted']}; font-style: italic;")
        v_moves.addWidget(self.lbl_end_note)

        layout.addWidget(self.g_moves)

        # Live Preview
        lbl_preview = QLabel(tr_ui("repo_settings.add_level_preview_title", "📋 Live-Vorschau der Level-Struktur:"))
        lbl_preview.setStyleSheet("font-weight: 600;")
        layout.addWidget(lbl_preview)

        self.tbl_preview = QTableWidget()
        self.tbl_preview.setColumnCount(4)
        self.tbl_preview.setHorizontalHeaderLabels([
            tr_ui("repo_settings.col_level", "Level"),
            tr_ui("repo_settings.col_name", "Name"),
            tr_ui("repo_settings.col_elo", "Ziel-Elo"),
            tr_ui("repo_settings.col_status", "Status / Züge")
        ])
        header = self.tbl_preview.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_preview.verticalHeader().setVisible(False)
        self.tbl_preview.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tbl_preview.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tbl_preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_preview.setShowGrid(True)
        self.tbl_preview.setMinimumHeight(scale(130))
        self.tbl_preview.setMaximumHeight(scale(240))
        layout.addWidget(self.tbl_preview)

        # Buttons
        h_btn = QHBoxLayout()
        h_btn.addStretch()
        btn_cancel = QPushButton(tr_widget("login.cancel", "Abbrechen"))
        btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton(tr_widget("repo_settings.btn_create_level", "➕ Level erstellen"))
        self.btn_ok.setProperty("class", "Primary")
        self.btn_ok.clicked.connect(self.accept)
        self.btn_ok.setEnabled(False)
        h_btn.addWidget(btn_cancel)
        h_btn.addWidget(self.btn_ok)
        layout.addLayout(h_btn)

        self._on_position_changed()

    def _on_position_changed(self):
        pos = self.combo_pos.currentData()
        n = len(self.levels)
        is_insert = (pos is not None and pos <= n)

        self.radio_take_moves.setVisible(is_insert)
        self.lbl_take_moves_desc.setVisible(is_insert)
        self.radio_keep_moves.setVisible(is_insert)
        self.lbl_keep_moves_desc.setVisible(is_insert)
        self.lbl_end_note.setVisible(not is_insert)

        if is_insert:
            target_lvl = next((lvl for lvl in self.levels if lvl['order'] == pos), None)
            target_name = target_lvl['name'] if target_lvl else f"Level {pos}"

            take_text = tr_ui(
                "repo_settings.add_level_take_moves",
                "Züge von bisherigem Level {order} ('{name}') übernehmen",
                order=pos,
                name=target_name
            )
            self.radio_take_moves.setText(take_text)

            take_desc = tr_ui(
                "repo_settings.add_level_take_moves_desc",
                "Das neue Level übernimmt alle Züge. Das bisherige Level rückt nach Level {next_order} und startet leer.",
                next_order=pos + 1
            )
            self.lbl_take_moves_desc.setText(take_desc)

            keep_text = tr_ui(
                "repo_settings.add_level_keep_moves",
                "Neues Level leer anlegen"
            )
            self.radio_keep_moves.setText(keep_text)

            keep_desc = tr_ui(
                "repo_settings.add_level_keep_moves_desc",
                "Bisheriges Level rückt nach Level {next_order} und behält seine Züge. Das neue Level startet mit 0 Zügen.",
                next_order=pos + 1
            )
            self.lbl_keep_moves_desc.setText(keep_desc)

        self._on_input_changed()

    def _on_input_changed(self):
        name = self.txt_name.text().strip()
        self.btn_ok.setEnabled(bool(name))
        self._update_preview()

    def _update_preview(self):
        pos = self.combo_pos.currentData()
        if pos is None: pos = len(self.levels) + 1
        name = self.txt_name.text().strip() or tr_ui("repo_settings.preview_new_level_placeholder", "(Neues Level)")
        elo = self.spin_elo.value()
        take_moves = self.radio_take_moves.isChecked() and (pos <= len(self.levels))

        projected = []
        new_entry = {
            "order": pos,
            "name": name,
            "target_elo": elo,
            "is_new": True,
            "status": tr_ui("repo_settings.status_new_takes_moves", "⭐ Neu (übernimmt Züge)") if take_moves
                      else tr_ui("repo_settings.status_new_empty", "⭐ Neu (leer)")
        }

        for lvl in self.levels:
            lvl_ord = lvl['order']
            lvl_name = lvl['name']
            lvl_elo = lvl.get('target_elo', 1500)
            if lvl_ord < pos:
                projected.append({
                    "order": lvl_ord,
                    "name": lvl_name,
                    "target_elo": lvl_elo,
                    "is_new": False,
                    "status": tr_ui("repo_settings.status_unchanged", "Unverändert")
                })
            else:
                new_ord = lvl_ord + 1
                if lvl_ord == pos and take_moves:
                    status = tr_ui("repo_settings.status_shifted_empty", "Verschoben (leer)")
                else:
                    status = tr_ui("repo_settings.status_shifted_keep", "Verschoben (Züge behalten)")
                projected.append({
                    "order": new_ord,
                    "name": lvl_name,
                    "target_elo": lvl_elo,
                    "is_new": False,
                    "status": status
                })

        projected.append(new_entry)
        projected.sort(key=lambda x: x['order'])

        self.tbl_preview.setRowCount(len(projected))
        for row, item in enumerate(projected):
            it_ord = QTableWidgetItem(str(item['order']))
            it_ord.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_nm = QTableWidgetItem(item['name'])
            it_nm.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            it_elo = QTableWidgetItem(f"{item['target_elo']} Elo")
            it_elo.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_status = QTableWidgetItem(item['status'])
            it_status.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            if item['is_new']:
                highlight_bg = QColor(48, 140, 198, 35)
                bold_font = it_nm.font()
                bold_font.setBold(True)
                for cell in (it_ord, it_nm, it_elo, it_status):
                    cell.setBackground(highlight_bg)
                    cell.setFont(bold_font)
            elif "leer" in item['status'] or "empty" in item['status'].lower():
                dim_font = it_status.font()
                dim_font.setItalic(True)
                it_status.setFont(dim_font)
                it_status.setForeground(QColor(COLORS['text_muted']))

            self.tbl_preview.setItem(row, 0, it_ord)
            self.tbl_preview.setItem(row, 1, it_nm)
            self.tbl_preview.setItem(row, 2, it_elo)
            self.tbl_preview.setItem(row, 3, it_status)
            self.tbl_preview.setRowHeight(row, scale(34))

    def get_data(self):
        name = self.txt_name.text().strip() or "Test Level"
        pos = self.combo_pos.currentData()
        elo = self.spin_elo.value()
        take_moves = self.radio_take_moves.isChecked() and (pos <= len(self.levels))
        return name, pos, elo, take_moves


class DeleteLevelDialog(QDialog):
    def __init__(self, levels, default_del_order=None, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.setWindowTitle(tr_ui("repo_settings.delete_level_dialog_title", "Level löschen"))
        self.setMinimumWidth(scale(460))
        self.setStyleSheet(get_bw_glass_style())
        self.levels = sorted(levels, key=lambda x: x['order'])
        self.default_del_order = default_del_order
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(scale(15))
        layout.setContentsMargins(scale(20), scale(20), scale(20), scale(20))

        lbl_prompt = QLabel(tr_ui("repo_settings.delete_level_prompt", "Wähle das zu löschende Level und die gewünschte Aktion für die enthaltenen Züge:"))
        lbl_prompt.setWordWrap(True)
        layout.addWidget(lbl_prompt)

        form = QFormLayout()
        form.setSpacing(scale(10))
        self.combo_del = NoWheelComboBox()
        for lvl in self.levels:
            self.combo_del.addItem(f"Lvl {lvl['order']}: {lvl['name']}", lvl['order'])

        if self.default_del_order is not None:
            idx = self.combo_del.findData(self.default_del_order)
            if idx >= 0: self.combo_del.setCurrentIndex(idx)

        form.addRow(tr_ui("repo_settings.delete_level_select_del", "Zu löschendes Level:"), self.combo_del)

        self.g_mode = QGroupBox(tr_widget("repo_settings.delete_level_mode_group", "Aktion für enthaltene Züge:"))
        v_mode = QVBoxLayout(self.g_mode)
        self.radio_reassign = QRadioButton(tr_widget("repo_settings.delete_level_mode_reassign", "Züge in ein anderes Level verschieben"))
        self.radio_delete_moves = QRadioButton(tr_widget("repo_settings.delete_level_mode_delete_moves", "Alle Züge in diesem Level unwiderruflich löschen"))
        self.radio_reassign.setChecked(True)
        v_mode.addWidget(self.radio_reassign)
        v_mode.addWidget(self.radio_delete_moves)

        self.combo_target = NoWheelComboBox()
        form.addRow(tr_ui("repo_settings.delete_level_select_target", "Züge neu zuweisen nach:"), self.combo_target)

        layout.addLayout(form)
        layout.addWidget(self.g_mode)

        self.radio_reassign.toggled.connect(self._on_mode_toggled)
        self.radio_delete_moves.toggled.connect(self._on_mode_toggled)
        self.combo_del.currentIndexChanged.connect(self._update_target_combo)
        self._update_target_combo()

        layout.addStretch()

        h_btn = QHBoxLayout()
        h_btn.addStretch()
        btn_cancel = QPushButton(tr_widget("login.cancel", "Abbrechen"))
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton(tr_widget("repo_settings.btn_delete_level", "🗑️ Level löschen"))
        btn_ok.setProperty("class", "Danger")
        btn_ok.clicked.connect(self.accept)
        h_btn.addWidget(btn_cancel)
        h_btn.addWidget(btn_ok)
        layout.addLayout(h_btn)
        self.adjustSize()

    def _on_mode_toggled(self):
        self.combo_target.setEnabled(not self.radio_delete_moves.isChecked())

    def _update_target_combo(self):
        self.combo_target.clear()
        del_order = self.combo_del.currentData()
        max_order = max((lvl['order'] for lvl in self.levels), default=0)
        is_highest = (del_order == max_order)
        if is_highest:
            self.g_mode.setVisible(True)
        else:
            self.radio_reassign.setChecked(True)
            self.g_mode.setVisible(False)

        for lvl in self.levels:
            if lvl['order'] != del_order:
                self.combo_target.addItem(f"Lvl {lvl['order']}: {lvl['name']}", lvl['order'])
        self._on_mode_toggled()
        self.adjustSize()

    def get_selection(self):
        del_order = self.combo_del.currentData()
        target_order = self.combo_target.currentData()
        max_order = max((lvl['order'] for lvl in self.levels), default=0)
        is_highest = (del_order == max_order)
        delete_moves = is_highest and self.radio_delete_moves.isChecked()
        return del_order, target_order, delete_moves


class _SidebarItemCompat:
    def __init__(self, text):
        self._text = text
    def text(self):
        return self._text

class _SidebarCompat(QWidget):
    def __init__(self, dialog, is_creator=False):
        super().__init__(dialog)
        self.setObjectName("Sidebar")
        self.dialog = dialog
        self.is_creator = is_creator
        if is_creator:
            self._items = [
                _SidebarItemCompat("📋 Repertoire Identität"),
                _SidebarItemCompat("🎨 Design & Tabs"),
                _SidebarItemCompat("📥 Import & Export"),
                _SidebarItemCompat("🧠 Analyse & Engine"),
                _SidebarItemCompat("🔧 Tools & Filter"),
                _SidebarItemCompat("🚜 Batch Wartungs-Center"),
                _SidebarItemCompat("🔄 Software-Updates")
            ]
        else:
            self._items = [
                _SidebarItemCompat("🎨 Darstellung & Audio"),
                _SidebarItemCompat("🎯 Trainings-Verhalten"),
                _SidebarItemCompat("📂 Repertoire-Konfiguration"),
                _SidebarItemCompat("🔄 Software-Updates"),
                _SidebarItemCompat("❓ FAQ")
            ]
        self.hide()

    def count(self):
        return len(self._items)

    def item(self, idx):
        if 0 <= idx < len(self._items):
            return self._items[idx]
        return _SidebarItemCompat("")

    def currentRow(self):
        return self.dialog.pages.currentIndex() if hasattr(self.dialog, 'pages') else 0

    def setCurrentRow(self, row):
        if getattr(self.dialog, 'main_scroll', None):
            self.dialog.main_scroll.verticalScrollBar().setValue(0)
        if hasattr(self.dialog, 'pages') and 0 <= row < self.dialog.pages.count():
            self.dialog.pages.setCurrentIndex(row)
        if getattr(self.dialog, 'main_scroll', None):
            self.dialog.main_scroll.verticalScrollBar().setValue(0)


# ─── Unified Settings Dialog ────────────────────────────────────────────────

TRAINER_SETTINGS_KEYS = {
    "interval_preset",
    "custom_intervals",
    "alternate_move_policy",
    "queue_priority_order",
    "max_new_cards_per_day",
    "max_reviews_per_session",
    "enforce_limit_after_variation",
    "auto_delay",
    "theme",
    "custom_board_light",
    "custom_board_dark",
    "custom_board_themes",
    "highlight_color",
    "custom_highlight_color",
    "custom_highlight_opacity",
    "piece_set",
    "piece_scale",
    "show_legal_moves",
    "solution_arrow_color",
    "solution_arrow_opacity",
    "solution_arrow_outline",
    "solution_arrow_outline_width",
    "solution_arrow_thickness",
    "solution_arrow_style",
    "creator_move_arrow_color",
    "creator_move_arrow_opacity",
    "creator_move_arrow_thickness",
    "creator_move_arrow_style",
    "creator_move_arrow_outline",
    "creator_move_arrow_outline_width",
    "creator_move_arrow_prio_mode",
    "creator_move_arrow_prio_opacity_strength",
    "creator_move_arrow_prio_thickness_strength",
    "drawing_palette",
    "drawing_custom_colors",
    "drawing_highlight_style",
    "drawing_frame_fill_enabled",
    "drawing_frame_fill_opacity",
    "drawing_arrow_opacity",
    "drawing_highlight_opacity",
    "drawing_arrow_thickness",
    "drawing_arrow_style",
    "show_drawings_learn_new",
    "show_drawings_review_end",
    "anim_speed",
    "master_volume",
    "stop_at_variation_end",
    "leadup_skip_mode",
    "leadup_target_box",
    "leadup_session_limit",
    "leadup_show_once_per_session",
    "leadup_new_moves_mode",
    "leadup_skip_style",
    "profile_session_count",
    "game_sync_enabled",
    "game_sync_prompt_state",
    "game_sync_prompt_after_session",
    "game_sync_lichess_usernames",
    "game_sync_lichess_use_token",
    "game_sync_chesscom_usernames",
    "game_sync_time_controls",
    "game_sync_since_date",
    "game_sync_repo_since_dates",
    "game_sync_min_book_plies",
    "game_sync_srs_enabled",
    "game_sync_srs_mode",
    "game_sync_srs_step_down",
    "game_sync_srs_target_box",
}


class SettingsStackedWidget(QStackedWidget):
    """
    Enhanced QStackedWidget that supports transparently wrapping long pages
    inside QScrollArea while preserving exact indexOf() lookups for unwrapped
    widgets, and triggering on-demand lazy page construction when a page is shown.
    """
    def __init__(self, dialog=None):
        super().__init__(dialog)
        self._dialog = dialog

    def setCurrentIndex(self, index: int) -> None:
        if self._dialog is not None:
            self._dialog._ensure_page_built_by_index(index)
        super().setCurrentIndex(index)

    def setCurrentWidget(self, widget: QWidget) -> None:
        idx = self.indexOf(widget)
        if idx != -1:
            self.setCurrentIndex(idx)
        else:
            if self._dialog is not None:
                self._dialog._ensure_page_built(widget)
            super().setCurrentWidget(widget)

    def currentWidget(self) -> QWidget:
        w = super().currentWidget()
        if w is not None:
            wrapped = getattr(w, '_wrapped_page', None)
            if wrapped is not None:
                return wrapped
            if isinstance(w, QScrollArea) and w.widget() is not None:
                return w.widget()
        return w

    def indexOf(self, widget: QWidget) -> int:
        idx = super().indexOf(widget)
        if idx != -1:
            return idx
        for i in range(self.count()):
            w = self.widget(i)
            if getattr(w, '_wrapped_page', None) == widget:
                return i
            if isinstance(w, QScrollArea) and w.widget() == widget:
                return i
        return -1


_PAGE_ATTR_MAP = {
    # page_general
    "combo_notation": "page_general",
    "combo_not": "page_general",
    "combo_ui_lang": "page_general",
    "lbl_lang_hint": "page_general",
    "lbl_volume": "page_general",
    "spin_anim": "page_general",
    "volume_slider": "page_general",
    "slider_vol": "page_general",
    # page_appearance
    "board_preview_widget": "page_appearance",
    "chk_legal_moves": "page_appearance",
    "combo_highlight": "page_appearance",
    "combo_theme": "page_appearance",
    # page_keybindings
    "combo_drawing_kb_preset": "page_keybindings",
    "btn_kb_reset_all": "page_keybindings",
    "lbl_drawing_kb_conflict": "page_keybindings",
    "lbl_action_kb_conflict": "page_keybindings",
    # page_cr_workspace
    "chk_analysis": "page_cr_workspace",
    "chk_details": "page_cr_workspace",
    "chk_holes": "page_cr_workspace",
    "chk_kontrolle": "page_cr_workspace",
    "chk_spellcheck": "page_cr_workspace",
    "chk_transpositions": "page_cr_workspace",
    # page_engine
    "btn_check_stockfish_update": "page_engine",
    "chk_lockout_enabled": "page_engine",
    "chk_lockout_use_token": "page_engine",
    "chk_stockfish_auto_update": "page_engine",
    "combo_engine_hash": "page_engine",
    "combo_engine_threads": "page_engine",
    "lbl_global_token_status": "page_engine",
    "txt_engine_path": "page_engine",
    "txt_lichess_token": "page_engine",
    "txt_lockout_users": "page_engine",
    # page_storage
    "btn_change_storage": "page_storage",
    "btn_open_cloud_folder": "page_storage",
    "btn_refresh_inspector": "page_storage",
    "btn_reset_storage": "page_storage",
    "btn_restart_storage": "page_storage",
    "btn_sync_now": "page_storage",
    "chk_sync_engine_cache": "page_storage",
    "chk_sync_portable_settings": "page_storage",
    "chk_sync_user_dict": "page_storage",
    "lbl_cloud_sync_status": "page_storage",
    "tbl_cloud_inspector": "page_storage",
    "txt_local_workspace_path": "page_storage",
    "txt_storage_path": "page_storage",
    # page_updates
    "btn_manual_update": "page_updates",
    "lbl_current_version": "page_updates",
    "lbl_last_check": "page_updates",
    # page_trainer_repos
    "btn_reset": "page_trainer_repos",
    "btn_reset_trainer_progress": "page_trainer_repos",
    "card_container": "page_trainer_repos",
    "card_layout": "page_trainer_repos",
    "grp_info": "page_trainer_repos",
    "grp_trainer_details": "page_trainer_repos",
    "info_content_widget": "page_trainer_repos",
    "info_empty_widget": "page_trainer_repos",
    "lbl_color": "page_trainer_repos",
    "lbl_comment_stats": "page_trainer_repos",
    "lbl_db_info": "page_trainer_repos",
    "lbl_depth": "page_trainer_repos",
    "lbl_info_cover": "page_trainer_repos",
    "lbl_info_empty": "page_trainer_repos",
    "lbl_levels": "page_trainer_repos",
    "lbl_moves": "page_trainer_repos",
    "lbl_name": "page_trainer_repos",
    "lbl_trainer_repo_name": "page_trainer_repos",
    "levels_container": "page_trainer_repos",
    "levels_layout": "page_trainer_repos",
    "meta_pill": "page_trainer_repos",
    "scroll_cards": "page_trainer_repos",
    "scroll_trainer_cards": "page_trainer_repos",
    "trainer_cards_container": "page_trainer_repos",
    "trainer_cards_layout": "page_trainer_repos",
    "txt_trainer_description": "page_trainer_repos",
    # page_trainer_behavior
    "box_spinboxes": "page_trainer_behavior",
    "box_unit_combos": "page_trainer_behavior",
    "chk_collapse_ancestors": "page_trainer_behavior",
    "chk_collapse_before_var": "page_trainer_behavior",
    "chk_collapse_session_dup": "page_trainer_behavior",
    "chk_leadup_once_per_session": "page_trainer_behavior",
    "chk_limit_after_var": "page_trainer_behavior",
    "combo_alt_policy": "page_trainer_behavior",
    "combo_interval_preset": "page_trainer_behavior",
    "combo_leadup_mode": "page_trainer_behavior",
    "combo_leadup_new_moves": "page_trainer_behavior",
    "combo_leadup_style": "page_trainer_behavior",
    "combo_prio_order": "page_trainer_behavior",
    "spin_collapse_min_len": "page_trainer_behavior",
    "spin_delay": "page_trainer_behavior",
    "spin_leadup_box": "page_trainer_behavior",
    "spin_leadup_session_limit": "page_trainer_behavior",
    "spin_max_new": "page_trainer_behavior",
    "spin_max_reviews": "page_trainer_behavior",
    # page_trainer_online_games
    "btn_og_clear_history": "page_trainer_online_games",
    "btn_og_sync_now": "page_trainer_online_games",
    "btn_og_verify": "page_trainer_online_games",
    "chk_og_enabled": "page_trainer_online_games",
    "chk_og_srs_enabled": "page_trainer_online_games",
    "chk_og_use_token": "page_trainer_online_games",
    "combo_og_srs_mode": "page_trainer_online_games",
    "date_og_since": "page_trainer_online_games",
    "spin_og_step_down": "page_trainer_online_games",
    "spin_og_target_box": "page_trainer_online_games",
    "tbl_og_repo_dates": "page_trainer_online_games",
    "txt_og_chesscom_add": "page_trainer_online_games",
    "txt_og_lichess_add": "page_trainer_online_games",
    # page_cr_identity
    "btn_rem_cov": "page_cr_identity",
    "btn_remove_cover": "page_cr_identity",
    "combo_cr_color": "page_cr_identity",
    "combo_repertoire_color": "page_cr_identity",
    "combo_cr_comment_lang": "page_cr_identity",
    "combo_cr_elo": "page_cr_identity",
    "combo_repertoire_elo": "page_cr_identity",
    "g_cr_levels": "page_cr_identity",
    "g_levels": "page_cr_identity",
    "lbl_cr_ana_status": "page_cr_identity",
    "lbl_cr_comment_stats": "page_cr_identity",
    "lbl_cr_cover_preview": "page_cr_identity",
    "lbl_cover_preview": "page_cr_identity",
    "lbl_cr_db_cov": "page_cr_identity",
    "lbl_cr_header_icon": "page_cr_identity",
    "lbl_cr_name": "page_cr_identity",
    "l_n": "page_cr_identity",
    "tbl_cr_levels": "page_cr_identity",
    "tbl_levels": "page_cr_identity",
    "txt_cr_desc": "page_cr_identity",
    "txt_description": "page_cr_identity",
    "txt_cr_desc_highlighter": "page_cr_identity",
    # page_cr_alt_moves
    "btn_del_all_lich": "page_cr_alt_moves",
    "btn_delete_all_lichess": "page_cr_alt_moves",
    "btn_del_lich": "page_cr_alt_moves",
    "btn_delete_lichess": "page_cr_alt_moves",
    "btn_lich_fix_token": "page_cr_alt_moves",
    "btn_open_task_batch": "page_cr_alt_moves",
    "btn_open_task_queue": "page_cr_alt_moves",
    "btn_open_task_single": "page_cr_alt_moves",
    "btn_reset_eng": "page_cr_alt_moves",
    "btn_start_eng_scan": "page_cr_alt_moves",
    "btn_start_eng": "page_cr_alt_moves",
    "btn_start_lich_fetch": "page_cr_alt_moves",
    "btn_fetch": "page_cr_alt_moves",
    "btn_token_edit": "page_cr_alt_moves",
    "btn_token_setup": "page_cr_alt_moves",
    "btn_token_test": "page_cr_alt_moves",
    "chk_eng_reuse_courses": "page_cr_alt_moves",
    "chk_lich_reuse_courses": "page_cr_alt_moves",
    "combo_lich_max_age": "page_cr_alt_moves",
    "combo_scan_threads": "page_cr_alt_moves",
    "c_threads": "page_cr_alt_moves",
    "lbl_hub_live_status": "page_cr_alt_moves",
    "lbl_lich_status": "page_cr_alt_moves",
    "lbl_lich_token_status": "page_cr_alt_moves",
    "lbl_scan_status": "page_cr_alt_moves",
    "l_eng_status": "page_cr_alt_moves",
    "pb_lich": "page_cr_alt_moves",
    "pb_scan": "page_cr_alt_moves",
    "pb_eng": "page_cr_alt_moves",
    "spin_scan_depth": "page_cr_alt_moves",
    "s_d": "page_cr_alt_moves",
    # page_cr_backups
    "tbl_backups": "page_cr_backups",
    # page_cr_tools
    "combo_global_level": "page_cr_tools",
    "combo_prio_target": "page_cr_tools",
    "combo_prune_target_level": "page_cr_tools",
    "spin_prio_threshold": "page_cr_tools",
    "spin_prune_threshold": "page_cr_tools",
    # page_cr_maintenance
    "btn_start_batch": "page_cr_maintenance",
    "chk_batch_reuse_courses": "page_cr_maintenance",
    "chk_m_cleanup": "page_cr_maintenance",
    "chk_m_engine": "page_cr_maintenance",
    "chk_m_lichess": "page_cr_maintenance",
    "chk_m_stats": "page_cr_maintenance",
    "chk_m_transpos": "page_cr_maintenance",
    "combo_batch_max_age": "page_cr_maintenance",
    "combo_m_engine_threads": "page_cr_maintenance",
    "grp_m_engine": "page_cr_maintenance",
    "lbl_m_overall": "page_cr_maintenance",
    "lbl_m_repo_count": "page_cr_maintenance",
    "main_table": "page_cr_maintenance",
    "pb_m_overall": "page_cr_maintenance",
    "spin_m_engine_depth": "page_cr_maintenance",
    "spin_m_transpos_depth": "page_cr_maintenance",
}


def run_external_backup_import_flow(
    parent,
    zip_path: str | None = None,
    active_repo: str | None = None,
    close_sessions_fn=None,
) -> str | None:
    """
    Interactive helper to validate and import/restore an external repertoire `.zip` backup.
    Returns the target repertoire name on success, or None if cancelled/failed.
    """
    if not zip_path:
        zip_path, _ = QFileDialog.getOpenFileName(
            parent,
            tr_ui("repo_settings.dlg_import_backup_title", "Externes Backup importieren (.zip)"),
            "",
            "ZIP Archive (*.zip)",
        )
    if not zip_path:
        return None

    ok_val, err_val, info = validate_backup_zip(zip_path)
    if not ok_val:
        QMessageBox.warning(
            parent,
            tr_ui("repo_settings.dlg_import_backup_invalid_title", "Ungültiges Backup"),
            tr_ui(
                "repo_settings.dlg_import_backup_invalid_msg",
                "Die ausgewählte Datei ist kein gültiges Opening-Fenix-Backup:\n{err}",
                err=err_val,
            ),
        )
        return None

    suggested_name = info.get("repertoire_name") or "ImportedRepertoire"
    summary = tr_ui(
        "repo_settings.dlg_import_backup_summary",
        "Backup-Inhalt: '{name}' ({moves} Züge, {en} EN / {de} DE Kommentare)",
        name=suggested_name,
        moves=info.get("total_moves", 0),
        en=info.get("en_comments", 0),
        de=info.get("de_comments", 0),
    )

    target_repo = None
    overwrite = False
    if active_repo:
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr_ui("repo_settings.dlg_import_backup_mode_title", "Backup importieren"))
        box.setText(
            summary
            + "\n\n"
            + tr_ui(
                "repo_settings.dlg_import_backup_mode_msg",
                "Möchtest du das Backup als neues Repertoire importieren oder das aktive Repertoire '{active}' überschreiben?",
                active=active_repo,
            )
        )
        btn_new = box.addButton(
            tr_ui("repo_settings.btn_import_as_new", "Als neues Repertoire"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        btn_overwrite = box.addButton(
            tr_ui("repo_settings.btn_overwrite_active", "Aktives überschreiben"),
            QMessageBox.ButtonRole.DestructiveRole,
        )
        btn_cancel = box.addButton(tr_ui("login.cancel", "Abbrechen"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_cancel or clicked is None:
            return None
        if clicked == btn_overwrite:
            target_repo = active_repo
            overwrite = True

    if target_repo is None:
        candidate = suggested_name
        suffix_idx = 2
        while os.path.exists(get_repertoire_db_path(candidate)):
            candidate = f"{suggested_name} ({suffix_idx})"
            suffix_idx += 1

        new_name, accepted = QInputDialog.getText(
            parent,
            tr_ui("repo_settings.dlg_import_backup_name_title", "Name für importiertes Repertoire"),
            summary + "\n\n" + tr_ui("repo_settings.dlg_import_backup_name_prompt", "Repertoire-Name:"),
            text=candidate,
        )
        if not accepted or not new_name.strip():
            return None
        target_repo = new_name.strip()
        if os.path.exists(get_repertoire_db_path(target_repo)):
            confirm = QMessageBox.question(
                parent,
                tr_ui("repo_settings.dlg_restore_confirm_title", "Wiederherstellen bestätigen"),
                tr_ui(
                    "repo_settings.dlg_import_backup_overwrite_existing",
                    "Das Repertoire '{repo}' existiert bereits. Möchtest du es mit diesem Backup überschreiben?",
                    repo=target_repo,
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return None
            overwrite = True

    if callable(close_sessions_fn):
        close_sessions_fn(target_repo)

    ok_imp, err_imp = import_repertoire_from_external_zip(zip_path, target_repo, overwrite=overwrite)
    if ok_imp:
        QMessageBox.information(
            parent,
            tr_ui("repo_settings.dlg_import_backup_success_title", "Backup importiert"),
            tr_ui(
                "repo_settings.dlg_import_backup_success_msg",
                "Das Repertoire '{repo}' wurde erfolgreich aus dem Backup importiert.",
                repo=target_repo,
            ),
        )
        return target_repo

    QMessageBox.warning(
        parent,
        tr_ui("repo_settings.dlg_error", "Fehler"),
        tr_ui(
            "repo_settings.dlg_import_backup_error_msg",
            "Import fehlgeschlagen: {err}",
            err=err_imp,
        ),
    )
    return None
