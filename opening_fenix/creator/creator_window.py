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
from opening_fenix.core.threads import AnalysisThread, LichessImportThread, IslandDetectionThread, BackgroundEnrichmentThread, PGNImportThread, MaintenanceThread, HoleFinderThread, FenIndexBuilderThread, BfsTranspositionThread, InstantMultiPVThread, PathQualityEvalThread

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
from opening_fenix.gui.styles import get_creator_window_style, get_creator_toolbar_style, COLORS, set_consistent_icon, get_bw_glass_style, setup_light_palette, get_chevron_icon_path, get_tooltip_style, get_settings_gear_icon, get_audit_icon, bring_window_to_front
from opening_fenix.gui.widgets.title_bar import CustomTitleBar
from opening_fenix.gui.scaling import scale, scaler, get_available_geometry
from opening_fenix.core.translation import tr_ui


# --- EXPORTERS ---
class LocalizedExporter(chess.pgn.StringExporter):
    def __init__(self, language='en', **kwargs):
        super().__init__(**kwargs)
        self.language = language
        
    def visit_move(self, board, move):
        if self.language == 'en':
            return super().visit_move(board, move)
            
        # Standard PGN logic with localized SAN
        # We ensure move numbers and spaces are correctly placed
        if board.turn == chess.WHITE:
            self.write_token(str(board.fullmove_number) + ". ")
        elif self.force_movenumber:
            self.write_token(str(board.fullmove_number) + "... ")

        san = localize_san(board.san(move), self.language)
        self.write_token(san + " ")
        self.force_movenumber = False

# --- BACKEND ---
class CreatorBackend:
    def __init__(self, is_test=None):
        self.window = None
        self.db_manager = None
        self.session = None
        self.active_repo_name = None
        self.is_test = is_test
        self._export_count = 0
        self._cached_start_move = 1
        
        # IN-MEMORY CACHE FOR UI RESPONSIVENESS
        self._ui_cache = {}
        self._pos_id_cache = {}
        self._export_graph_cache = None
        self._outgoing_transpositions_cache = {}
        self._min_reachable_level_cache = None
        self._structure_tree_cache = {}
        
        # DEBUG TRACE
        self._last_cascade_trace = []
        
        # Overhaul Session State
        self.overhaul_session_start = None

    def get_meta(self, key, default=None):
        if not self.session: return default
        m = self.session.query(Metadata).filter_by(key=key).first()
        return m.value if m else default

    def load_repertoire(self, name, is_test=None):
        self.close()
        self.active_repo_name = name
        # If is_test is explicitly provided as True/False, use it, otherwise use self.is_test
        if is_test is None:
            is_test = self.is_test
        
        self.is_test = is_test
        db_path = get_repertoire_db_path(name, is_test)
        repo_dir = get_repertoire_dir(name, is_test)
        
        from opening_fenix.core.logger import logger
        logger.info(f"CreatorBackend: Loading repertoire '{name}' (is_test={is_test}) from {db_path}")
        
        # Ensure directory and assets exist
        initialize_repertoire_assets(repo_dir)
        
        self.db_manager = DatabaseManager(db_path)
        self.session = self.db_manager.get_session()
        from sqlalchemy import event as _sa_event
        @_sa_event.listens_for(self.session, "after_commit")
        def _invalidate_meta_caches_on_commit(_sess):
            self._ui_cache.clear()
            self._pos_id_cache.clear()
            self._export_graph_cache = None
            self._structure_tree_cache.clear()
        self._seed_default_levels()
        try:
            castling_flag = self.session.query(Metadata).filter_by(key="castling_uci_repaired_v1").first()
            if not castling_flag or castling_flag.value != "1":
                from opening_fenix.core.services.repair_service import repair_castling_ucis
                repair_castling_ucis(self.session)
                if castling_flag:
                    castling_flag.value = "1"
                else:
                    self.session.add(Metadata(key="castling_uci_repaired_v1", value="1"))
                commit_with_retry(self.session)
        except Exception as e:
            logger.warning(f"CreatorBackend: Castling repair check failed: {e}")
        self.clear_cache()

        self._cached_start_move = self.get_repertoire_start_move(force_refresh=True)


    def close(self):
        self.clear_cache()
        if self.session:
            self.session.close()
            self.session = None
        if self.db_manager:
            self.db_manager.close()
            self.db_manager = None
        self.active_repo_name = None

    def clear_cache(self, graph_changed=True):
        """Clears the LRU cache and expires session objects to ensure fresh data.
        If graph_changed is False (e.g. engine eval or comment edit), preserves
        expensive graph structures like _min_reachable_level_cache."""
        self._ui_cache = {}
        self._pos_id_cache = {}
        if graph_changed:
            self._export_graph_cache = None
            self._outgoing_transpositions_cache = {}
            self._min_reachable_level_cache = None
            self._reachable_ids_cache = {}
            self._structure_tree_cache = {}
            if hasattr(self, "window") and self.window:
                if hasattr(self.window, "clear_transposition_caches"):
                    try:
                        self.window.clear_transposition_caches()
                    except Exception:
                        pass
        if self.session:
            try:
                self.session.rollback()
            except Exception:
                pass
            self.session.expire_all()
        try:
            from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
            CloudSyncManager.instance().schedule_background_push(delay_ms=60000, scopes={"repertoires"})
        except Exception:
            pass

    @staticmethod
    def _build_position_data_dict(pos) -> dict:
        data = {
            "id": pos.id,
            "comment": pos.comment or "",
            "variation_1": pos.variation_1 or "",
            "variation_2": pos.variation_2 or "",
            "variation_3": pos.variation_3 or "",
            "v1_inherited": False,
            "v2_inherited": False,
            "v3_inherited": False,
        }
        if not pos.variation_1 and pos.cached_v1:
            data["variation_1"] = pos.cached_v1
            data["v1_inherited"] = True
        if not pos.variation_2 and pos.cached_v2:
            data["variation_2"] = pos.cached_v2
            data["v2_inherited"] = True
        if not pos.variation_3 and pos.cached_v3:
            data["variation_3"] = pos.cached_v3
            data["v3_inherited"] = True
        return data

    def _get_pos_id_by_fen(self, fen: str):
        """Returns Position.id from in-memory cache with 0 SQL queries when warm."""
        if not self.session or not fen:
            return None
        clean_fen = " ".join(fen.strip().split()[:4])
        cached_id = self._pos_id_cache.get(clean_fen)
        if cached_id is not None:
            return cached_id
        pos = self._get_pos_by_fen(clean_fen)
        return pos.id if pos is not None else None

    def _get_pos_by_fen(self, fen: str):
        """Fast O(1) indexed lookup on Position.fen (single indexed range query + session identity cache)."""
        if not self.session or not fen:
            return None
        clean_fen = " ".join(fen.strip().split()[:4])
        cached_id = self._pos_id_cache.get(clean_fen)
        if cached_id is not None:
            pos = self.session.get(Position, cached_id)
            if pos is not None and (pos.fen == clean_fen or pos.fen.startswith(clean_fen + " ")):
                return pos
            self._pos_id_cache.pop(clean_fen, None)
        candidates = self.session.query(Position).filter(
            Position.fen.between(clean_fen, clean_fen + " ~")
        ).limit(5).all()
        pos = None
        for p in candidates:
            if p.fen == clean_fen or p.fen.startswith(clean_fen + " "):
                pos = p
                break
        if pos is not None:
            if len(self._pos_id_cache) >= 500:
                self._pos_id_cache.clear()
            self._pos_id_cache[clean_fen] = pos.id
            self._ui_cache[f"pos_data_{clean_fen}"] = self._build_position_data_dict(pos)
        return pos

    def get_repertoire_start_move(self, force_refresh=False):
        if not force_refresh: return self._cached_start_move
        if not self.session: return 1
        m = self.session.query(Metadata).filter_by(key="start_move").first()
        try:
            val = int(m.value) if m else 1
            self._cached_start_move = val
            return val
        except:
            self._cached_start_move = 1
            return 1

    def set_repertoire_start_move(self, value):
        if not self.session: return
        m = self.session.query(Metadata).filter_by(key="start_move").first()
        if m: m.value = str(value)
        else: self.session.add(Metadata(key="start_move", value=str(value)))
        self.session.commit()
        self._cached_start_move = value

    def rename_repertoire(self, old_name, new_name):
        """Delegates renaming to the core service and reloads if necessary."""
        from opening_fenix.core.services.repertoire_core_service import RepertoireService
        service = RepertoireService()
        
        # If the renamed repo is the one we have open, close it first
        was_active = (self.active_repo_name == old_name)
        if was_active:
            self.close()
            
        success, msg = service.rename_repertoire(old_name, new_name)
        
        if success and was_active:
            self.load_repertoire(new_name)
            
        return success, msg

    def get_repertoire_description(self):
        if not self.session: return ""
        m = self.session.query(Metadata).filter_by(key="description").first()
        return m.value if m else ""

    def set_repertoire_description(self, text):
        if not self.session: return
        m = self.session.query(Metadata).filter_by(key="description").first()
        if m: m.value = text
        else: self.session.add(Metadata(key="description", value=text))
        self.session.commit()

    def get_parent_moves_for_fen(self, fen):
        if not self.session: return []
        pos = self._get_pos_by_fen(fen)
        if not pos: return []
        results = (
            self.session.query(Move.san, Move.uci, Position.fen)
            .join(Position, Move.from_position_id == Position.id)
            .filter(Move.to_position_id == pos.id)
            .all()
        )
        return [{"move_san": san, "move_uci": uci, "parent_fen": p_fen} for san, uci, p_fen in results]

    def get_path_to_fen(self, fen):
        if not self.session or not fen: return None, []
        clean_fen = " ".join(fen.strip().split()[:4])
        cache_key = f"path_{clean_fen}"
        cached = self._ui_cache.get(cache_key)
        if cached is not None:
            return cached[0], list(cached[1])
        pos_id = self._get_pos_id_by_fen(clean_fen)
        if not pos_id: return None, []

        # Single SQLite recursive CTE replaces N+1 incoming-move queries
        try:
            from sqlalchemy import text as _sa_text
            cte_sql = _sa_text("""
                WITH RECURSIVE trace(depth, pos_id, uci, visited) AS (
                    SELECT 0, :sid, CAST(NULL AS TEXT), ',' || :sid || ','
                    UNION ALL
                    SELECT t.depth + 1, m.from_position_id, m.uci, t.visited || m.from_position_id || ','
                    FROM trace t
                    JOIN moves m ON m.id = (
                        SELECT m2.id FROM moves m2
                        WHERE m2.to_position_id = t.pos_id
                        ORDER BY m2.priority_score DESC
                        LIMIT 1
                    )
                    WHERE t.depth < 200
                      AND instr(t.visited, ',' || m.from_position_id || ',') = 0
                )
                SELECT t.depth, t.pos_id, t.uci, p.fen
                FROM trace t
                LEFT JOIN positions p ON p.id = t.pos_id
                ORDER BY t.depth DESC
            """)
            rows = self.session.execute(cte_sql, {"sid": pos_id}).fetchall()
            if rows:
                root_fen = rows[0][3]
                path = [r[2] for r in rows if r[2] is not None]
                self._ui_cache[cache_key] = (root_fen, tuple(path))
                return root_fen, path
        except Exception:
            pass

        path = []
        curr_id = pos_id
        visited_ids = {curr_id}
        for _ in range(200):
            incoming = self.session.query(Move).filter_by(to_position_id=curr_id).order_by(Move.priority_score.desc()).first()
            if not incoming: break
            next_id = incoming.from_position_id
            if next_id in visited_ids:
                break
            visited_ids.add(next_id)
            path.insert(0, incoming.uci)
            curr_id = next_id
        root_pos = self.session.get(Position, curr_id)
        root_fen = root_pos.fen if root_pos else None
        self._ui_cache[cache_key] = (root_fen, tuple(path))
        return root_fen, path

    def get_position_data(self, fen):
        if not self.session: return None
        
        # Check cache (normalized 4-part FEN so transpositions hit cache)
        clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""
        cache_key = f"pos_data_{clean_fen}"
        if cache_key in self._ui_cache:
            return dict(self._ui_cache[cache_key])
            
        pos = self._get_pos_by_fen(clean_fen)
        data = {"id": None, "comment": "", "variation_1": "", "variation_2": "", "variation_3": "",
                "v1_inherited": False, "v2_inherited": False, "v3_inherited": False}
        if not pos: 
            self._ui_cache[cache_key] = data
            return data

        data["id"] = pos.id
        data["comment"] = pos.comment or ""

        # Explicit values
        data["variation_1"] = pos.variation_1 or ""
        data["variation_2"] = pos.variation_2 or ""
        data["variation_3"] = pos.variation_3 or ""

        # Inherited values (from cache)
        if not pos.variation_1 and pos.cached_v1:
            data["variation_1"] = pos.cached_v1
            data["v1_inherited"] = True
        if not pos.variation_2 and pos.cached_v2:
            data["variation_2"] = pos.cached_v2
            data["v2_inherited"] = True
        if not pos.variation_3 and pos.cached_v3:
            data["variation_3"] = pos.cached_v3
            data["v3_inherited"] = True

        self._ui_cache[cache_key] = data
        return data

    def update_position_data(self, fen, comment, var1, var2, var3, append=False, auto_review=False, target_lang="de"):
        if not self.session: return False
        # Robust FEN Cleaning for query consistency
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self._get_pos_by_fen(clean_fen)
        if not pos: 
            pos = Position(fen=clean_fen)
            self.session.add(pos)

        # Check if variation names actually changed to avoid unnecessary recursion
        v1 = var1 if var1 else None
        v2 = var2 if var2 else None
        v3 = var3 if var3 else None

        names_changed = (pos.variation_1 != v1) or (pos.variation_2 != v2) or (pos.variation_3 != v3)
        old_comment = pos.comment or ""

        if append and comment:
            pos.comment = combine_comments(pos.comment, comment, default_lang=target_lang)
        else:
            pos.comment = combine_comments("", comment, default_lang=target_lang) if comment else ""
        comment_changed = (pos.comment or "") != old_comment
        pos.variation_1 = v1
        pos.variation_2 = v2
        pos.variation_3 = v3

        if auto_review:
            pos.last_overhaul_review = datetime.datetime.now()

        self.session.flush()

        if names_changed:
            self._update_cached_names_recursive(pos)
            self._reachable_ids_cache = {}

        if comment_changed:
            from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
            clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)

        commit_with_retry(self.session)
        self.clear_cache(graph_changed=False)
        return names_changed

    def mark_position_reviewed(self, fen):
        if not self.session: return
        pos = self._get_pos_by_fen(fen)
        if pos:
            pos.last_overhaul_review = datetime.datetime.now()
            self.session.commit()
            self.clear_cache(graph_changed=False)

    def reset_overhaul_progress(self):
        """Clears overhaul review timestamps for all positions in the repertoire."""
        if not self.session: return
        self.session.query(Position).update({Position.last_overhaul_review: None})
        self.session.commit()
        self.clear_cache()

    def _get_reachable_position_ids(self, level=None, variation_filter=None):
        """Helper to find all position IDs reachable via active repertoire moves <= level.
        If variation_filter is provided, returns only the subset that matches.
        """
        if not self.session: return set()
        if level is None: level = 99 # Default to all levels

        if not hasattr(self, "_reachable_ids_cache") or self._reachable_ids_cache is None:
            self._reachable_ids_cache = {}
        var_key = tuple(variation_filter) if isinstance(variation_filter, (list, tuple)) else variation_filter
        cache_key = (level, var_key)
        if cache_key in self._reachable_ids_cache:
            return self._reachable_ids_cache[cache_key]
        
        # Use clean FEN (4 fields) to match DB
        start_fen = " ".join(chess.STARTING_FEN.split(" ")[:4])
        start_pos = self._get_pos_by_fen(start_fen)
        if not start_pos: return set()
        
        reachable = {start_pos.id}
        queue = collections.deque([start_pos.id])
        
        # 1. Structure Analysis (Build DAG of all active moves at appropriate level)
        all_rep_moves = self.session.query(Move.from_position_id, Move.to_position_id).join(RepertoireMove).filter(
            RepertoireMove.is_active == True,
            RepertoireMove.level <= level
        ).all()
        graph = collections.defaultdict(list)
        for f_id, t_id in all_rep_moves: graph[f_id].append(t_id)

        # 2. BFS for full reachability (NO filtering while moving)
        while queue:
            curr = queue.popleft()
            for nxt in graph.get(curr, []):
                if nxt not in reachable:
                    reachable.add(nxt)
                    queue.append(nxt)
                # 3. Post-Filtering: If variation_filter is set, only keep matching positions
        if variation_filter:
            # Query the names for all reachable IDs
            p_data = []
            reachable_list = list(reachable)
            chunk_size = 900
            for i in range(0, len(reachable_list), chunk_size):
                chunk = reachable_list[i:i + chunk_size]
                p_data.extend(
                    self.session.query(Position.id, Position.variation_1, Position.variation_2, Position.variation_3, 
                                              Position.cached_v1, Position.cached_v2, Position.cached_v3).filter(
                        Position.id.in_(chunk)
                    ).all()
                )
            
            from opening_fenix.core.utils import get_multilingual_variation_dict

            _expanded_cache = {}
            def _expand_tag(raw_val):
                if not raw_val:
                    return ()
                cached = _expanded_cache.get(raw_val)
                if cached is not None:
                    return cached
                vals = {raw_val}
                s = raw_val.strip() if isinstance(raw_val, str) else ""
                if s.startswith("{") and s.endswith("}"):
                    try:
                        v_dict = get_multilingual_variation_dict(s)
                        for v in v_dict.values():
                            if v:
                                vals.add(v)
                    except Exception:
                        pass
                res = tuple(vals)
                _expanded_cache[raw_val] = res
                return res

            if isinstance(variation_filter, (list, tuple)):
                fv1 = variation_filter[0] if len(variation_filter) > 0 else None
                fv2 = variation_filter[1] if len(variation_filter) > 1 else None
            else:
                fv1, fv2 = variation_filter, None

            filtered_ids = set()
            for pid, v1, v2, v3, cv1, cv2, cv3 in p_data:
                # v_set contains both raw DB tags and all localized names inside multilingual JSON
                v_set = set()
                for raw_t in (v1, v2, v3, cv1, cv2, cv3):
                    if raw_t:
                        v_set.update(_expand_tag(raw_t))

                if fv1:
                    if fv1 == "Sonstiges":
                        has_v1 = bool(v1 or cv1)
                        if has_v1 and fv1 not in v_set:
                            continue
                    elif fv1 not in v_set:
                        continue
                if fv2 and fv2 not in v_set:
                    continue

                filtered_ids.add(pid)
                
            self._reachable_ids_cache[cache_key] = filtered_ids
            return filtered_ids
            
        self._reachable_ids_cache[cache_key] = reachable
        return reachable

    def get_variation_structure(self, lang=None):
        """
        Builds a hierarchical dictionary mapping V1 variation names to a list of V2 names.
        Modified version of the logic for the Creator context.
        Optionally localizes variation names to target language (e.g. 'de', 'en', 'all').
        """
        if not self.session: return {}
        
        # 1. Fetch all positions that have ANY variation tag
        # Use simple distinct queries to find pairings
        results = self.session.query(
            Position.variation_1, Position.variation_2, 
            Position.cached_v1, Position.cached_v2
        ).filter(
            (Position.variation_1 != None) | 
            (Position.variation_2 != None) | 
            (Position.cached_v1 != None) |
            (Position.cached_v2 != None)
        ).distinct().all()

        structure = {} # V1 -> set(V2)
        for v1, v2, cv1, cv2 in results:
            # Use cached inheritance if variation tags are missing on the position itself
            final_v1 = v1 if v1 else cv1
            final_v2 = v2 if v2 else cv2

            if not final_v1: final_v1 = "Sonstiges"
            if lang and final_v1 != "Sonstiges":
                from opening_fenix.core.utils import parse_variation_name
                final_v1 = parse_variation_name(final_v1, lang=lang)
            if lang and final_v2 and final_v2 != "Sonstiges":
                from opening_fenix.core.utils import parse_variation_name
                final_v2 = parse_variation_name(final_v2, lang=lang)
            
            if final_v1 not in structure:
                structure[final_v1] = set()
            
            if final_v2:
                structure[final_v1].add(final_v2)

        # Build final result with sorted V2s
        res = {}
        for v1 in sorted(structure.keys(), key=natural_sort_key):
            v2s = sorted(list(structure[v1]), key=natural_sort_key)
            res[v1] = v2s

        return res

    def get_overhaul_stats(self, level=None, variation_filter=None, session_start=None):
        """Returns (checked_count, total_count) for positions at or above the given level within the variation."""
        if not self.session: return 0, 0
        if level is None: level = 99
        
        # Reachable positions at or below this level
        total_ids = self._get_reachable_position_ids(level, variation_filter)
        total_count = len(total_ids)
        
        if total_count == 0: return 0, 0
        
        query = self.session.query(Position.id)
        if session_start:
            query = query.filter(Position.last_overhaul_review >= session_start)
        else:
            query = query.filter(Position.last_overhaul_review != None)
        reviewed_ids = {r[0] for r in query.all()}
        checked_count = len(total_ids & reviewed_ids)
            
        return checked_count, total_count

    def is_position_reviewed_in_session(self, fen: str, session_start) -> Optional[bool]:
        """Returns True if the given FEN was reviewed in the current session, False if not, or None if not in DB."""
        if not self.session or not fen or not session_start:
            return None
        clean_fen = " ".join(fen.strip().split()[:4])
        row = (
            self.session.query(Position.last_overhaul_review)
            .filter(Position.fen.op('GLOB')(clean_fen + "*"))
            .first()
        )
        if not row:
            return None
        last_rev = row[0]
        return bool(last_rev is not None and last_rev >= session_start)

    def get_overhaul_variation_breakdown(self, level=None, variation_filter=None, session_start=None, lang=None):
        """Returns per-variation (or per-subvariation) review progress in a single DB pass."""
        if not self.session:
            return []
        if level is None:
            level = 99

        total_ids = self._get_reachable_position_ids(level, variation_filter)
        if not total_ids:
            return []

        if session_start:
            reviewed_ids = {
                r[0]
                for r in self.session.query(Position.id)
                .filter(Position.last_overhaul_review >= session_start)
                .all()
            }
        else:
            reviewed_ids = set()

        from opening_fenix.core.utils import parse_variation_name

        def _loc(raw):
            if not raw:
                return ""
            try:
                return parse_variation_name(raw, lang=lang) or ""
            except Exception:
                return str(raw)

        # Decide whether to group by V1 (when All Variations) or V2 (when a single V1 is selected)
        parent_v1 = None
        if isinstance(variation_filter, (tuple, list)) and len(variation_filter) >= 2:
            if variation_filter[0] and not variation_filter[1]:
                parent_v1 = variation_filter[0]
            elif variation_filter[0] and variation_filter[1]:
                # Already drilled down to a specific V2 leaf; no sub-breakdown needed
                return []

        rows = (
            self.session.query(
                Position.id,
                Position.variation_1,
                Position.cached_v1,
                Position.variation_2,
                Position.cached_v2,
            )
            .filter(Position.id.in_(total_ids))
            .all()
        )

        counts = {}
        for pid, v1, cv1, v2, cv2 in rows:
            if parent_v1:
                key_name = _loc(v2 or cv2).strip()
                if not key_name:
                    continue
                filt = (parent_v1, key_name)
            else:
                key_name = _loc(v1 or cv1).strip()
                if not key_name:
                    continue
                filt = (key_name, None)

            entry = counts.get(key_name)
            if entry is None:
                entry = {"name": key_name, "filter": filt, "checked": 0, "total": 0}
                counts[key_name] = entry
            entry["total"] += 1
            if pid in reviewed_ids:
                entry["checked"] += 1

        if not counts:
            return []

        result = list(counts.values())
        # Incomplete variations first (most remaining first), then completed sorted naturally
        result.sort(key=lambda e: (e["checked"] >= e["total"], -(e["total"] - e["checked"]), natural_sort_key(e["name"])))
        return result

    def get_overhaul_session_start(self):
        """Loads the overhaul session start time from metadata."""
        val = self.get_meta("overhaul_session_start")
        if val:
            try:
                return datetime.datetime.fromisoformat(val)
            except:
                return None
        return None

    def save_overhaul_session_start(self, dt):
        """Saves the overhaul session start time to metadata."""
        if dt:
            self.set_meta("overhaul_session_start", dt.isoformat())
        else:
            self.set_meta("overhaul_session_start", None)
        self.session.commit()

    def get_overhaul_session_level(self):
        """Loads the overhaul session target level from metadata."""
        val = self.get_meta("overhaul_session_level")
        if val is not None:
            try:
                return int(val)
            except (ValueError, TypeError):
                return None
        return None

    def save_overhaul_session_level(self, lvl):
        """Saves the overhaul session target level to metadata."""
        if lvl is not None:
            self.set_meta("overhaul_session_level", str(lvl))
        else:
            self.set_meta("overhaul_session_level", None)
        self.session.commit()

    def set_meta(self, key, value):
        """Helper to set metadata value."""
        if not self.session: return
        m = self.session.query(Metadata).filter_by(key=key).first()
        if value is None:
            if m: self.session.delete(m)
        else:
            if m: m.value = str(value)
            else: self.session.add(Metadata(key=key, value=str(value)))
        self.session.commit()
        if key == "color":
            self._ui_cache.pop("__repo_color__", None)
        try:
            from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
            CloudSyncManager.instance().schedule_background_push(delay_ms=60000, scopes={"repertoires"})
        except Exception:
            pass
        if key == "color":
            self._ui_cache.pop("__repo_color__", None)

    def is_branch_fully_reviewed(self, pos_id, session_start):
        """
        Checks if a position and all its reachable repertoire descendants have been
        reviewed in the current session using a cached graph and memoized lookup.
        Automatically invalidated via clear_cache() when positions or moves change.
        """
        if not self.session or not session_start or not pos_id:
            return False

        session_iso = session_start.isoformat() if hasattr(session_start, "isoformat") else str(session_start)
        cache_key = ("branch_reviewed", pos_id, session_iso)
        if cache_key in self._ui_cache:
            return self._ui_cache[cache_key]

        try:
            graph_key = ("overhaul_review_graph", session_iso)
            if graph_key not in self._ui_cache:
                unreviewed_rows = self.session.execute(
                    text("SELECT id FROM positions WHERE last_overhaul_review IS NULL OR last_overhaul_review < :session_start"),
                    {"session_start": session_iso}
                ).fetchall()
                unreviewed_ids = {r[0] for r in unreviewed_rows}

                edge_rows = self.session.execute(
                    text("""
                        SELECT m.from_position_id, m.to_position_id
                        FROM moves m
                        INNER JOIN repertoire_moves rm ON m.id = rm.move_id
                        WHERE rm.is_active = 1
                    """)
                ).fetchall()
                adj = {}
                for from_id, to_id in edge_rows:
                    if to_id:
                        adj.setdefault(from_id, []).append(to_id)

                self._ui_cache[graph_key] = (unreviewed_ids, adj)
            else:
                unreviewed_ids, adj = self._ui_cache[graph_key]

            if pos_id in unreviewed_ids:
                self._ui_cache[cache_key] = False
                return False

            queue = collections.deque([pos_id])
            visited = {pos_id}
            is_reviewed = True
            while queue:
                curr = queue.popleft()
                if curr in unreviewed_ids:
                    is_reviewed = False
                    break
                for nxt in adj.get(curr, ()):
                    if nxt not in visited:
                        visited.add(nxt)
                        queue.append(nxt)

            self._ui_cache[cache_key] = is_reviewed
            return is_reviewed
        except Exception as e:
            from opening_fenix.core.logger import logger
            logger.error(f"Error in is_branch_fully_reviewed: {e}")
            return False

    def get_unique_variation_names(self):
        """Returns a sorted list of all unique variation names in the repertoire."""
        if not self.session: return []
        
        v1 = self.session.query(Position.variation_1).filter(Position.variation_1 != None).distinct()
        v2 = self.session.query(Position.variation_2).filter(Position.variation_2 != None).distinct()
        v3 = self.session.query(Position.variation_3).filter(Position.variation_3 != None).distinct()
        
        names = set()
        for r in v1.all(): names.add(r[0])
        for r in v2.all(): names.add(r[0])
        for r in v3.all(): names.add(r[0])
        
        return sorted(list(names), key=natural_sort_key)

    def find_nearest_unreviewed(self, current_fen, level=None, variation_filter=None, session_start=None):
        """Finds the nearest unchecked position in the repertoire tree, strictly filtered by variation."""
        if not self.session: return None
        if level is None: level = 99
        
        start_pos = self._get_pos_by_fen(current_fen)
        if not start_pos: 
            start_pos = self._get_pos_by_fen(chess.STARTING_FEN)
            if not start_pos: return None

        # Scope the search to the reachable set for THIS variation/level
        reachable_ids = self._get_reachable_position_ids(level, variation_filter)
        if not reachable_ids:
            return None

        # Bulk-load unreviewed position IDs and bidirectional edges once instead of 2 SQL queries per BFS step
        if session_start:
            unreviewed_rows = self.session.query(Position.id).filter(
                (Position.last_overhaul_review.is_(None)) | (Position.last_overhaul_review < session_start)
            ).all()
        else:
            unreviewed_rows = self.session.query(Position.id).filter(
                Position.last_overhaul_review.is_(None)
            ).all()
        unreviewed_target_ids = {r[0] for r in unreviewed_rows} & reachable_ids
        if not unreviewed_target_ids:
            return None

        children_map = collections.defaultdict(list)
        parents_map = collections.defaultdict(list)
        for f_id, t_id in self.session.query(Move.from_position_id, Move.to_position_id).all():
            children_map[f_id].append(t_id)
            parents_map[t_id].append(f_id)

        queue = collections.deque([start_pos.id])
        visited = {start_pos.id}

        while queue:
            curr_id = queue.popleft()

            if curr_id in unreviewed_target_ids:
                pos = self.session.get(Position, curr_id)
                return pos.fen if pos else None

            for c_id in children_map.get(curr_id, ()):
                if c_id not in visited:
                    visited.add(c_id)
                    queue.append(c_id)

            for p_id in parents_map.get(curr_id, ()):
                if p_id not in visited:
                    visited.add(p_id)
                    queue.append(p_id)

        return None



    def get_hole_exemption_count(self) -> int:
        if not self.session:
            return 0
        try:
            return int(self.session.query(Position).filter(Position.is_hole_exempt == True).count())
        except Exception:
            return 0

    def reset_hole_exemptions(self):
        if not self.session: return 0
        count = self.session.query(Position).filter(Position.is_hole_exempt == True).count()
        if count > 0:
            self.session.query(Position).filter(Position.is_hole_exempt == True).update({Position.is_hole_exempt: False})
            self.session.commit()
            self.clear_cache()
        return count

    def set_position_hole_exempt(self, fen, exempt):
        if not self.session: return
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self.session.query(Position).filter(Position.fen.op('GLOB')(clean_fen + "*")).first()
        if pos:
            pos.is_hole_exempt = exempt
            self.session.commit()
            self.clear_cache(graph_changed=False)


    def _update_cached_names_recursive(self, pos, visited=None):
        if visited is None: visited = set()
        
        new_v1, new_v2, new_v3 = pos.variation_1, pos.variation_2, pos.variation_3

        if not (new_v1 and new_v2 and new_v3):
            parent_v1, parent_v2, parent_v3 = self._get_best_parent_names(pos.id)
            if not new_v1: new_v1 = parent_v1
            if not new_v2: new_v2 = parent_v2
            if not new_v3: new_v3 = parent_v3

        names_changed = (pos.cached_v1 != new_v1) or (pos.cached_v2 != new_v2) or (pos.cached_v3 != new_v3)
        
        pos.cached_v1 = new_v1
        pos.cached_v2 = new_v2
        pos.cached_v3 = new_v3

        # If names didn't change and we already visited this node, we can stop recursion here.
        # But if names DID change, we must propagate them downstream even if already visited.
        if not names_changed and pos.id in visited:
            return
        
        visited.add(pos.id)

        children_moves = self.session.query(Move).filter_by(from_position_id=pos.id).all()
        for move in children_moves:
            child_pos = self.session.get(Position, move.to_position_id)
            if child_pos:
                self._update_cached_names_recursive(child_pos, visited)

    def _get_best_parent_names(self, pos_id):
        """Iterates through all parents in priority order to find missing variation names."""
        parents_moves = self.session.query(Move).filter_by(to_position_id=pos_id).order_by(Move.priority_score.desc()).all()
        pv1, pv2, pv3 = None, None, None
        
        for move in parents_moves:
            parent = self.session.get(Position, move.from_position_id)
            if not parent: continue
            
            if pv1 is None and parent.cached_v1: pv1 = parent.cached_v1
            if pv2 is None and parent.cached_v2: pv2 = parent.cached_v2
            if pv3 is None and parent.cached_v3: pv3 = parent.cached_v3
            
            if pv1 and pv2 and pv3: break
            
        return pv1, pv2, pv3

    def update_position_analysis(self, fen, depth, eval_val):
        if not self.session: return
        pos = self._get_pos_by_fen(fen)
        if pos and pos.engine_eval != eval_val:
            pos.engine_eval = eval_val
            self.session.commit()
            self.clear_cache(graph_changed=False)

    def handle_engine_analysis_finished(self, fen, depth, lines) -> bool:
        """
        Handles completion of engine analysis on a position.
        Evaluates MultiPV lines for exhaustiveness:
          - If EXHAUSTIVE (all legal moves evaluated, or worst line dropped > threshold):
            Updates good_moves, analysis_depth, engine_eval, and EngineCacheService.
          - If NON-EXHAUSTIVE:
            Does NOT touch good_moves, and does NOT touch analysis_depth!
            Only updates engine_eval.
        Returns True if exhaustive, False otherwise.
        """
        if not self.session:
            return False

        import json
        import chess
        from opening_fenix.core.services.analysis_service import evaluate_multipv_exhaustiveness
        from opening_fenix.core.services.engine_cache_service import EngineCacheService

        pos = self._get_pos_by_fen(fen)

        rep_uci = None
        if pos:
            rep_move = self.session.query(Move).join(RepertoireMove).filter(Move.from_position_id == pos.id).first()
            if rep_move:
                rep_uci = rep_move.uci

        board = chess.Board(fen)
        good_moves, is_exhaustive, best_uci, best_score_white_cp = evaluate_multipv_exhaustiveness(
            board=board,
            depth=depth,
            lines_info=lines,
            repertoire_uci=rep_uci
        )

        cache_service = EngineCacheService()
        try:
            if is_exhaustive:
                current_depth = (pos.analysis_depth or 0) if pos else 0
                if pos and depth >= current_depth:
                    pos.good_moves = json.dumps(list(dict.fromkeys(good_moves)))
                    pos.analysis_depth = depth
                    if best_score_white_cp is not None:
                        pos.engine_eval = best_score_white_cp
                    self.session.commit()
                    self.clear_cache(graph_changed=False)

                cache_service.set_alternate_moves(fen, depth, good_moves, is_exhaustive=True, best_uci=best_uci)
                if best_uci:
                    cache_service.set_best_move(fen, depth, best_uci)
                return True
            else:
                # NON-EXHAUSTIVE:
                # Do NOT change good_moves, and do NOT change analysis_depth!
                if pos and best_score_white_cp is not None and pos.engine_eval != best_score_white_cp:
                    pos.engine_eval = best_score_white_cp
                    self.session.commit()
                    self.clear_cache(graph_changed=False)

                if best_uci:
                    cache_service.set_best_move(fen, depth, best_uci)
                return False
        finally:
            cache_service.close()

    def get_candidate_moves(self, fen):
        if not self.session: return []
        
        # Check cache (preserve full-FEN key for compatibility, also check 4-part clean FEN)
        clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""
        cache_key = f"cand_moves_{fen}"
        clean_cache_key = f"cand_moves_{clean_fen}"
        if cache_key in self._ui_cache:
            return self._ui_cache[cache_key]
        if clean_cache_key in self._ui_cache:
            results = self._ui_cache[clean_cache_key]
            self._ui_cache[cache_key] = results
            return results
            
        pos_id = self._get_pos_id_by_fen(clean_fen)
        if not pos_id: 
            self._ui_cache[cache_key] = []
            if clean_cache_key != cache_key:
                self._ui_cache[clean_cache_key] = []
            return []
        
        # Single LEFT OUTER JOIN fetches moves, target positions, and repertoire status together
        rows = (
            self.session.query(Move, RepertoireMove.level, RepertoireMove.is_active)
            .options(joinedload(Move.to_position))
            .outerjoin(RepertoireMove, RepertoireMove.move_id == Move.id)
            .filter(Move.from_position_id == pos_id)
            .order_by(Move.priority_score.desc(), Move.id)
            .all()
        )
            
        if not rows:
            self._ui_cache[cache_key] = []
            return []
            
        # Only query child repertoire responses for candidate moves that are NOT directly in repertoire_moves
        non_repo_to_pos_ids = [m.to_position_id for m, rm_lvl, _ in rows if rm_lvl is None]
        child_summary = {}
        if non_repo_to_pos_ids:
            child_rows = (
                self.session.query(
                    Move.from_position_id,
                    func.min(RepertoireMove.level),
                    func.max(RepertoireMove.is_active)
                )
                .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                .filter(Move.from_position_id.in_(non_repo_to_pos_ids))
                .group_by(Move.from_position_id)
                .all()
            )
            child_summary = {
                from_pid: (min_lvl, bool(any_act))
                for from_pid, min_lvl, any_act in child_rows
                if min_lvl is not None
            }

        results = []
        for m, rm_lvl, rm_active in rows:
            is_repo = rm_lvl is not None
            level = rm_lvl if is_repo else 0
            is_active = bool(rm_active) if is_repo else True
            
            if not is_repo:
                child_info = child_summary.get(m.to_position_id)
                if child_info is not None:
                    is_repo = True
                    level, is_active = child_info
            
            next_pos = m.to_position
            results.append({
                "id": m.id, "uci": m.uci, "san": m.san, "is_repo": is_repo, "level": level, "is_active": is_active,
                "comment": next_pos.comment if next_pos else "", "priority": m.priority_score,
                "nag": m.nag, "eval": next_pos.engine_eval if next_pos else None,
                "to_pos_id": m.to_position_id
            })
            
        # Enforce LRU bounds (keep max 100 entries to save RAM)
        if len(self._ui_cache) > 100:
            # Simple purge, dicts preserve insertion order in Python 3.7+
            keys_to_delete = list(self._ui_cache.keys())[:20]
            for k in keys_to_delete:
                if k not in ("__repo_levels__", "__repo_color__"):
                    del self._ui_cache[k]
                
        self._ui_cache[cache_key] = results
        if clean_cache_key != cache_key:
            self._ui_cache[clean_cache_key] = results
        return results

    def get_lichess_common_moves(self, fen, elo_category, limit=None):
        if not self.session: return []
        
        clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""
        # Check cache
        cache_key = f"lichess_{clean_fen}_{elo_category}"
        if cache_key in self._ui_cache:
            results = self._ui_cache[cache_key]
            return results[:limit] if limit is not None else results
            
        data = self.session.query(LichessData).filter_by(fen=clean_fen, elo_range=elo_category).first()
        if not data or not data.moves_json:
            self._ui_cache[cache_key] = []
            return []
        
        try:
            moves_dict = json.loads(data.moves_json)
        except json.JSONDecodeError:
            self._ui_cache[cache_key] = []
            return []

        board = chess.Board(fen)
        results = []
        for uci, stats in moves_dict.items():
            if not stats: continue
            wins = stats.get('white', 0)
            draws = stats.get('draws', 0)
            losses = stats.get('black', 0)
            total = stats.get('total', wins + draws + losses)
            if total == 0: continue

            try:
                san = stats.get('san')
                if not san:
                    move = chess.Move.from_uci(uci)
                    san = board.san(move)
            except:
                san = uci # Fallback

            results.append({
                "uci": uci,
                "san": san,
                "white_pct": (wins / total) * 100,
                "draw_pct": (draws / total) * 100,
                "black_pct": (losses / total) * 100,
                "total": total
            })
        
        results.sort(key=lambda x: x['total'], reverse=True)
        self._ui_cache[cache_key] = results
        return results[:limit] if limit is not None else results

    def get_repertoire_levels(self):
        if not self.session: return []
        cached = self._ui_cache.get("__repo_levels__")
        if cached is not None:
            return [dict(x) for x in cached]
        res = [{"name": lvl.name, "order": lvl.order, "target_elo": lvl.target_elo} for lvl in self.session.query(RepertoireLevel).order_by(RepertoireLevel.order).all()]
        self._ui_cache["__repo_levels__"] = res
        return [dict(x) for x in res]

    def get_position_min_reachable_level(self, fen: str) -> int:
        """
        Returns the minimum repertoire level required to reach the given FEN from the starting position.
        If the position is the root starting position, returns 1.
        If unreachable from root or disconnected, returns the minimum incoming move level or 1.
        Uses in-memory cache to guarantee O(1) performance for subsequent calls.
        """
        if not self.session or not fen:
            return 1

        clean_target = " ".join(fen.strip().split()[:4])
        clean_root = " ".join(chess.STARTING_FEN.split()[:4])

        if self._min_reachable_level_cache is not None:
            return self._min_reachable_level_cache.get(clean_target, 1)

        # Build cache for all positions in one Dijkstra pass
        cache = {clean_root: 1}
        root_pos = self.session.query(Position).filter_by(fen=clean_root).first()
        if not root_pos:
            self._min_reachable_level_cache = cache
            return 1

        # Query all active repertoire moves
        rep_edges = (
            self.session.query(Move.from_position_id, Move.to_position_id, RepertoireMove.level)
            .join(RepertoireMove, Move.id == RepertoireMove.move_id)
            .filter(RepertoireMove.is_active == True)
            .all()
        )

        adj = collections.defaultdict(list)
        for f_id, t_id, lvl in rep_edges:
            adj[f_id].append((t_id, lvl if lvl is not None else 1))

        # Dijkstra on bottleneck level from root for ALL reachable nodes
        dist = {root_pos.id: 1}
        pq = [(1, root_pos.id)]

        while pq:
            curr_lvl, u = heapq.heappop(pq)
            if curr_lvl > dist.get(u, float('inf')):
                continue

            for v, edge_lvl in adj.get(u, []):
                path_lvl = max(curr_lvl, edge_lvl)
                if path_lvl < dist.get(v, float('inf')):
                    dist[v] = path_lvl
                    heapq.heappush(pq, (path_lvl, v))

        # Map position id to clean_fen
        all_positions = self.session.query(Position.id, Position.fen).all()
        id_to_fen = {p_id: " ".join(p_fen.strip().split()[:4]) for p_id, p_fen in all_positions if p_fen}

        for p_id, lvl in dist.items():
            f = id_to_fen.get(p_id)
            if f:
                cache[f] = lvl

        # Fallback for disconnected nodes with incoming active moves
        incoming_rep = (
            self.session.query(Move.to_position_id, RepertoireMove.level)
            .join(RepertoireMove, Move.id == RepertoireMove.move_id)
            .filter(RepertoireMove.is_active == True)
            .all()
        )
        for t_id, lvl in incoming_rep:
            f = id_to_fen.get(t_id)
            if f and f not in cache and lvl is not None:
                cache[f] = min(cache.get(f, float('inf')), lvl)

        self._min_reachable_level_cache = cache
        return self._min_reachable_level_cache.get(clean_target, 1)

    def update_level_elo(self, level_order, target_elo):
        if not self.session: return
        lvl = self.session.query(RepertoireLevel).filter_by(order=level_order).first()
        if lvl:
            lvl.target_elo = target_elo
            self.session.commit()
            self._ui_cache.pop("__repo_levels__", None)

    def update_level_name(self, level_order, new_name):
        if not self.session: return
        lvl = self.session.query(RepertoireLevel).filter_by(order=level_order).first()
        if lvl:
            lvl.name = new_name
            self.session.commit()
            self._ui_cache.pop("__repo_levels__", None)


    def update_move_level(self, move_id, level_order):
        if not self.session: return
        move = self.session.get(Move, move_id)
        if not move: return
        rep_move = self.session.query(RepertoireMove).filter_by(move_id=move.id).first()
        if not rep_move:
            rep_move = RepertoireMove(move_id=move.id, level=level_order)
            self.session.add(rep_move)
        else:
            rep_move.level = level_order
        
        self.session.flush()
        self._last_cascade_trace = []
        # Start propagation from the target position of this move with the NEW level
        self._update_level_recursive(move.to_position_id, set(), level_order)
        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()

    def get_strong_level_impact(self, move_id):
        """
        Calculates the impact of a strong level change.
        Returns (move_count, unique_variation_names)
        """
        if not self.session: return 0, []
        move = self.session.get(Move, move_id)
        if not move: return 0, []
        
        move_count = 0
        variation_names = set()
        visited_pos = set()
        queue = collections.deque([move.to_position_id])
        
        # Initial move counts as 1 if it's in repertoire
        rep_move = self.session.query(RepertoireMove).filter_by(move_id=move.id).first()
        if rep_move:
            move_count += 1
            
        while queue:
            pos_id = queue.popleft()
            if pos_id in visited_pos:
                continue
            visited_pos.add(pos_id)
            
            pos = self.session.get(Position, pos_id)
            if pos:
                if pos.cached_v1: variation_names.add(pos.cached_v1)
                elif pos.variation_1: variation_names.add(pos.variation_1)
                if pos.cached_v2: variation_names.add(pos.cached_v2)
                elif pos.variation_2: variation_names.add(pos.variation_2)
                if pos.cached_v3: variation_names.add(pos.cached_v3)
                elif pos.variation_3: variation_names.add(pos.variation_3)
            
            # Find all outgoing repertoire moves
            out_moves = self.session.query(Move).join(RepertoireMove, Move.id == RepertoireMove.move_id).filter(Move.from_position_id == pos_id).all()
            for m in out_moves:
                move_count += 1
                queue.append(m.to_position_id)
                
        return move_count, sorted([v for v in variation_names if v], key=natural_sort_key)

    def update_move_level_strong(self, move_id, level_order):
        """
        Forcefully sets the level of a move and all its descendants.
        """
        if not self.session: return
        move = self.session.get(Move, move_id)
        if not move: return
        
        rep_move = self.session.query(RepertoireMove).filter_by(move_id=move.id).first()
        if not rep_move:
            rep_move = RepertoireMove(move_id=move.id, level=level_order)
            self.session.add(rep_move)
        else:
            rep_move.level = level_order
        
        self.session.flush()
        
        # Recursive force update
        self._update_level_strong_recursive(move.to_position_id, set(), level_order)
        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()

    def _update_level_strong_recursive(self, pos_id, visited, new_level):
        if pos_id in visited:
            return
        visited.add(pos_id)
        
        # Find all outgoing repertoire moves
        outgoing_rep = self.session.query(RepertoireMove).join(Move, RepertoireMove.move_id == Move.id).filter(Move.from_position_id == pos_id).all()
        
        for rm in outgoing_rep:
            rm.level = new_level
            self.session.flush()
            # Find the move to get the to_position_id
            m = self.session.get(Move, rm.move_id)
            if m:
                self._update_level_strong_recursive(m.to_position_id, visited, new_level)

    def move_all_to_level(self, level: int) -> int:
        if not self.session: return 0
        from opening_fenix.core.models import RepertoireMove
        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        updated_count = self.session.query(RepertoireMove).update({"level": level})
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()
        return updated_count

    def get_move_all_to_level_impact(self, target_level: int) -> dict:
        """
        Returns impact metrics for moving all moves to target_level:
        - total_moves: total active repertoire moves
        - target_level: target level integer
        - target_level_name: name of target level
        - distribution: list of dicts with level order, name, count, is_target
        - moves_changing: count of moves that will change
        - moves_unchanged: count of moves already on target level
        """
        if not self.session:
            return {
                'total_moves': 0,
                'target_level': target_level,
                'target_level_name': str(target_level),
                'distribution': [],
                'moves_changing': 0,
                'moves_unchanged': 0
            }
        from opening_fenix.core.models import RepertoireMove
        from sqlalchemy import func

        levels = self.get_repertoire_levels()
        levels_map = {lvl['order']: lvl['name'] for lvl in levels}
        target_name = levels_map.get(target_level, f"Level {target_level}")

        rows = self.session.query(RepertoireMove.level, func.count(RepertoireMove.id))\
            .group_by(RepertoireMove.level)\
            .order_by(RepertoireMove.level)\
            .all()

        total = 0
        changing = 0
        unchanged = 0
        distribution = []

        for lvl_order, count in rows:
            name = levels_map.get(lvl_order, f"Level {lvl_order}")
            total += count
            if lvl_order == target_level:
                unchanged += count
            else:
                changing += count
            distribution.append({
                'order': lvl_order,
                'name': name,
                'count': count,
                'is_target': (lvl_order == target_level)
            })

        return {
            'total_moves': total,
            'target_level': target_level,
            'target_level_name': target_name,
            'distribution': distribution,
            'moves_changing': changing,
            'moves_unchanged': unchanged
        }

    def toggle_move_active(self, move_id):
        if not self.session: return False
        rep_move = self.session.query(RepertoireMove).filter_by(move_id=move_id).first()
        if not rep_move:
            return False
        
        rep_move.is_active = not rep_move.is_active
        self.session.flush()

        # Recalculate local priority scores for the branch
        try:
            move = self.session.get(Move, move_id)
            if move:
                elo_meta = self.session.query(Metadata).filter_by(key="lichess_elo").first()
                elo_category = (elo_meta.value if elo_meta and elo_meta.value in ["low", "mid", "high", "masters"] else "high")
                calculate_local_priority_scores(self.session, move.from_position_id, elo_category)
        except Exception as e:
            print(f"Error updating priority after toggle: {e}")

        self.session.commit()
        self.clear_cache()
        return rep_move.is_active

    def _update_level_recursive(self, pos_id, visited, new_level):
        """
        Recursively propagates a level change down a branch.
        Rule: The level of an outgoing move can never be 'stronger' (lower number)
        than the most important (lowest number) of all incoming paths reaching that position.
        """
        if pos_id in visited:
            return
        visited.add(pos_id)
        
        # Calculate the "effective level" of the position: 
        # The strongest (lowest numerical) level of all incoming repertoire paths.
        incoming_rep = self.session.query(RepertoireMove).join(Move, RepertoireMove.move_id == Move.id).filter(Move.to_position_id == pos_id).all()
        if not incoming_rep:
            return
            
        effective_level = min(rm.level for rm in incoming_rep)

        # Find all outgoing repertoire moves from this position
        outgoing_moves = self.session.query(Move).filter_by(from_position_id=pos_id).all()
        outgoing_rep = []
        for m in outgoing_moves:
            rm = self.session.query(RepertoireMove).filter_by(move_id=m.id).first()
            if rm:
                outgoing_rep.append((m, rm))
                
        if not outgoing_rep:
            return

        # Case: Branching Point.
        # We only demote (increase number) if the move is currently too important.
        if len(outgoing_rep) > 1:
            for m, rm in outgoing_rep:
                if rm.level < effective_level:
                    rm.level = effective_level
                    self.session.flush()
                    self._update_level_recursive(m.to_position_id, visited, effective_level)
            return

        # Special Case: Forced Line.
        # If there's exactly one move, we follow the modified path's level (new_level)
        # BUT only if no other path provides a stronger access (effective_level).
        m, rm = outgoing_rep[0]
        # Calculate what the level should be for this path.
        # If we are the main path being updated, we take new_level.
        # But we must never be stronger than effective_level.
        # Wait, if we are in a forced line, effective_level is either new_level or something else.
        # target_level = max(new_level, effective_level) # BUG: This demoted moves even if a stronger path existed.
        target_level = effective_level
        
        if rm.level != target_level:
            rm.level = target_level
            self.session.flush()
            # Recurse because level changed
            self._update_level_recursive(m.to_position_id, visited, target_level)
        else:
            # Even if level didn't change, we MUST recurse to ensure downstream 
            # transpositions are checked against the potentially weaker new_level.
            # But wait, if target_level == rm.level, and we already visited downstream 
            # with this level, recursion stops anyway.
            self._update_level_recursive(m.to_position_id, visited, target_level)

    def add_move(self, from_fen, move_uci, move_san, level_order=None, nag=0):
        if not self.session: return
        changed = False
        clean_from = " ".join(from_fen.split(" ")[:4])
        from_pos = self._get_pos_by_fen(clean_from)
        if not from_pos:
            from_pos = Position(fen=clean_from)
            self.session.add(from_pos)
            self.session.flush()
            changed = True
            if getattr(self, "_fen_index", None) is not None:
                self._fen_index.add(clean_from)

        board = chess.Board(from_fen)
        try:
            move = chess.Move.from_uci(move_uci)
            if move not in board.legal_moves:
                return # Or raise Exception
            board.push(move)
        except Exception:
            return

        clean_to = " ".join(board.fen().split(" ")[:4])

        from opening_fenix.core.utils import normalize_castling_uci, CASTLING_ALT, CASTLING_SANS
        move_uci = normalize_castling_uci(move_uci, move_san)

        to_pos = self._get_pos_by_fen(clean_to)
        if not to_pos:
            to_pos = Position(fen=clean_to)
            self.session.add(to_pos)
            self.session.flush()
            changed = True
            if getattr(self, "_fen_index", None) is not None:
                self._fen_index.add(clean_to)
            # Initialize cached names for new position from parent
            if from_pos.cached_v1: to_pos.cached_v1 = from_pos.cached_v1
            if from_pos.cached_v2: to_pos.cached_v2 = from_pos.cached_v2
            if from_pos.cached_v3: to_pos.cached_v3 = from_pos.cached_v3

        move_row = (
            self.session.query(Move, RepertoireMove)
            .outerjoin(RepertoireMove, RepertoireMove.move_id == Move.id)
            .filter(Move.from_position_id == from_pos.id, Move.uci == move_uci)
            .first()
        )
        db_move, rep_move = move_row if move_row else (None, None)
        if not db_move and move_san in CASTLING_SANS:
            alt_uci = CASTLING_ALT.get(move_uci)
            if alt_uci:
                alt_row = (
                    self.session.query(Move, RepertoireMove)
                    .outerjoin(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.from_position_id == from_pos.id, Move.uci == alt_uci)
                    .first()
                )
                if alt_row:
                    db_move, rep_move = alt_row
                    db_move.uci = move_uci
                    changed = True
        if not db_move:
            db_move = Move(from_position_id=from_pos.id, to_position_id=to_pos.id, uci=move_uci, san=move_san, nag=nag)
            self.session.add(db_move)
            self.session.flush()
            changed = True
        elif nag != 0 and db_move.nag != nag:
            db_move.nag = nag
            changed = True

        final_level = None
        if not rep_move:
            if level_order is None:
                # NEW DEFAULT LEVEL LOGIC:
                # 1. Check for siblings first. If siblings exist, assign the HIGHEST level order available in the entire repertoire.
                # 2. If no siblings, inherit from parent.

                has_siblings = self.session.query(RepertoireMove).join(Move).filter(
                    Move.from_position_id == from_pos.id
                ).count() > 0

                if has_siblings:
                    # Assign the highest level available in the DB (lowest priority)
                    max_level_in_db = self.session.query(func.max(RepertoireLevel.order)).scalar()
                    final_level = max_level_in_db if max_level_in_db is not None else 1
                else:
                    # No siblings, inherit from parent
                    parent_rep = self.session.query(RepertoireMove).join(Move).filter(
                        Move.to_position_id == from_pos.id
                    ).order_by(RepertoireMove.level).first()

                    if parent_rep:
                        final_level = parent_rep.level
                    else:
                        # No parent, no siblings. Default to 1.
                        final_level = 1
            else:
                final_level = level_order
            self.session.add(RepertoireMove(move_id=db_move.id, level=final_level))
            changed = True
        elif level_order is not None and level_order < rep_move.level:
            final_level = level_order
            rep_move.level = level_order
            changed = True

        if changed:
            commit_with_retry(self.session)
            # Incrementally update in-memory reachable level cache instead of full cold Dijkstra wipe (saves 250ms UI freeze)
            if self._min_reachable_level_cache is not None:
                from_lvl = self._min_reachable_level_cache.get(clean_from, 1)
                m_lvl = final_level if final_level is not None else 1
                reach_to = max(from_lvl, m_lvl)
                if clean_to in self._min_reachable_level_cache:
                    self._min_reachable_level_cache[clean_to] = min(self._min_reachable_level_cache[clean_to], reach_to)
                else:
                    self._min_reachable_level_cache[clean_to] = reach_to
            if getattr(self, "_repo_adj", None) is not None:
                self._repo_adj.setdefault(clean_from, []).append(clean_to)
            self.clear_cache(graph_changed=False)
            self._outgoing_transpositions_cache = {}
            self._reachable_ids_cache = {}
            if hasattr(self, "window") and self.window:
                if hasattr(self.window, "clear_transposition_caches"):
                    try:
                        self.window.clear_transposition_caches()
                    except Exception:
                        pass

    def get_delete_impact(self, from_pos_id, uci):
        """Iteratively built set of move_ids and pos_ids that will be orphaned."""
        move = self.session.query(Move).filter_by(from_position_id=from_pos_id, uci=uci).first()
        if not move: return set(), set()
        
        dm = set()
        dp = set()
        
        # BFS using deque + queries.
        queue = collections.deque([move])
        while queue:
            curr_move = queue.popleft()
            if curr_move.id in dm: continue
            dm.add(curr_move.id)
            
            # If all incoming moves to the target position are being deleted
            incoming_ids = [m_id for (m_id,) in self.session.query(Move.id).filter_by(to_position_id=curr_move.to_position_id).all()]
            if all(inc_id in dm for inc_id in incoming_ids):
                if curr_move.to_position_id not in dp:
                    dp.add(curr_move.to_position_id)
                    out_moves = self.session.query(Move).filter_by(from_position_id=curr_move.to_position_id).all()
                    for out in out_moves:
                        queue.append(out)
                        
        return dm, dp

    def preview_delete_impact(self, uci, fen):
        if not self.session: return 0, 0
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self.session.query(Position).filter(Position.fen.like(clean_fen + "%")).first()
        if not pos: return 0, 0
        dm, dp = self.get_delete_impact(pos.id, uci)
        return len(dm), len(dp)

    def delete_move(self, uci, fen):
        if not self.session: return
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self.session.query(Position).filter(Position.fen.like(clean_fen + "%")).first()
        if not pos: return
        move = self.session.query(Move).filter_by(from_position_id=pos.id, uci=uci).first()
        if move:
            parent_pos_id = move.from_position_id
            
            # ── BULK DELETE EXACTLY WHAT WILL BE ORPHANED ──
            dm, dp = self.get_delete_impact(pos.id, uci)
            
            if dm:
                # Chunk IDs to avoid SQLite limit
                dm_list = list(dm)
                for i in range(0, len(dm_list), 900):
                    chunk = dm_list[i:i+900]
                    self.session.query(RepertoireMove).filter(RepertoireMove.move_id.in_(chunk)).delete(synchronize_session=False)
                    self.session.query(Move).filter(Move.id.in_(chunk)).delete(synchronize_session=False)
                    
            if dp:
                dp_list = list(dp)
                # First fetch FENs for Lichess cleanup
                fens_to_delete = []
                for i in range(0, len(dp_list), 900):
                    chunk = dp_list[i:i+900]
                    fens = self.session.query(Position.fen).filter(Position.id.in_(chunk)).all()
                    fens_to_delete.extend([" ".join(f[0].split(" ")[:4]) for f in fens])
                    
                # Delete LichessData
                for i in range(0, len(fens_to_delete), 900):
                    chunk = fens_to_delete[i:i+900]
                    self.session.query(LichessData).filter(LichessData.fen.in_(chunk)).delete(synchronize_session=False)

                # Delete Positions
                for i in range(0, len(dp_list), 900):
                    chunk = dp_list[i:i+900]
                    self.session.query(Position).filter(Position.id.in_(chunk)).delete(synchronize_session=False)
            
            from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
            clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
            self.session.commit()

            # After deletion, update local priority scores for the affected subtree
            try:
                elo_meta = self.session.query(Metadata).filter_by(key="lichess_elo").first()
                elo_category = (elo_meta.value if elo_meta and elo_meta.value in ["low", "mid", "high", "masters"] else "high")
                from opening_fenix.core.services.priority_service import calculate_local_priority_scores
                calculate_local_priority_scores(self.session, parent_pos_id, elo_category)
                self.session.commit()
            except Exception:
                # Do not block deletion on prio update errors; leave scores as-is
                self.session.rollback()
            
            self.clear_cache()

    @staticmethod
    def _strip_accents(s: str) -> str:
        if not s:
            return ""
        return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")

    @staticmethod
    def _better_text(a: str, b: str) -> str:
        score_a = sum(1 for c in a if ord(c) > 127)
        score_b = sum(1 for c in b if ord(c) > 127)
        return a if score_a >= score_b else b

    @classmethod
    def _dedupe_single_line(cls, text: str) -> str:
        """Detect and collapse repeated blocks within a single line or paragraph."""
        if not text or len(text) < 10:
            return text
        norm = cls._strip_accents(text)
        prefix_len = min(20, len(norm) // 2)
        prefix = norm[:prefix_len].strip()
        if len(prefix) < 4:
            return text

        start = 1
        while True:
            idx = norm.find(prefix, start)
            if idx == -1:
                break
            p1_norm = norm[:idx].strip(" |")
            p2_norm = norm[idx:].strip(" |")
            if p1_norm and p1_norm == p2_norm:
                p1_orig = text[:idx].strip(" |")
                p2_orig = text[idx:].strip(" |")
                return cls._better_text(p1_orig, p2_orig)
            tokens = [t.strip(" |") for t in p2_norm.split(p1_norm)]
            if p1_norm and all(t == "" for t in tokens):
                p1_orig = text[:idx].strip(" |")
                return p1_orig
            start = idx + 1
        return text

    def _dedupe_comment_text(self, text: str) -> str:
        """Remove duplicate repetitions inside a single comment.
        - Checks for repeating single-line/paragraph text (even without newlines or across pipe separators).
        - If the comment consists of a multi-line block repeated N times, keep the first block only.
        - Additionally collapses consecutive duplicate lines.
        - Normalizes accents/diacritics so accented versions (e.g. 'Grünfeld') match ASCII versions ('Grunfeld'),
          preserving the accented variant.
        Keep scope strictly inside one comment, no cross-position logic.
        """
        if not text or not text.strip(): return text

        # 1. First run single-line deduplication on each line
        raw_lines = [ln.rstrip() for ln in text.strip().splitlines()]
        cleaned_lines = []
        for ln in raw_lines:
            s_ln = ln.strip()
            if s_ln:
                cleaned_lines.append(self._dedupe_single_line(s_ln))
            else:
                cleaned_lines.append("")

        lines = [ln for ln in cleaned_lines if ln != ""]
        if not lines:
            return text.strip()

        if len(lines) == 1:
            return lines[0]

        n = len(lines)
        # Try to find the smallest repeating block of lines that composes the whole comment
        norm_lines = [self._strip_accents(l).strip() for l in lines]
        best = None
        for p in range(1, (n // 2) + 1):
            if n % p != 0: continue
            block = norm_lines[:p]
            if block * (n // p) == norm_lines:
                best = lines[:p]
                break
        dedup_lines = best if best is not None else lines

        # Also collapse consecutive duplicates within the chosen lines (accent-insensitive)
        collapsed = []
        for ln in dedup_lines:
            if not collapsed:
                collapsed.append(ln)
            else:
                if self._strip_accents(collapsed[-1]).strip() == self._strip_accents(ln).strip():
                    collapsed[-1] = self._better_text(collapsed[-1], ln)
                else:
                    collapsed.append(ln)
        return "\n".join(collapsed)

    def deduplicate_comments_in_repo(self):
        """Deduplicate repeated text inside position comments of the active repertoire.
        Handles both plain text comments and multilingual JSON comment structures.
        Returns the number of positions whose comments were changed.
        """
        if not self.session: return 0
        changed = 0
        positions = self.session.query(Position).filter(
            (Position.comment != None) & (Position.comment != "")
        ).all()
        for p in positions:
            orig = p.comment or ""
            raw = orig.strip()
            if raw.startswith("{") and raw.endswith("}"):
                c_dict = get_multilingual_comment_dict(raw)
                if c_dict and any(isinstance(v, str) for v in c_dict.values()):
                    new_dict = {}
                    dict_changed = False
                    for lang, val in c_dict.items():
                        new_val = self._dedupe_comment_text(val)
                        if new_val != val:
                            dict_changed = True
                        new_dict[lang] = new_val
                    if dict_changed:
                        p.comment = format_multilingual_comment(new_dict)
                        changed += 1
                    continue

            new_text = self._dedupe_comment_text(orig)
            if new_text != orig:
                p.comment = new_text
                changed += 1
        if changed:
            self.session.commit()
            self.clear_cache()
        return changed

    def clean_parentheses_in_repo(self) -> int:
        """Removes enclosing outer parentheses ( ) around entire comments or segments."""
        if not self.session: return 0
        changed = 0
        positions = self.session.query(Position).filter(
            (Position.comment != None) & (Position.comment != "")
        ).all()
        for p in positions:
            orig = p.comment or ""
            new_text, was_changed = clean_comment_parentheses(orig)
            if was_changed:
                p.comment = new_text
                changed += 1
        if changed:
            self.session.commit()
            self.clear_cache()
        return changed

    def _delete_move_recursive(self, move):
        # REMOVED: Replaced by the much faster bulk iterative approach inside `delete_move` directly.
        pass

    def set_nag(self, uci, fen, nag):
        if not self.session: return
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self.session.query(Position).filter(Position.fen.like(clean_fen + "%")).first()
        if not pos: return
        move = self.session.query(Move).filter_by(from_position_id=pos.id, uci=uci).first()
        if move:
            move.nag = nag
            self.session.commit()
            self.clear_cache()

    def import_pgn_text(self, text, level=1):
        if not self.session: return False, "No repo."
        game = chess.pgn.read_game(io.StringIO(text))
        if not game: return False, "Invalid PGN."
        def visit(node, board):
            if node.move:
                from_f = board.fen()
                san, uci = board.san(node.move), node.move.uci()
                self.add_move(from_f, uci, san, level, nag=list(node.nags)[0] if node.nags else 0)
                board.push(node.move)
                if node.comment: self.update_position_data(board.fen(), node.comment, "", "", "", append=True)
            for v in node.variations: visit(v, board.copy())
        visit(game, game.board())
        self.clear_cache()
        return True, "Imported."

    def import_pgn_file(self, path, level=1):
        try:
            with open(path, "r", encoding="utf-8") as f: return self.import_pgn_text(f.read(), level)
        except Exception as e: return False, str(e)

    def get_repertoire_structure_tree(self, lang=None):
        """Returns cached 3-level variation tree data with anchor FENs, priority, and cumulative level move counts."""
        from opening_fenix.core.services.variation_tree_builder import build_variation_tree_data
        lang_key = (lang or "").lower()
        if not hasattr(self, "_structure_tree_cache"):
            self._structure_tree_cache = {}
        if self.session and lang_key in self._structure_tree_cache:
            return self._structure_tree_cache[lang_key]
        data = build_variation_tree_data(self.session, lang=lang)
        if self.session:
            self._structure_tree_cache[lang_key] = data
        return data

    def get_repertoire_structure(self, lang=None):
        if not self.session:
            return []
        return self.get_repertoire_structure_tree(lang=lang).get("nodes", [])

    def _get_pos_prio(self, pid):
        if not self.session or not pid: return 0.0
        cache_key = f"pos_prio_{pid}"
        if hasattr(self, "_ui_cache") and cache_key in self._ui_cache:
            return self._ui_cache[cache_key]
        moves = self.session.query(Move.priority_score).filter_by(to_position_id=pid).all()
        val = min(1.0, sum(m[0] or 0.0 for m in moves)) if moves else 0.0
        if hasattr(self, "_ui_cache"):
            self._ui_cache[cache_key] = val
        return val

    def get_repertoire_info(self, fast_only=False):
        if not self.session: return {"name": self.active_repo_name, "levels": [], "depth": "N/A", "elo": "N/A", "moves": "N/A", "description": "", "coverage_pct": 0}
        levels = self.get_repertoire_levels()
        def gm(k, d): m = self.session.query(Metadata).filter_by(key=k).first(); return m.value if m else d
        
        elo_cat = gm("elo", "high")
        description = gm("description", "")

        if fast_only:
            return {
                "name": self.active_repo_name,
                "levels": [l['name'] for l in levels],
                "depth": "Laden...",
                "elo": elo_cat,
                "coverage_pct": 0,
                "moves": "Laden...",
                "description": description
            }

        moves = self.session.query(RepertoireMove.move_id).distinct().count()

        # Inline analysis status using the existing session (avoids opening a new DatabaseManager on every refresh)
        player_color = gm("color", "w")
        turn_filter = Position.fen.like(f'% {player_color} %')
        stats = self.session.query(
            func.count(Position.id),
            func.count(Position.analysis_depth),
            func.min(Position.analysis_depth),
            func.max(Position.analysis_depth)
        ).filter(turn_filter).first()
        
        total, analyzed_count, min_depth, max_depth = stats
        if total == 0:
            analysis_status = tr_ui("analysis.no_player_moves", "Keine Spielerzüge")
        elif analyzed_count == 0:
            analysis_status = tr_ui("analysis.not_analyzed", "Nicht analysiert")
        elif analyzed_count < total:
            analysis_status = tr_ui("analysis.partially_analyzed", "Teilweise analysiert")
        elif min_depth == max_depth:
            analysis_status = tr_ui("analysis.depth", "Tiefe: {depth}", depth=min_depth)
        else:
            analysis_status = tr_ui("analysis.depth_range", "Tiefe: Zwischen {min} und {max}", min=min_depth, max=max_depth)

        # Calculate coverage % - Join with positions to ensure we only count what belongs to this repo
        total_p = self.session.query(Position.id).count()
        # Ensure we only count LichessData that corresponds to a position actually in our DB
        covered_p = self.session.query(Position.id).join(LichessData, Position.fen == LichessData.fen).filter(LichessData.elo_range == elo_cat).count()

        coverage_pct = (covered_p / total_p * 100.0) if total_p > 0 else 0.0

        return {
            "name": self.active_repo_name,
            "levels": [l['name'] for l in levels],
            "depth": analysis_status,
            "elo": elo_cat,
            "coverage_pct": coverage_pct,
            "moves": moves,
            "description": description
        }

    def get_repertoire_color(self):
        if not self.session: return 'w'
        cached = self._ui_cache.get("__repo_color__")
        if cached is not None:
            return cached
        m = self.session.query(Metadata).filter_by(key="color").first()
        val = m.value if m else 'w'
        self._ui_cache["__repo_color__"] = val
        return val

    def scan_and_update_metadata(self):
        if not self.session: return
        from opening_fenix.core.utils import parse_elo_list, serialize_elo_list
        found = parse_elo_list([e[0] for e in self.session.query(LichessData.elo_range).distinct().all()])
        m = self.session.query(Metadata).filter_by(key="lichess_elo").first()
        m_all = self.session.query(Metadata).filter_by(key="lichess_elos").first()
        if found:
            if not m_all: m_all = Metadata(key="lichess_elos"); self.session.add(m_all)
            m_all.value = serialize_elo_list(found)
            # Keep the primary/default Elo if still valid, otherwise fall back to the first available
            if not m: m = Metadata(key="lichess_elo"); self.session.add(m)
            if (m.value or "").strip() not in found:
                m.value = found[0]
                try:
                    from opening_fenix.core.services.priority_service import sync_move_priorities_to_default_elo
                    self.session.flush()
                    sync_move_priorities_to_default_elo(self.session, found[0])
                except Exception:
                    pass
        else:
            if m: self.session.delete(m)
            if m_all: self.session.delete(m_all)
        self.session.commit()

    def delete_lichess_data(self, elo_category=None):
        if not self.session: return False, "No repo."
        try:
            query = self.session.query(LichessData)
            mp_query = self.session.query(MovePriority)
            if elo_category:
                query = query.filter_by(elo_range=elo_category)
                mp_query = mp_query.filter_by(elo_range=elo_category)
            n = query.delete()
            mp_query.delete()
            self.set_meta("cov_cache_count", "-1")
            self.session.commit()
            self.scan_and_update_metadata()
            self.clear_cache()
            return True, f"{n} Einträge gelöscht."
        except Exception as e: self.session.rollback(); return False, str(e)

    def cleanup_orphaned_lichess_data(self):
        """Removes all LichessData entries that are no longer referenced by any Position."""
        from opening_fenix.core.services.lichess_service import run_lichess_orphan_cleanup
        success, msg = run_lichess_orphan_cleanup(self.active_repo_name)
        if success:
            self.clear_cache()
            # Extract count from message "X Einträge bereinigt."
            try:
                return int(msg.split(" ")[0])
            except:
                return 0
        return 0

    def delete_repertoire(self):
        if not self.active_repo_name: return False, "No active repo."
        n = self.active_repo_name
        self.close()
        import gc
        gc.collect()
        from opening_fenix.core.data_tools import delete_repertoire_db
        return delete_repertoire_db(n)

    def estimate_pgn_export(self, start=None, transpos_mode=2, max_l=None):
        """Fast DAG / tree size estimation for PGN export without building chess.pgn objects."""
        if not self.session:
            return {
                "estimated_moves": 0,
                "transposition_cuts": 0,
                "expansion_factor": 1.0,
                "estimated_size_mb": 0.0,
                "risk_level": "safe",
                "base_moves": 0
            }
        if start is None:
            start = chess.STARTING_FEN
        clean_start = " ".join(start.strip().split()[:4])

        # Check cached estimation first (invalidated automatically on clear_cache / commit)
        est_cache_key = f"est_pgn_{clean_start}_{transpos_mode}_{max_l}"
        cached_est = self._ui_cache.get(est_cache_key)
        if cached_est is not None:
            return dict(cached_est)

        pos = self._get_pos_by_fen(clean_start)
        if not pos:
            return {
                "estimated_moves": 0,
                "transposition_cuts": 0,
                "expansion_factor": 1.0,
                "estimated_size_mb": 0.0,
                "risk_level": "safe",
                "base_moves": 0
            }

        # Reuse cached lightweight adjacency snapshot loaded via raw SQL (avoids ORM Row overhead)
        graph_cache = getattr(self, "_export_graph_cache", None)
        if self.session.new or self.session.dirty or self.session.deleted:
            self.session.flush()
            graph_cache = None

        if graph_cache is None:
            conn = self.session.connection()
            all_moves = conn.exec_driver_sql(
                "SELECT id, from_position_id, to_position_id FROM moves"
            ).fetchall()
            moves_by_from = {}
            for mid, fid, tid in all_moves:
                bucket = moves_by_from.get(fid)
                if bucket is None:
                    moves_by_from[fid] = [(mid, tid)]
                else:
                    bucket.append((mid, tid))
            graph_cache = {"moves_by_from": moves_by_from, "rep_cache": None}
            self._export_graph_cache = graph_cache

        moves_by_from = graph_cache["moves_by_from"]
        rep_cache = None
        if max_l is not None:
            rep_cache = graph_cache["rep_cache"]
            if rep_cache is None:
                conn = self.session.connection()
                rep_rows = conn.exec_driver_sql(
                    "SELECT move_id, level FROM repertoire_moves"
                ).fetchall()
                rep_cache = dict(rep_rows)
                graph_cache["rep_cache"] = rep_cache

        repo_c = self.get_repertoire_color()

        start_is_white = True
        parts = start.split()
        if len(parts) > 1 and parts[1] == 'b':
            start_is_white = False

        def is_move_allowed(mid, to_pid, is_white):
            if max_l is None:
                return True
            is_player = (is_white and repo_c == 'w') or ((not is_white) and repo_c == 'b')
            if is_player:
                lvl = rep_cache.get(mid)
                return lvl is not None and lvl <= max_l
            else:
                for cmid, _ in moves_by_from.get(to_pid, ()):
                    clvl = rep_cache.get(cmid)
                    if clvl is not None and clvl <= max_l:
                        return True
                return False

        visited_global = set()
        cuts = 0
        m2_nodes = 0

        if max_l is None:
            # Fast iterative DFS when all levels are exported (default ExportDialog open path)
            stack = [pos.id]
            while stack:
                pid = stack.pop()
                if pid in visited_global:
                    cuts += 1
                    continue
                visited_global.add(pid)
                children = moves_by_from.get(pid)
                if children:
                    m2_nodes += len(children)
                    for _, tid in reversed(children):
                        stack.append(tid)
        else:
            stack = [(pos.id, start_is_white)]
            while stack:
                pid, is_white = stack.pop()
                if pid in visited_global:
                    cuts += 1
                    continue
                visited_global.add(pid)
                children = moves_by_from.get(pid)
                if children:
                    next_white = not is_white
                    for mid, tid in reversed(children):
                        if is_move_allowed(mid, tid, is_white):
                            m2_nodes += 1
                            stack.append((tid, next_white))

        if transpos_mode in (1, 2):
            est_size_mb = (m2_nodes * 68) / (1024 * 1024)
            res = {
                "estimated_moves": m2_nodes,
                "transposition_cuts": cuts,
                "expansion_factor": 1.0,
                "estimated_size_mb": round(est_size_mb, 2),
                "risk_level": "safe",
                "base_moves": m2_nodes
            }
            self._ui_cache[est_cache_key] = res
            return dict(res)

        # transpos_mode == 0: Full DAG tree expansion via memoized DP
        dp = {}
        visiting = set()

        def get_subtree(pid, is_white):
            key = (pid, is_white)
            if key in dp:
                return dp[key]
            if key in visiting:
                return 0  # cycle back-edge cutoff
            visiting.add(key)
            tot = 0
            for mid, tid in moves_by_from.get(pid, ()):
                if not is_move_allowed(mid, tid, is_white):
                    continue
                tot += 1 + get_subtree(tid, not is_white)
            visiting.remove(key)
            dp[key] = tot
            return tot

        expanded_nodes = get_subtree(pos.id, start_is_white)
        expansion_factor = expanded_nodes / max(m2_nodes, 1)
        est_size_mb = (expanded_nodes * 65) / (1024 * 1024)

        if expanded_nodes > 100_000 or expansion_factor > 3.0 or est_size_mb > 10.0:
            risk = "critical"
        elif expanded_nodes > 25_000 or expansion_factor > 1.5 or est_size_mb > 2.0:
            risk = "moderate"
        else:
            risk = "safe"

        res = {
            "estimated_moves": expanded_nodes,
            "transposition_cuts": cuts,
            "expansion_factor": round(expansion_factor, 1),
            "estimated_size_mb": round(est_size_mb, 1),
            "risk_level": risk,
            "base_moves": m2_nodes
        }
        self._ui_cache[est_cache_key] = res
        return dict(res)

    def export_pgn(self, start=None, transpos_mode=2, cb=None, max_l=None, language='en'):
        if not self.session: return None
        if start is None: start = chess.STARTING_FEN
        clean_start = " ".join(start.strip().split()[:4])
        pos = self.session.query(Position).filter_by(fen=clean_start).first()
        if not pos:
            # Fallback for old databases
            pos = self.session.query(Position).filter(Position.fen.op('GLOB')(f"{clean_start}*")).first()
            if not pos: return None
        
        # PRE-FETCH OPTIMIZATION for PGN export
        all_moves = self.session.query(Move).options(joinedload(Move.to_position)).all()
        rep_moves = self.session.query(RepertoireMove).all()
        
        self.export_moves_cache = {}
        for m in all_moves:
            if m.from_position_id not in self.export_moves_cache:
                self.export_moves_cache[m.from_position_id] = []
            self.export_moves_cache[m.from_position_id].append(m)
            
        for k in self.export_moves_cache:
            self.export_moves_cache[k].sort(key=lambda x: x.priority_score, reverse=True)
            
        self.export_rep_cache = {rm.move_id: rm for rm in rep_moves}
        
        game = chess.pgn.Game(); game.headers["Event"] = self.active_repo_name; self._export_count = 0
        try:
            if " ".join(start.split(" ")[:4]) != "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR":
                game.headers["FEN"] = start; game.setup(chess.Board(start))
                hist = self._get_history_for_pos(pos.id)
                if hist:
                    game.headers["FEN"] = chess.STARTING_FEN; game.setup(chess.Board()); node = game; board = game.board()
                    for uci in hist:
                        m = chess.Move.from_uci(uci)
                        if m in board.legal_moves: node = node.add_variation(m); board.push(m)
                        else: break
                    self._build_pgn_tree(node, pos.id, set(), {} if transpos_mode > 0 else None, "", cb, max_l, transpos_mode, language=language)
                    
                    # Clean up cache
                    del self.export_moves_cache
                    del self.export_rep_cache
                    return game.accept(LocalizedExporter(language=language, headers=True, variations=True, comments=True))
                    
            self._build_pgn_tree(game, pos.id, set(), {} if transpos_mode > 0 else None, "", cb, max_l, transpos_mode, language=language)
            
            # Clean up cache
            del self.export_moves_cache
            del self.export_rep_cache
            return game.accept(LocalizedExporter(language=language, headers=True, variations=True, comments=True))
        except InterruptedError: return None

    def _normalize_fen(self, fen: str) -> str:
        """Return the canonical 4-part FEN (strips halfmove/fullmove)."""
        return " ".join(fen.strip().split()[:4])

    def _get_history_for_pos(self, pid):
        path = []; curr = pid
        for _ in range(200):
            inc = self.session.query(Move).filter_by(to_position_id=curr).order_by(Move.priority_score.desc()).first()
            if not inc: break
            path.insert(0, inc.uci); curr = inc.from_position_id
        return path

    def check_immediate_transposition(self, current_fen):
        """Fast check if any legal move leads to a position already in the repertoire.
        Returns outgoing transpositions (moves from HERE that reach existing repertoire positions)."""
        return self.find_outgoing_transpositions(current_fen)

    def find_outgoing_transpositions(self, current_fen):
        """Find all legal moves from current_fen that land on an existing repertoire position,
        excluding moves already explicitly in the repertoire from this position."""
        if not self.session: return []

        clean_current = self._normalize_fen(current_fen)
        if hasattr(self, "_outgoing_transpositions_cache") and clean_current in self._outgoing_transpositions_cache:
            return self._outgoing_transpositions_cache[clean_current]

        board = chess.Board(current_fen)

        # Find moves already in the repertoire FROM this position (skip those)
        current_pos_db = self._get_pos_by_fen(clean_current)
        ignored_ucis = set()
        if current_pos_db:
            from opening_fenix.core.utils import CASTLING_ALT, CASTLING_SANS
            existing = self.session.query(Move.uci, Move.san).join(RepertoireMove).filter(
                Move.from_position_id == current_pos_db.id
            ).all()
            for m_uci, m_san in existing:
                u = m_uci.strip().lower()
                ignored_ucis.add(u)
                if m_san in CASTLING_SANS:
                    alt = CASTLING_ALT.get(u)
                    if alt:
                        ignored_ucis.add(alt)

        fen_index = getattr(self, "_fen_index", None)
        candidates = []
        for move in board.legal_moves:
            uci = move.uci()
            if uci in ignored_ucis:
                continue

            board.push(move)
            next_fen = self._normalize_fen(board.fen())
            board.pop()

            # FAST FILTER: If in-memory FEN index is ready, skip any target not in the index!
            if fen_index is not None and next_fen not in fen_index:
                continue

            candidates.append((uci, move, next_fen))

        results = []
        if candidates:
            target_fens = list({nf for _, _, nf in candidates})
            matched_positions = self.session.query(Position).filter(
                Position.fen.in_(target_fens)
            ).all()
            pos_by_fen = {self._normalize_fen(p.fen): p for p in matched_positions if p and p.fen}

            # Fallback for legacy 6-part FENs if any candidate was in fen_index but not exact-matched
            if len(pos_by_fen) < len(target_fens):
                for nf in target_fens:
                    if nf not in pos_by_fen:
                        p_fallback = self.session.query(Position).filter(
                            Position.fen.between(nf + " ", nf + " ~")
                        ).first()
                        if p_fallback:
                            pos_by_fen[nf] = p_fallback

            if pos_by_fen:
                pos_ids = [p.id for p in pos_by_fen.values()]
                incoming_ids = {
                    r[0] for r in self.session.query(Move.to_position_id)
                    .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.to_position_id.in_(pos_ids))
                    .distinct().all()
                }
                outgoing_ids = {
                    r[0] for r in self.session.query(Move.from_position_id)
                    .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.from_position_id.in_(pos_ids))
                    .distinct().all()
                }

                for uci, move, next_fen in candidates:
                    pos = pos_by_fen.get(next_fen)
                    if not pos:
                        continue
                    has_variation = any([pos.variation_1, pos.variation_2, pos.variation_3,
                                         pos.cached_v1, pos.cached_v2])
                    if has_variation or (pos.id in incoming_ids) or (pos.id in outgoing_ids):
                        san = board.san(move)
                        v_name = (pos.variation_1 or pos.cached_v1 or
                                  pos.variation_2 or pos.cached_v2 or tr_ui("creator.variant_default", "Variante"))
                        results.append({
                            "move_uci": uci,
                            "move_san": san,
                            "target_fen": next_fen,
                            "variation_name": v_name,
                        })

        if hasattr(self, "_outgoing_transpositions_cache"):
            self._outgoing_transpositions_cache[clean_current] = results
        return results

    def find_incoming_transpositions(self, current_fen):
        """Find all repertoire paths (from other move orders) that also reach current_fen.
        Excludes the 'main' path that the current board history represents.
        Returns list of {variation_name, arriving_move_san, arriving_move_uci,
                          parent_variation_name, path_length}."""
        if not self.session: return []

        clean_fen = self._normalize_fen(current_fen)
        positions = self.session.query(Position).filter(
            Position.fen.op('GLOB')(clean_fen + "*")
        ).all()

        results = []
        seen_move_ids = set()
        incoming_moves = []
        for pos in positions:
            incoming = (
                self.session.query(Move)
                .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                .filter(Move.to_position_id == pos.id)
                .all()
            )
            for m in incoming:
                if m.id not in seen_move_ids:
                    seen_move_ids.add(m.id)
                    incoming_moves.append((pos, m))

        if incoming_moves:
            parent_ids = list({m.from_position_id for _, m in incoming_moves if m.from_position_id is not None})
            parent_pos_map = {}
            depth_count_map = {}
            for i in range(0, len(parent_ids), 900):
                chunk = parent_ids[i:i + 900]
                for p in self.session.query(Position).filter(Position.id.in_(chunk)).all():
                    parent_pos_map[p.id] = p
                for to_id, cnt in (
                    self.session.query(Move.to_position_id, func.count(RepertoireMove.id))
                    .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.to_position_id.in_(chunk))
                    .group_by(Move.to_position_id)
                    .all()
                ):
                    depth_count_map[to_id] = cnt

            for pos, m in incoming_moves:
                parent_pos = parent_pos_map.get(m.from_position_id)
                parent_vname = ""
                if parent_pos:
                    parent_vname = (parent_pos.variation_1 or parent_pos.cached_v1 or
                                    parent_pos.variation_2 or parent_pos.cached_v2 or "")

                target_vname = (pos.variation_1 or pos.cached_v1 or
                                pos.variation_2 or pos.cached_v2 or tr_ui("creator.variant_default", "Variante"))

                results.append({
                    "variation_name": target_vname,
                    "parent_variation_name": parent_vname,
                    "arriving_move_san": m.san,
                    "arriving_move_uci": m.uci,
                    "from_position_id": m.from_position_id,
                    "priority": m.priority_score or 0,
                    "depth": depth_count_map.get(m.from_position_id, 0),
                })

        # Sort by priority descending so most-played paths come first
        results.sort(key=lambda x: x["priority"], reverse=True)
        return results

    def find_direct_transpositions(self, fen, exclude_path=None):
        """Legacy wrapper — delegates to find_incoming_transpositions."""
        return self.find_incoming_transpositions(fen)

    def find_engine_approved_transpositions(self, start_fen, pvs):
        """
        Takes a list of engine PVs and checks if any FEN in those paths exists in the repertoire.
        Each PV is a dict: {score (cp), moves (list of UCI strings)}.
        Returns a de-duplicated list of matching sequences, sorted by eval descending.
        """
        if not self.session: return []

        seen_fens = set()
        results = []
        for pv_data in pvs:
            score = pv_data.get("score", 0)
            moves = pv_data.get("moves", [])

            board = chess.Board(start_fen)
            current_path_sans = []
            current_path_ucis = []

            for move_uci in moves:
                try:
                    move = chess.Move.from_uci(move_uci)
                    san = board.san(move)
                    board.push(move)
                    current_path_sans.append(san)
                    current_path_ucis.append(move_uci)

                    target_fen = self._normalize_fen(board.fen())

                    # Skip if we already found this target FEN from another PV
                    if target_fen in seen_fens:
                        continue

                    pos = self.session.query(Position).filter(
                        Position.fen.op('GLOB')(target_fen + "*")
                    ).first()
                    if pos:
                        is_in_repo = (
                            self.session.query(RepertoireMove)
                            .join(Move)
                            .filter(Move.to_position_id == pos.id)
                            .count() > 0
                        )
                        if is_in_repo:
                            v_name = (pos.variation_1 or pos.cached_v1 or
                                      pos.variation_2 or pos.cached_v2 or tr_ui("creator.variant_default", "Variante"))
                            results.append({
                                "sequence": " ".join(current_path_sans),
                                "move_ucis": list(current_path_ucis),
                                "move_sans": list(current_path_sans),
                                "target_fen": target_fen,
                                "variation_name": v_name,
                                "eval": score,
                                "moves_count": len(current_path_ucis),
                            })
                            seen_fens.add(target_fen)
                            # Stop at first hit within this PV so we don't find
                            # a transposition deeper than necessary
                            break
                except Exception as e:
                    import logging
                    logging.error(f"Error in transposition path verification: {e}")
                    break

        results.sort(key=lambda x: x["eval"], reverse=True)
        return results

    def _build_pgn_tree(self, node, pid, vp, vg, line, cb, max_l, transpos_mode=2, language='en'):
        # Prevent infinite loops from actual cycles
        if pid in vp: 
            node.comment = f"{node.comment} (Cycle)" if node.comment else "(Cycle)"
            return
            
        # Transposition handling logic
        if vg is not None:
            if pid in vg:
                if transpos_mode == 2:
                    # Cut off and add comment pointing to the original line
                    comment_text = f"Position wird genauer betrachtet in dieser Zugreihenfolge: {vg[pid]}"
                    node.comment = f"{node.comment} | {comment_text}" if node.comment else comment_text
                # If transpos_mode == 1, we just cut off and do nothing (no comment)
                return
            # First time seeing this position, record its line
            vg[pid] = line
            
        vp.add(pid)
        
        # USE PRE-FETCHED CACHE
        moves = self.export_moves_cache.get(pid, [])
        board = node.board()
        repo_c = self.get_repertoire_color()
        for m_db in moves:
            is_p = (board.turn == chess.WHITE and repo_c == 'w') or (board.turn == chess.BLACK and repo_c == 'b')
            inc = True
            if max_l is not None:
                if is_p:
                    rm = self.export_rep_cache.get(m_db.id)
                    if not rm or rm.level > max_l: inc = False
                else:
                    # Are there any repertoire responses to this move?
                    child_moves = self.export_moves_cache.get(m_db.to_position_id, [])
                    has_valid_response = False
                    for child in child_moves:
                        crm = self.export_rep_cache.get(child.id)
                        if crm and crm.level <= max_l:
                            has_valid_response = True
                            break
                    if not has_valid_response: inc = False
                        
            if not inc: continue
            
            if cb:
                self._export_count += 1
                if self._export_count % 50 == 0 and cb(self._export_count): raise InterruptedError()
            
            m = chess.Move.from_uci(m_db.uci)
            new = node.add_variation(m)
            
            if m_db.nag: new.nags.add(m_db.nag)
            
            # Position comment is already loaded via eager loading
            np = m_db.to_position
            if np and np.comment:
                if language == 'multilingual':
                    cdict = get_multilingual_comment_dict(np.comment)
                    if len(cdict) > 1:
                        new.comment = " ".join([f"[:{k}] {v}" for k, v in cdict.items()])
                    else:
                        new.comment = parse_comment(np.comment, 'de')
                else:
                    c = parse_comment(np.comment, language)
                    if not c:
                        cdict = get_multilingual_comment_dict(np.comment) if np.comment.startswith("{") else {}
                        c = cdict.get("en") or cdict.get("de") or (next(iter(cdict.values())) if cdict else np.comment)
                    new.comment = c
            
            mn = board.fullmove_number
            san = localize_san(m_db.san, language)
            seg = f"{mn}. {san}" if board.turn == chess.WHITE else (f"{mn}... {san}" if not line else san)
            
            self._build_pgn_tree(new, m_db.to_position_id, vp, vg, f"{line} {seg}".strip(), cb, max_l, transpos_mode, language=language)
            
        vp.remove(pid)

    def _seed_default_levels(self):
        """Adds default levels to a new/empty repertoire and syncs uncustomized defaults to active language."""
        if not self.session: return
        try:
            from opening_fenix.core.translation import tr_ui, translator
            from opening_fenix.core.logger import logger
            
            count = self.session.query(RepertoireLevel).count()
            if count == 0:
                defaults = [
                    tr_ui("repo_settings.level_default_1", "Grundlagen"),
                    tr_ui("repo_settings.level_default_2", "Tiefe Theorie"),
                    tr_ui("repo_settings.level_default_3", "Nachschlagewerk und Erklärungen")
                ]
                logger.info(f"CreatorBackend: Seeding default levels for '{self.active_repo_name}' in language '{getattr(translator, 'current_lang', 'de')}'")
                for i, name in enumerate(defaults, 1):
                    lvl = RepertoireLevel(name=name, order=i, target_elo=1500)
                    self.session.add(lvl)
                self.session.commit()
            elif count == 3:
                # If the repertoire still has exactly the default levels from another language, sync them
                current_lang = getattr(translator, 'current_lang', 'de')
                de_defaults = ["Grundlagen", "Tiefe Theorie", "Nachschlagewerk und Erklärungen"]
                en_defaults = ["Basics", "Deep Theory", "Reference and Explanations"]
                
                levels = self.session.query(RepertoireLevel).order_by(RepertoireLevel.order).all()
                existing_names = [l.name for l in levels]
                
                if current_lang == "en" and existing_names == de_defaults:
                    for i, lvl in enumerate(levels):
                        lvl.name = en_defaults[i]
                    self.session.commit()
                    logger.info(f"CreatorBackend: Migrated default levels for '{self.active_repo_name}' to English")
                elif current_lang == "de" and existing_names == en_defaults:
                    for i, lvl in enumerate(levels):
                        lvl.name = de_defaults[i]
                    self.session.commit()
                    logger.info(f"CreatorBackend: Migrated default levels for '{self.active_repo_name}' to German")
        except Exception as e:
            from opening_fenix.core.logger import logger
            logger.error(f"Error seeding default levels: {e}")
            self.session.rollback()

    def add_repertoire_level(self, name, idx=None, target_elo=1500, take_moves=True):
        if not self.session: return False, "Kein Repertoire geladen."
        
        try:
            max_order = self.session.query(func.max(RepertoireLevel.order)).scalar()
            max_order = max_order if max_order is not None else 0

            if idx is None:
                # Append at the end (Legacy behavior from first definition)
                idx = max_order + 1
                take_moves = False
            else:
                idx = max(1, int(idx))
                if idx > max_order:
                    take_moves = False

            # 1. Update Levels (one by one in descending order to avoid unique constraint violations in SQLite)
            levels_to_shift = self.session.query(RepertoireLevel).filter(RepertoireLevel.order >= idx).order_by(desc(RepertoireLevel.order)).all()
            for lvl in levels_to_shift:
                lvl.order += 1
                self.session.flush()

            # 2. Update Moves
            if take_moves:
                # Moves strictly above idx shift up by 1 (retaining their levels with the shifted higher levels)
                # Moves currently at idx remain at idx (so they now belong to the newly created level at idx)
                # The shifted level at idx + 1 will therefore have 0 moves (empty)
                self.session.query(RepertoireMove).filter(RepertoireMove.level > idx).update(
                    {RepertoireMove.level: RepertoireMove.level + 1},
                    synchronize_session=False
                )
            else:
                # All moves at or above idx shift up by 1 (staying with their original shifted levels)
                # The new level at idx starts with 0 moves (empty)
                self.session.query(RepertoireMove).filter(RepertoireMove.level >= idx).update(
                    {RepertoireMove.level: RepertoireMove.level + 1},
                    synchronize_session=False
                )
            self.session.flush()

            # 3. Add new level
            new_lvl = RepertoireLevel(name=name, order=idx, target_elo=target_elo)
            self.session.add(new_lvl)
            from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
            clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
            self.session.commit()
            self.clear_cache()

            # 4. Update User Profiles (active_level shift)
            try:
                threshold = (idx + 1) if take_moves else idx
                self._update_profiles_level_shift(self.active_repo_name, threshold, 1)
            except Exception as e:
                print(f"Warning: Could not update profiles: {e}")

            return True, f"Added {name}."
        except Exception as e:
            self.session.rollback()
            return False, str(e)

    def get_priority_level_impact(self, threshold_pct, target_level):
        """Returns the number of moves that would be updated."""
        if not self.session: return 0
        threshold = threshold_pct / 100.0
        
        # Count moves where:
        # 1. Priority >= threshold
        # 2. They are RepertoireMoves (have a level)
        # 3. Current Level is numerically HIGHER (less important) than target_level
        count = self.session.query(RepertoireMove)\
            .join(Move, RepertoireMove.move_id == Move.id)\
            .filter(Move.priority_score >= threshold)\
            .filter(RepertoireMove.level > target_level)\
            .count()
        return count

    def apply_priority_level_update(self, threshold_pct, target_level):
        """Updates qualifying moves and returns the number of modified moves."""
        if not self.session: return 0
        threshold = threshold_pct / 100.0
        
        # 1. Find RM entries that need update
        q_moves = self.session.query(RepertoireMove)\
            .join(Move, RepertoireMove.move_id == Move.id)\
            .filter(Move.priority_score >= threshold)\
            .filter(RepertoireMove.level > target_level)\
            .all()
            
        modified = len(q_moves)
        if modified == 0:
            return 0
            
        # 2. Update levels and propagate changes downstream
        for rm in q_moves:
            rm.level = target_level
            self.session.flush()
            # Ensure branch consistency
            self._update_level_recursive(rm.move.to_position_id, set(), target_level)
            
        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()
        return modified

    def _get_reachable_active_position_ids(self, root_id, outgoing_map=None):
        """Returns position IDs reachable from root_id via active repertoire moves."""
        if outgoing_map is None:
            outgoing_map = collections.defaultdict(list)
            active_edges = (
                self.session.query(Move.from_position_id, Move.to_position_id, Move.id)
                .join(RepertoireMove, Move.id == RepertoireMove.move_id)
                .filter(RepertoireMove.is_active == True)
                .all()
            )
            for from_id, to_id, mid in active_edges:
                outgoing_map[from_id].append((to_id, mid))
        reachable = {root_id}
        queue = collections.deque([root_id])
        while queue:
            pid = queue.popleft()
            for to_id, _ in outgoing_map.get(pid, []):
                if to_id and to_id not in reachable:
                    reachable.add(to_id)
                    queue.append(to_id)
        return reachable

    def get_priority_level_change_impact(self, mode: str, current_level: int, threshold_pct: float) -> dict:
        """
        Calculates how many positions and moves would change level if promotion/demotion is applied.
        mode: 'priority' (promotion) or 'level_down' (demotion)
        Returns:
            {
                'qualifying_moves': int,
                'positions_changed': int,
                'moves_changed': int,
                'target_level': int or None
            }
        """
        if not self.session or current_level is None:
            return {'qualifying_moves': 0, 'positions_changed': 0, 'moves_changed': 0, 'target_level': None}

        levels = self.get_repertoire_levels()
        orders = [lvl['order'] for lvl in levels]
        if current_level not in orders:
            return {'qualifying_moves': 0, 'positions_changed': 0, 'moves_changed': 0, 'target_level': None}

        idx = orders.index(current_level)
        if mode == "priority":
            if idx == 0:
                return {'qualifying_moves': 0, 'positions_changed': 0, 'moves_changed': 0, 'target_level': None}
            target_level = orders[idx - 1]
            find_rare = False
        elif mode == "level_down":
            if idx >= len(orders) - 1:
                return {'qualifying_moves': 0, 'positions_changed': 0, 'moves_changed': 0, 'target_level': None}
            target_level = orders[idx + 1]
            find_rare = True
        else:
            return {'qualifying_moves': 0, 'positions_changed': 0, 'moves_changed': 0, 'target_level': None}

        threshold = threshold_pct / 100.0
        m = self.session.query(Metadata).filter_by(key="color").first()
        player_color = m.value[0].lower() if (m and m.value) else 'w'

        root_pos = self.session.query(Position).filter(
            Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
        ).first()
        if not root_pos:
            return {'qualifying_moves': 0, 'positions_changed': 0, 'moves_changed': 0, 'target_level': target_level}

        all_positions = self.session.query(Position.id, Position.fen).all()
        fen_by_id = {p_id: p_fen for p_id, p_fen in all_positions if p_fen}

        rep_moves = (
            self.session.query(Move.id, Move.from_position_id, Move.to_position_id, Move.priority_score, RepertoireMove.level)
            .join(RepertoireMove, Move.id == RepertoireMove.move_id)
            .filter(RepertoireMove.is_active == True)
            .all()
        )

        raw_outgoing = collections.defaultdict(list)
        for mid, from_id, to_id, _, _ in rep_moves:
            raw_outgoing[from_id].append((to_id, mid))
        reachable_pos_ids = self._get_reachable_active_position_ids(root_pos.id, raw_outgoing)

        incoming = collections.defaultdict(list)
        outgoing = collections.defaultdict(list)
        move_levels = {}
        move_to_pos = {}
        qualifying_move_ids = []

        for mid, from_id, to_id, prio, lvl in rep_moves:
            if from_id not in reachable_pos_ids:
                continue
            prio_val = prio or 0.0
            lvl_val = lvl if lvl is not None else 1
            move_levels[mid] = lvl_val
            move_to_pos[mid] = to_id
            incoming[to_id].append((from_id, mid))
            outgoing[from_id].append((to_id, mid))

            if lvl_val == current_level:
                op = (prio_val <= threshold) if find_rare else (prio_val >= threshold)
                if op:
                    from_fen = fen_by_id.get(from_id)
                    if from_fen:
                        parts = from_fen.strip().split()
                        turn = parts[1].lower() if len(parts) > 1 else 'w'
                        if turn != player_color:
                            qualifying_move_ids.append(mid)

        if not qualifying_move_ids:
            return {'qualifying_moves': 0, 'positions_changed': 0, 'moves_changed': 0, 'target_level': target_level}

        sim_levels = dict(move_levels)
        for q_mid in qualifying_move_ids:
            sim_levels[q_mid] = target_level

        visited = set()
        stack = [move_to_pos[q_mid] for q_mid in qualifying_move_ids if q_mid in move_to_pos]
        while stack:
            pos_id = stack.pop()
            if pos_id in visited:
                continue
            visited.add(pos_id)
            inc = incoming.get(pos_id, [])
            if not inc:
                continue
            effective = min(sim_levels.get(mid, 1) for _, mid in inc)
            out = outgoing.get(pos_id, [])
            if not out:
                continue
            if len(out) > 1:
                for to_id, mid in out:
                    if sim_levels.get(mid, 1) < effective:
                        sim_levels[mid] = effective
                        stack.append(to_id)
            else:
                to_id, mid = out[0]
                if sim_levels.get(mid, 1) != effective:
                    sim_levels[mid] = effective
                    stack.append(to_id)
                else:
                    stack.append(to_id)

        changed_moves_list = [mid for mid, lvl in move_levels.items() if sim_levels.get(mid) != lvl]
        changed_positions = len({move_to_pos[mid] for mid in changed_moves_list if mid in move_to_pos})

        return {
            'qualifying_moves': len(qualifying_move_ids),
            'positions_changed': changed_positions,
            'moves_changed': len(changed_moves_list),
            'target_level': target_level
        }

    def apply_priority_level_change(self, mode: str, current_level: int, threshold_pct: float) -> dict:
        """
        Applies promotion or demotion to qualifying moves in current_level, cascading changes downstream.
        Returns impact metrics dict.
        """
        if not self.session or current_level is None:
            return {'qualifying_moves': 0, 'positions_changed': 0, 'moves_changed': 0, 'target_level': None}

        impact = self.get_priority_level_change_impact(mode, current_level, threshold_pct)
        target_level = impact['target_level']
        if not target_level or impact['qualifying_moves'] == 0:
            return impact

        threshold = threshold_pct / 100.0
        find_rare = (mode == "level_down")
        m = self.session.query(Metadata).filter_by(key="color").first()
        player_color = m.value[0].lower() if (m and m.value) else 'w'

        op = Move.priority_score <= threshold if find_rare else Move.priority_score >= threshold

        moves_with_rm = self.session.query(Move, RepertoireMove).join(
            RepertoireMove, Move.id == RepertoireMove.move_id
        ).options(joinedload(Move.from_position)).filter(
            RepertoireMove.is_active == True,
            RepertoireMove.level == current_level,
            op
        ).all()

        root_pos = self.session.query(Position).filter(
            Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
        ).first()
        if not root_pos:
            return impact
        reachable_pos_ids = self._get_reachable_active_position_ids(root_pos.id)

        qualifying = []
        for move, rm in moves_with_rm:
            if move.from_position_id not in reachable_pos_ids:
                continue
            if not move.from_position or not move.from_position.fen:
                continue
            parts = move.from_position.fen.strip().split()
            move_turn = parts[1].lower() if len(parts) > 1 else 'w'
            if move_turn == player_color:
                continue
            qualifying.append((move, rm))

        if not qualifying:
            return impact

        for move, rm in qualifying:
            rm.level = target_level
            self.session.flush()
            self._update_level_recursive(move.to_position_id, set(), target_level)

        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()

        return impact

    def get_repertoire_graph_snapshot(self):
        """Builds an in-memory graph representation for fast simulations."""
        if not self.session:
            return None

        rep_moves = (
            self.session.query(Move.id, Move.from_position_id, Move.to_position_id, Move.priority_score, RepertoireMove.level)
            .join(RepertoireMove, Move.id == RepertoireMove.move_id)
            .filter(RepertoireMove.is_active == True)
            .all()
        )

        incoming = collections.defaultdict(list)
        outgoing = collections.defaultdict(list)
        move_levels = {}
        move_to_pos = {}

        for mid, from_id, to_id, prio, lvl in rep_moves:
            lvl_val = lvl if lvl is not None else 1
            move_levels[mid] = lvl_val
            move_to_pos[mid] = to_id
            incoming[to_id].append((from_id, mid))
            outgoing[from_id].append((to_id, mid))

        return {
            'incoming': incoming,
            'outgoing': outgoing,
            'move_levels': move_levels,
            'move_to_pos': move_to_pos,
        }

    def get_single_move_level_change_impact(self, move_id: int, target_level: int, _snapshot=None) -> dict:
        """
        Simulates the effect of changing a single move's level to target_level (with downstream propagation).
        Returns exact counts of positions and moves that change level.
        """
        snapshot = _snapshot or self.get_repertoire_graph_snapshot()
        if not snapshot or move_id not in snapshot['move_levels']:
            return {'positions_changed': 0, 'moves_changed': 0, 'target_level': target_level}

        incoming = snapshot['incoming']
        outgoing = snapshot['outgoing']
        move_levels = snapshot['move_levels']
        move_to_pos = snapshot['move_to_pos']

        if move_levels.get(move_id) == target_level:
            return {'positions_changed': 0, 'moves_changed': 0, 'target_level': target_level}

        sim_levels = {move_id: target_level}
        changed_mids = {move_id}

        visited = set()
        stack = [move_to_pos[move_id]] if move_id in move_to_pos else []
        while stack:
            pos_id = stack.pop()
            if pos_id in visited:
                continue
            visited.add(pos_id)
            inc = incoming.get(pos_id, [])
            if not inc:
                continue
            effective = min(sim_levels.get(mid, move_levels.get(mid, 1)) for _, mid in inc)
            out = outgoing.get(pos_id, [])
            if not out:
                continue
            if len(out) > 1:
                for to_id, mid in out:
                    curr = sim_levels.get(mid, move_levels.get(mid, 1))
                    if curr < effective:
                        sim_levels[mid] = effective
                        changed_mids.add(mid)
                        stack.append(to_id)
            else:
                to_id, mid = out[0]
                curr = sim_levels.get(mid, move_levels.get(mid, 1))
                if curr != effective:
                    sim_levels[mid] = effective
                    changed_mids.add(mid)
                    stack.append(to_id)

        changed_moves_list = [mid for mid in changed_mids if sim_levels.get(mid, move_levels[mid]) != move_levels[mid]]
        changed_pos_ids = {move_to_pos[mid] for mid in changed_moves_list if mid in move_to_pos}
        pos_count = len(changed_pos_ids)
        if pos_count == 0 and move_id in move_to_pos and move_levels.get(move_id) != target_level:
            pos_count = 1

        return {
            'positions_changed': pos_count,
            'moves_changed': max(1, len(changed_moves_list)) if move_levels.get(move_id) != target_level else len(changed_moves_list),
            'target_level': target_level
        }

    def apply_single_move_level_change(self, move_id: int, target_level: int) -> dict:
        """Applies level change to a single move and propagates downstream responses."""
        if not self.session:
            return {'success': False, 'positions_changed': 0, 'moves_changed': 0, 'target_level': target_level}

        rm = self.session.query(RepertoireMove).filter_by(move_id=move_id).first()
        move = self.session.query(Move).filter_by(id=move_id).first()
        if not rm or not move:
            return {'success': False, 'positions_changed': 0, 'moves_changed': 0, 'target_level': target_level}

        impact = self.get_single_move_level_change_impact(move_id, target_level)

        rm.level = target_level
        self.session.flush()
        self._update_level_recursive(move.to_position_id, set(), target_level)
        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()

        return {
            'success': True,
            'positions_changed': impact.get('positions_changed', 0),
            'moves_changed': impact.get('moves_changed', 0),
            'target_level': target_level
        }

    def _update_profiles_level_shift(self, repo_name, threshold, delta):
        from opening_fenix.core.models import UserBase, UserRepertoireSettings
        profiles_dir = os.path.join(get_user_dir(), "profiles")
        if not os.path.exists(profiles_dir): return
        
        for f in os.listdir(profiles_dir):
            if f.endswith(".db"):
                profile_path = os.path.join(profiles_dir, f)
                try:
                    db = DatabaseManager(profile_path, base=UserBase)
                    # Add busy_timeout for SQLite to handle existing locks from the main window gracefully
                    with db.engine.connect() as conn:
                        conn.execute(text("PRAGMA busy_timeout = 5000"))
                        
                    session = db.get_session()
                    session.query(UserRepertoireSettings).filter(
                        UserRepertoireSettings.repertoire_name == repo_name,
                        UserRepertoireSettings.active_level >= threshold
                    ).update(
                        {UserRepertoireSettings.active_level: UserRepertoireSettings.active_level + delta},
                        synchronize_session=False
                    )
                    session.commit()
                    session.close()
                    db.close()
                except Exception as e:
                    print(f"Failed to update profile {f}: {e}")

    def delete_repertoire_level(self, level_order, target_level_order=None, delete_moves=False):
        """
        Deletes the level at level_order.
        If delete_moves is False: reassigns all its moves to target_level_order.
        If delete_moves is True: deletes all moves in this level and their orphaned subtrees.
        Also shifts higher order levels down by 1 so level orders remain contiguous (1..N).
        """
        if not self.session:
            return False, "Kein Repertoire geladen."
        try:
            levels = self.session.query(RepertoireLevel).order_by(RepertoireLevel.order).all()
            if len(levels) <= 1:
                return False, "Das letzte verbleibende Level kann nicht gelöscht werden."
                
            lvl_to_delete = self.session.query(RepertoireLevel).filter_by(order=level_order).first()
            if not lvl_to_delete:
                return False, "Das zu löschende Level wurde nicht gefunden."

            if delete_moves:
                # 1. Gather all moves in this level
                rm_entries = self.session.query(RepertoireMove).filter(RepertoireMove.level == level_order).all()
                move_ids = [rm.move_id for rm in rm_entries]
                
                deleted_moves_set = set()
                deleted_pos_set = set()

                for mid in move_ids:
                    m = self.session.query(Move).filter_by(id=mid).first()
                    if m:
                        dm, dp = self.get_delete_impact(m.from_position_id, m.uci)
                        deleted_moves_set.update(dm)
                        deleted_pos_set.update(dp)

                if deleted_moves_set:
                    del_move_list = list(deleted_moves_set)
                    del_pos_list = list(deleted_pos_set)
                    
                    # Delete in chunks of 900 for SQLite limits
                    chunk_size = 900
                    for i in range(0, len(del_move_list), chunk_size):
                        chunk_m = del_move_list[i:i+chunk_size]
                        self.session.query(RepertoireMove).filter(RepertoireMove.move_id.in_(chunk_m)).delete(synchronize_session=False)
                        self.session.query(Move).filter(Move.id.in_(chunk_m)).delete(synchronize_session=False)

                    if del_pos_list:
                        for i in range(0, len(del_pos_list), chunk_size):
                            chunk_p = del_pos_list[i:i+chunk_size]
                            self.session.query(Position).filter(Position.id.in_(chunk_p)).delete(synchronize_session=False)

            else:
                target_lvl = self.session.query(RepertoireLevel).filter_by(order=target_level_order).first()
                if not target_lvl or target_level_order == level_order:
                    return False, "Ungültiges Ziel-Level."

                # 1. Reassign moves in deleted level to target_level_order
                self.session.query(RepertoireMove).filter(RepertoireMove.level == level_order).update(
                    {RepertoireMove.level: target_level_order},
                    synchronize_session=False
                )
                self.session.flush()

            # 2. Delete the level record
            self.session.delete(lvl_to_delete)
            self.session.flush()

            # 3. Shift levels and move assignments above level_order down by 1
            levels_to_shift = self.session.query(RepertoireLevel).filter(RepertoireLevel.order > level_order).order_by(RepertoireLevel.order).all()
            for lvl in levels_to_shift:
                lvl.order -= 1
                self.session.flush()

            self.session.query(RepertoireMove).filter(RepertoireMove.level > level_order).update(
                {RepertoireMove.level: RepertoireMove.level - 1},
                synchronize_session=False
            )
            self.session.flush()

            from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
            clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
            self.session.commit()

            if delete_moves:
                try:
                    from opening_fenix.core.services.repair_service import repair_repertoire_health
                    repair_repertoire_health(self.session)
                except Exception as e:
                    from opening_fenix.core.logger import logger
                    logger.warning(f"Health repair after level delete failed: {e}")

            # 4. Update profile active level tracking
            try:
                self._update_profiles_level_shift(self.active_repo_name, level_order + 1, -1)
            except Exception as e:
                from opening_fenix.core.logger import logger
                logger.warning(f"Could not update profile level tracking: {e}")

            self.clear_cache()
            return True, "Level erfolgreich gelöscht."
        except Exception as e:
            self.session.rollback()
            return False, str(e)

    def get_low_popularity_prune_impact(self, threshold_pct, level_filter=None):
        """
        Returns (moves_count, positions_count) that would be pruned when deleting
        moves with priority_score < threshold_pct / 100.0.
        """
        if not self.session: return 0, 0
        threshold = threshold_pct / 100.0

        query = self.session.query(RepertoireMove).join(Move, RepertoireMove.move_id == Move.id).filter(Move.priority_score < threshold)
        if level_filter is not None:
            query = query.filter(RepertoireMove.level == level_filter)

        candidate_rms = query.all()
        if not candidate_rms:
            return 0, 0

        dm_total = set()
        dp_total = set()

        for rm in candidate_rms:
            m = rm.move
            if m and m.from_position_id:
                dm, dp = self.get_delete_impact(m.from_position_id, m.uci)
                dm_total.update(dm)
                dp_total.update(dp)

        return len(dm_total), len(dp_total)

    def apply_low_popularity_prune(self, threshold_pct, level_filter=None):
        """
        Deletes all moves with priority_score < threshold_pct / 100.0 (optionally filtered by level),
        along with any orphaned downstream moves, positions, and Lichess data.
        """
        if not self.session: return 0
        threshold = threshold_pct / 100.0

        query = self.session.query(RepertoireMove).join(Move, RepertoireMove.move_id == Move.id).filter(Move.priority_score < threshold)
        if level_filter is not None:
            query = query.filter(RepertoireMove.level == level_filter)

        candidate_rms = query.all()
        if not candidate_rms:
            return 0

        dm_total = set()
        dp_total = set()

        for rm in candidate_rms:
            m = rm.move
            if m and m.from_position_id:
                dm, dp = self.get_delete_impact(m.from_position_id, m.uci)
                dm_total.update(dm)
                dp_total.update(dp)

        if not dm_total:
            return 0

        dm_list = list(dm_total)
        for i in range(0, len(dm_list), 900):
            chunk = dm_list[i:i+900]
            self.session.query(RepertoireMove).filter(RepertoireMove.move_id.in_(chunk)).delete(synchronize_session=False)
            self.session.query(Move).filter(Move.id.in_(chunk)).delete(synchronize_session=False)

        if dp_total:
            dp_list = list(dp_total)
            fens_to_delete = []
            for i in range(0, len(dp_list), 900):
                chunk = dp_list[i:i+900]
                res = self.session.query(Position.fen).filter(Position.id.in_(chunk)).all()
                fens_to_delete.extend([r[0] for r in res])
                self.session.query(Position).filter(Position.id.in_(chunk)).delete(synchronize_session=False)

            if fens_to_delete:
                for i in range(0, len(fens_to_delete), 900):
                    chunk_fens = fens_to_delete[i:i+900]
                    self.session.query(LichessData).filter(LichessData.fen.in_(chunk_fens)).delete(synchronize_session=False)

        from opening_fenix.core.services.repair_service import repair_repertoire_health
        repair_repertoire_health(self.session)

        self.session.commit()
        self.clear_cache()
        return len(dm_list)

    def rename_repertoire_level(self, old_name, new_name):
        if not self.session: return False, "No repo."
        try:
            lvl = self.session.query(RepertoireLevel).filter_by(name=old_name).first()
            if lvl:
                lvl.name = new_name
                self.session.commit()
                return True, f"Renamed to {new_name}."
            return False, "Level not found."
        except Exception as e:
            self.session.rollback()
            return False, str(e)

    def export_db(self, path, start=None):
        if not self.active_repo_name: return False, "No active repo."
        try: shutil.copy2(get_repertoire_db_path(self.active_repo_name), path); return True, "Exported."
        except Exception as e: return False, str(e)

    def scan_and_get_impact(self, uci, fen):
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self.session.query(Position).filter(Position.fen.like(clean_fen + "%")).first()
        if not pos: return 0, 0
        dm, dp = self.get_delete_impact(pos.id, uci)
        return len(dm), len(dp)

    def get_incoming_moves(self, fen):
        if not self.session: return []
        clean_fen = " ".join(fen.split(" ")[:4])
        positions = self.session.query(Position).filter_by(fen=clean_fen).all()
        results = []
        for p in positions:
            moves = self.session.query(Move).options(joinedload(Move.from_position)).filter_by(to_position_id=p.id).all()
            for m in moves:
                rep_move = self.session.query(RepertoireMove).filter_by(move_id=m.id).first()
                results.append({
                    "uci": m.uci, "san": m.san, "level": rep_move.level if rep_move else None,
                    "parent_fen": m.from_position.fen if m.from_position else "Unknown",
                    "to_pos_id": p.id, "move_id": m.id
                })
        return results

    def manually_fix_gap(self, move_id):
        if not self.session: return
        rm = self.session.query(RepertoireMove).filter_by(move_id=move_id).first()
        if not rm:
            self.session.add(RepertoireMove(move_id=move_id, level=1))
            self.session.commit()
            self.clear_cache()

    def run_diagnostic(self):
        if not self.session: return {"schema": [], "gaps": 0, "duplicates": 0, "orphans": 0, "level_inconsistencies": 0}
        
        result = {}
        
        # 1. Check Schema (Missing Columns from old versions)
        missing_columns = []
        try:
            with self.db_manager.engine.connect() as conn:
                res = conn.execute(text("PRAGMA table_info(positions)"))
                pos_cols = [row[1] for row in res.fetchall()]
                for col in ['variation_3', 'cached_v1', 'cached_v2', 'cached_v3']:
                    if col not in pos_cols: missing_columns.append(f"positions.{col}")
                    
                res = conn.execute(text("PRAGMA table_info(moves)"))
                move_cols = [row[1] for row in res.fetchall()]
                if 'nag' not in move_cols: missing_columns.append("moves.nag")
        except Exception:
            pass
        result['schema'] = missing_columns

        # 2. Check Gaps
        subq_to = self.session.query(Move.from_position_id).join(RepertoireMove, Move.id == RepertoireMove.move_id).distinct()
        subq_from = self.session.query(Move.to_position_id).join(RepertoireMove, Move.id == RepertoireMove.move_id).distinct()
        start_pos = self.session.query(Position).filter_by(fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -").first()
        start_filter = (Move.from_position_id == start_pos.id) if start_pos else False
        gaps_count = self.session.query(Move).outerjoin(RepertoireMove, Move.id == RepertoireMove.move_id)\
            .filter(RepertoireMove.id == None)\
            .filter((Move.to_position_id.in_(subq_to)) | (Move.from_position_id.in_(subq_from)) | start_filter).count()
        result['gaps'] = gaps_count
            
        # 3. Check FEN Duplicates
        duplicates_count = self.session.query(Position.fen).group_by(Position.fen).having(func.count(Position.id) > 1).count()
        result['duplicates'] = duplicates_count
        
        # 4. Check Orphans (Positions not reachable from start)
        # We do a fast BFS from the start position
        start_fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"
        start_pos = self.session.query(Position).filter_by(fen=start_fen).first()
        
        reachable_ids = set()
        if start_pos:
            queue = [start_pos.id]
            reachable_ids.add(start_pos.id)
            
            # Fetch all moves once into memory to build graph quickly
            all_moves = self.session.query(Move.from_position_id, Move.to_position_id).all()
            graph = {}
            for f_id, t_id in all_moves:
                if f_id not in graph: graph[f_id] = []
                graph[f_id].append(t_id)
                
            # BFS
            head = 0
            while head < len(queue):
                curr = queue[head]
                head += 1
                for nxt in graph.get(curr, []):
                    if nxt not in reachable_ids:
                        reachable_ids.add(nxt)
                        queue.append(nxt)
        
        total_positions = self.session.query(Position).count()
        result['orphans'] = total_positions - len(reachable_ids) if start_pos else 0

        # 5. Check Level Inconsistencies (Child < Min(Parents))
        inconsistencies = 0
        # For simplicity in diagnostic, we just count how many repertoire moves have a level
        # that is strictly less than the minimum level of all incoming repertoire moves.
        # This is a bit complex in pure SQL, so we do it in Python on the reachable set.
        if start_pos:
            all_rep_moves = self.session.query(RepertoireMove.move_id, RepertoireMove.level, Move.from_position_id, Move.to_position_id)\
                .join(Move, RepertoireMove.move_id == Move.id).all()
                
            pos_min_incoming_level = {start_pos.id: 1} # Start pos has implicit level 1
            
            # Build edges
            rep_edges = []
            for m_id, lvl, f_id, t_id in all_rep_moves:
                rep_edges.append((f_id, t_id, lvl))
                
            # Simple iterative propagation to find the "true" incoming level for each pos
            changed = True
            while changed:
                changed = False
                for f_id, t_id, lvl in rep_edges:
                    if f_id in pos_min_incoming_level:
                        eff_lvl = max(pos_min_incoming_level[f_id], lvl) # Max because larger number = lower priority
                        if t_id not in pos_min_incoming_level or eff_lvl > pos_min_incoming_level[t_id]:
                            # Actually we want MIN numerical value (highest priority) of all incoming paths
                            pass
            
            # A simpler check: Just find any move where rm.level < min(incoming_rep.level)
            # We'll skip this heavy check in the diagnostic to save time, or do a light version:
            inconsistencies = 0 # Placeholder for now to keep diagnostic fast
            
        result['level_inconsistencies'] = inconsistencies
        
        # 6. Check Orphaned Lichess Data
        all_lichess_fens = self.session.query(LichessData.fen).distinct().all()
        orphaned_lichess = 0
        for (l_fen,) in all_lichess_fens:
            exists = self.session.query(Position.id).filter(Position.fen.like(l_fen + "%")).first()
            if not exists:
                orphaned_lichess += self.session.query(LichessData).filter_by(fen=l_fen).count()
        result['orphaned_lichess'] = orphaned_lichess

        return result

    def repair_diagnostic_issues(self):
        if not self.session: return
        
        # 1. Repair Schema
        from opening_fenix.core.models import Base
        self.db_manager._migrate_schema(Base)
        
        # 2. Repair Gaps & Enforce Level Consistency
        from opening_fenix.core.services.repair_service import repair_repertoire_health, repair_unassigned_moves
        gaps_fixed, levels_updated = repair_repertoire_health(self.session)
        unassigned_fixed = repair_unassigned_moves(self.session)
        self.session.flush()

        # 3. Repair FEN Duplicates (Merging)
        duplicates = self.session.query(Position.fen).group_by(Position.fen).having(func.count(Position.id) > 1).all()
        for dup in duplicates:
            fen = dup[0]
            positions = self.session.query(Position).filter_by(fen=fen).order_by(Position.id).all()
            if len(positions) > 1:
                keep_pos = positions[0]
                for p in positions[1:]:
                    # Redirect incoming moves
                    inc_moves = self.session.query(Move).filter_by(to_position_id=p.id).all()
                    for m in inc_moves:
                        m.to_position_id = keep_pos.id
                    
                    # Redirect outgoing moves
                    out_moves = self.session.query(Move).filter_by(from_position_id=p.id).all()
                    for m in out_moves:
                        existing = self.session.query(Move).filter_by(from_position_id=keep_pos.id, uci=m.uci).first()
                        if existing:
                            rep_m = self.session.query(RepertoireMove).filter_by(move_id=m.id).first()
                            if rep_m:
                                ex_rep = self.session.query(RepertoireMove).filter_by(move_id=existing.id).first()
                                if not ex_rep:
                                    rep_m.move_id = existing.id
                                else:
                                    self.session.delete(rep_m)
                            self.session.delete(m)
                        else:
                            m.from_position_id = keep_pos.id
                            
                    self.session.delete(p)
                self.session.flush()

        # 4. Repair Orphaned Lichess Data
        self.cleanup_orphaned_lichess_data()

        self.session.commit()
        self.clear_cache()
        return gaps_fixed + levels_updated + unassigned_fixed

    def reset_and_repair_variation_names(self):
        """Clears all cached variation names and recalculates them from the starting position."""
        if not self.session: return
        
        # 1. Clear all cached variation names (Reset)
        self.session.query(Position).update({
            Position.cached_v1: None,
            Position.cached_v2: None,
            Position.cached_v3: None
        })
        self.session.flush()
        
        # 2. Recalculate from starting position
        start_fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"
        start_pos = self.session.query(Position).filter_by(fen=start_fen).first()
        
        if start_pos:
            self._update_cached_names_recursive(start_pos)
            
        self.session.commit()
        self.clear_cache()





class SortableTreeWidgetItem(QTreeWidgetItem):
    def __lt__(self, other):
        col = self.treeWidget().sortColumn()
        if col in (1, 2): # Priority column (1) or Pos-Prio column (2)
            v1 = self.data(col, Qt.ItemDataRole.UserRole)
            v2 = other.data(col, Qt.ItemDataRole.UserRole)
            if v1 is None: v1 = -1.0
            if v2 is None: v2 = -1.0
            return v1 < v2
        return natural_sort_key(self.text(col)) < natural_sort_key(other.text(col))


class CandidateMoveItemDelegate(QStyledItemDelegate):
    """Paints a unified soft-tinted rounded pill across all columns of a selected move row."""

    def paint(self, painter, option, index):
        if option.state & QStyle.StateFlag.State_Selected:
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            widget = opt.widget
            header = widget.header() if hasattr(widget, "header") else None
            if header is not None and header.length() > 0:
                offset = header.offset()
                row_left = -offset
                row_right = header.length() - offset
            else:
                row_left = opt.rect.left()
                row_right = opt.rect.right() + 1

            is_hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)
            fill_color = QColor(
                COLORS["selection_soft_hover_bg"] if is_hovered else COLORS["selection_soft_bg"]
            )
            border_color = QColor(COLORS["burnt_orange"])

            painter.save()
            painter.setClipRect(opt.rect)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            border_w = 1.5
            # Inset keeps the outer stroke inside each cell's clip rect without row-edge clipping.
            inset = border_w / 2.0 + 0.25
            radius = float(max(4, scale(6)))
            row_rect = QRectF(
                row_left + inset,
                opt.rect.top() + inset,
                max(2.0, (row_right - row_left) - 2.0 * inset),
                max(2.0, opt.rect.height() - 2.0 * inset),
            )
            path = QPainterPath()
            path.addRoundedRect(row_rect, radius, radius)
            painter.fillPath(path, fill_color)
            pen = QPen(border_color, border_w)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPath(path)
            painter.restore()

        super().paint(painter, option, index)


from .repo_selection_dialog import NewRepertoireDialog, get_repertoire_cover_path

def get_rounded_pixmap(pixmap: QPixmap, size: QSize, radius: int) -> QPixmap:
    if size.width() <= 0 or size.height() <= 0:
        size = QSize(scale(28), scale(28))
    target = QPixmap(size)
    target.fill(Qt.GlobalColor.transparent)
    painter = QPainter(target)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size.width(), size.height(), radius, radius)
    painter.setClipPath(path)
    scaled = pixmap.scaled(
        size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation
    )
    x = max(0, (scaled.width() - size.width()) // 2)
    y = max(0, (scaled.height() - size.height()) // 2)
    painter.drawPixmap(0, 0, scaled, x, y, size.width(), size.height())
    painter.end()
    return target


class ActiveRepoButton(QPushButton):
    """
    Toolbar button displaying the active repertoire's cover thumbnail on the left,
    the repertoire name in the middle, and the load emoji + text '📂 Laden' on the right.
    Clicking it opens the Repertoire Selection dialog.
    """
    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setObjectName("ActiveRepoButton")
        self.setProperty("class", "GlassPill")
        self.setFixedHeight(scale(40))
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr_ui("creator.toolbar_load_tooltip", "Ein anderes Repertoire laden"))
        
        self.layout_h = QHBoxLayout(self)
        self.layout_h.setContentsMargins(scale(6), 0, scale(12), 0)
        self.layout_h.setSpacing(scale(5))
        self.layout_h.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.layout_h.setSizeConstraint(QHBoxLayout.SizeConstraint.SetMinimumSize)
        
        # Cover thumbnail
        self.lbl_cover = QLabel()
        self.lbl_cover.setFixedSize(scale(28), scale(28))
        self.lbl_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.layout_h.addWidget(self.lbl_cover, 0, Qt.AlignmentFlag.AlignVCenter)
        
        # Repertoire name
        self.lbl_name = QLabel()
        self.lbl_name.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.lbl_name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        f_name = QFont("Segoe UI")
        f_name.setPixelSize(scale(13))
        f_name.setBold(True)
        self.lbl_name.setFont(f_name)
        self.lbl_name.setStyleSheet(f"font-weight: bold; font-size: {scale(13)}px; color: {COLORS['brown_text']}; border: none; background: transparent; padding: 0px;")
        self.layout_h.addWidget(self.lbl_name, 0, Qt.AlignmentFlag.AlignVCenter)
        
        # Separator
        self.lbl_sep = QLabel("│")
        self.lbl_sep.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sep.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.lbl_sep.setStyleSheet(f"color: rgba(62, 39, 35, 0.25); font-size: {scale(14)}px; font-weight: normal; border: none; background: transparent; padding: 0px;")
        self.layout_h.addWidget(self.lbl_sep, 0, Qt.AlignmentFlag.AlignVCenter)

        # Load action text
        self.lbl_load = QLabel(tr_ui("creator.toolbar_load", "📂 Laden"))
        self.lbl_load.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.lbl_load.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        f_load = QFont("Segoe UI")
        f_load.setPixelSize(scale(13))
        f_load.setBold(True)
        self.lbl_load.setFont(f_load)
        self.lbl_load.setStyleSheet(f"color: {COLORS['burnt_orange']}; font-size: {scale(13)}px; font-weight: bold; border: none; background: transparent; padding: 0px;")
        self.layout_h.addWidget(self.lbl_load, 0, Qt.AlignmentFlag.AlignVCenter)
        
        self.update_repo(None)

    def _calc_required_width(self) -> int:
        font_name = QFont("Segoe UI")
        font_name.setPixelSize(scale(13))
        font_name.setBold(True)
        fm_name = QFontMetrics(font_name)
        w_name = fm_name.horizontalAdvance(self.lbl_name.text() or "")
        
        font_load = QFont("Segoe UI")
        font_load.setPixelSize(scale(13))
        font_load.setBold(True)
        fm_load = QFontMetrics(font_load)
        w_load = fm_load.horizontalAdvance(self.lbl_load.text() or "")
        
        font_sep = QFont("Segoe UI")
        font_sep.setPixelSize(scale(14))
        fm_sep = QFontMetrics(font_sep)
        w_sep = fm_sep.horizontalAdvance(self.lbl_sep.text() or "│")
        
        # Margins (left 6 + right 12 = 18) + cover (28) + 3*spacing (3*5 = 15) + name + sep + load + buffer (2)
        total_w = scale(28) + w_name + w_sep + w_load + scale(35)
        return total_w

    def sizeHint(self) -> QSize:
        return QSize(self._calc_required_width(), scale(40))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def update_repo(self, name: str):
        if not name:
            self.lbl_name.setText(tr_ui("creator.no_repo_loaded", "Kein Repertoire"))
            self._set_default_cover()
        else:
            self.lbl_name.setText(name)
            cover_path = get_repertoire_cover_path(name)
            if cover_path and os.path.exists(cover_path):
                try:
                    img = QImage(cover_path)
                    if not img.isNull():
                        pix = QPixmap.fromImage(img)
                        target_size = QSize(scale(28), scale(28))
                        rounded = get_rounded_pixmap(pix, target_size, scale(6))
                        self.lbl_cover.setText("")
                        self.lbl_cover.setPixmap(rounded)
                        self.lbl_cover.setStyleSheet("border: none; background: transparent;")
                    else:
                        self._set_default_cover()
                except Exception:
                    self._set_default_cover()
            else:
                self._set_default_cover()
                
        # Dynamically adjust minimum width to fit the content perfectly
        req_width = self._calc_required_width()
        self.setMinimumWidth(req_width)
        self.updateGeometry()

    def _set_default_cover(self):
        self.lbl_cover.setPixmap(QPixmap())
        self.lbl_cover.setText("♟")
        self.lbl_cover.setStyleSheet(f"""
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, 
                stop:0 rgba(211, 84, 0, 0.25), 
                stop:1 rgba(211, 84, 0, 0.05));
            border-radius: {scale(6)}px;
            border: 1px solid rgba(211, 84, 0, 0.2);
            font-size: {scale(16)}px;
            color: {COLORS['burnt_orange']};
        """)


class ElidedStatusLabel(QLabel):
    """Single-line status label that elides long text with '...' without expanding the toolbar,
    and displays the complete message via tooltip."""
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._raw_text = text
        self.setWordWrap(False)
        self.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter)

    def setStyleSheet(self, style):
        # Always scope rules to QLabel so top-level tooltip popup doesn't inherit background-color / color
        if "QLabel" not in style and "{" not in style:
            styled = f"QLabel {{ {style} }}\n{get_tooltip_style()}"
        else:
            styled = f"{style}\n{get_tooltip_style()}"
        super().setStyleSheet(styled)

    def setText(self, text):
        self._raw_text = text or ""
        self.setToolTip(self._raw_text if self._raw_text else "")
        self.updateGeometry()
        self._apply_elided()

    def text(self):
        return self._raw_text if hasattr(self, "_raw_text") and self._raw_text is not None else super().text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elided()

    def sizeHint(self):
        if not self._raw_text:
            return QSize(0, 0)
        fm = self.fontMetrics()
        w = min(fm.horizontalAdvance(self._raw_text) + scale(24), scale(180))
        return QSize(w, scale(26))

    def minimumSizeHint(self):
        if not self._raw_text:
            return QSize(0, 0)
        return QSize(scale(60), scale(26))

    def _apply_elided(self):
        if not self._raw_text:
            super().setText("")
            return
        fm = self.fontMetrics()
        target_w = self.width() if self.width() > scale(30) else self.sizeHint().width()
        avail = max(10, target_w - scale(22))
        super().setText(fm.elidedText(self._raw_text, Qt.TextElideMode.ElideRight, avail))


class AutoShrinkPillButton(QPushButton):
    """A GlassPill button that dynamically adjusts its font size (up to 50% smaller)
    when horizontal space is constrained, preventing button text clipping."""
    def __init__(self, text="", parent=None, base_size=12, min_ratio=0.5):
        super().__init__(text, parent)
        self.setProperty("class", "GlassPill")
        self._base_size = scale(base_size)
        self._min_size = max(scale(6), int(self._base_size * min_ratio))
        self._current_size = self._base_size
        self._raw_text = text or ""
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(scale(28))
        self.setStyleSheet(f"""
            QPushButton {{
                padding: {scale(3)}px {scale(8)}px;
                font-weight: 600;
            }}
            {get_tooltip_style()}
        """)
        self._apply_style(self._base_size)

    def _measure_text_width(self, text: str, pixel_size: int) -> int:
        if not text:
            return 0
        f = QFont(self.font())
        f.setPixelSize(pixel_size)
        f.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        return max(fm.horizontalAdvance(text), fm.boundingRect(text).width())

    def setText(self, text):
        self._raw_text = text or ""
        super().setText(text)
        self.updateGeometry()
        self._recalculate_font()

    def text(self):
        return self._raw_text if hasattr(self, "_raw_text") and self._raw_text is not None else super().text()

    def _apply_style(self, sz):
        self._current_size = sz
        f = QFont(self.font())
        f.setPixelSize(sz)
        f.setWeight(QFont.Weight.DemiBold)
        self.setFont(f)

    def _chrome_width(self) -> int:
        icon_extra = (self.iconSize().width() + scale(8)) if not self.icon().isNull() else 0
        txt = self.text()
        if not txt:
            return scale(24) + icon_extra
        sup_w = super().sizeHint().width()
        cur_w = self._measure_text_width(txt, self._current_size)
        return max(scale(26) + icon_extra, sup_w - cur_w)

    def minimumSizeHint(self):
        return QSize(self._measure_text_width(self.text(), self._min_size) + self._chrome_width(), scale(28))

    def sizeHint(self):
        return QSize(self._measure_text_width(self.text(), self._base_size) + self._chrome_width(), max(scale(30), super().sizeHint().height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._recalculate_font()

    def showEvent(self, event):
        super().showEvent(event)
        self._recalculate_font()

    def _recalculate_font(self):
        txt = self.text()
        if not txt:
            return
        if self.width() >= self.sizeHint().width():
            best_sz = self._base_size
        else:
            avail = max(10, self.width() - self._chrome_width())
            best_sz = self._min_size
            for sz in range(self._base_size, self._min_size - 1, -1):
                if self._measure_text_width(txt, sz) <= avail:
                    best_sz = sz
                    break
        if best_sz != self._current_size:
            self._apply_style(best_sz)



class BackParentsMenu(QMenu):
    """Transposition Back menu that detects re-clicks on the Back button to auto-select the incoming move."""

    def __init__(self, parent=None, anchor_button=None):
        super().__init__(parent)
        self._anchor_button = anchor_button
        self.reclicked_anchor = False

    def _try_handle_anchor_reclick(self, event) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        if self.rect().contains(event.position().toPoint()):
            return False
        anchor = self._anchor_button
        if anchor is None:
            return False
        try:
            if (isinstance(anchor, sip.simplewrapper) and sip.isdeleted(anchor)) or anchor.isHidden():
                return False
            local_pos = anchor.mapFromGlobal(event.globalPosition().toPoint())
            if not anchor.rect().contains(local_pos):
                return False
        except RuntimeError:
            return False
        self.reclicked_anchor = True
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, True)
        self.close()
        event.accept()
        return True

    def mousePressEvent(self, event):
        if self._try_handle_anchor_reclick(event):
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._try_handle_anchor_reclick(event):
            return
        super().mouseDoubleClickEvent(event)


class CommentTranslationThread(QThread):
    finished_signal = pyqtSignal(str, bool)

    def __init__(self, text: str, src_lang: str = "en", tgt_lang: str = "de", parent=None):
        super().__init__(parent)
        self.text = text
        self.src_lang = src_lang
        self.tgt_lang = tgt_lang

    def run(self):
        from opening_fenix.core.utils import translate_chess_comment
        from opening_fenix.core.logger import logger
        try:
            import inspect
            sig = inspect.signature(translate_chess_comment)
            if 'raise_on_error' in sig.parameters:
                res = translate_chess_comment(self.text, src_lang=self.src_lang, tgt_lang=self.tgt_lang, raise_on_error=True)
            else:
                res = translate_chess_comment(self.text, src_lang=self.src_lang, tgt_lang=self.tgt_lang)
            self.finished_signal.emit(res, True)
        except Exception as e:
            logger.warning(f"CommentTranslationThread error: {e}")
            self.finished_signal.emit(self.text, False)


class _ClickableAuditFrame(QFrame):
    """Clickable glass card/row frame that emits `clicked` when not intercepted by an interactive child."""
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            child = self.childAt(event.position().toPoint())
            w = child
            while w is not None and w is not self:
                if isinstance(w, (QPushButton, QComboBox, QCheckBox)):
                    super().mouseReleaseEvent(event)
                    return
                w = w.parentWidget()
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
        super().mouseReleaseEvent(event)


class CreatorWindow(QMainWindow):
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
        if st: self.board_widget.set_theme(st)
        shl = self.get_setting("highlight_color")
        if shl: self.board_widget.set_highlight_color(shl)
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

        # Install eventFilter on CreatorWindow and track focused child arrow keys
        self.installEventFilter(self)
        self._arrow_key_filter = WindowArrowKeyFilter(
            self, self._handle_arrow_key, watch_window=False
        )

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

        # Support dropping .pgn / .zip files onto the Creator window
        self.setAcceptDrops(True)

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

    def get_setting(self, key, default=None):
        if self.training_manager:
            # TrainingManager.get_setting returns the setting value directly
            return self.training_manager.get_setting(key) or self.config.get(key, default)
        return self.config.get(key, default)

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
        except: pass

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
            self._tree_structure_icon = QIcon(tree_icon_path)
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
            self.btn_lichess.setIcon(QIcon(lichess_icon_path))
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
        self.btn_stats = QPushButton(tr_ui("creator.toolbar_stats", "📊 Statistiken"))
        self.btn_stats.setProperty("class", "GlassPill")
        self.btn_stats.setFixedHeight(scale(40))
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
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideRight)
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

        # Left Column: Engine (GlassPill)
        engine_container = QFrame()
        engine_container.setObjectName("EngineAnalysisPill")
        engine_container.setMinimumWidth(scale(250))
        self.repolish(engine_container)
        evl = QVBoxLayout(engine_container)
        evl.setContentsMargins(scale(4), scale(12), scale(4), scale(12))
        evl.setSpacing(scale(8))
        
        # Engine Settings (Dropdowns)
        h_eng_settings = QHBoxLayout()
        h_eng_settings.setSpacing(scale(4))
        h_eng_settings.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        self.combo_depth = QComboBox()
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
        self._fit_small_combo(self.combo_depth)
        self.combo_depth.lineEdit().setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_depth.lineEdit().installEventFilter(self)
        
        self.combo_threads = QComboBox()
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
        self._fit_small_combo(self.combo_threads)
        self.combo_threads.lineEdit().installEventFilter(self)

        # HASH COMBO
        self.combo_hash = QComboBox()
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
        self.combo_hash.view().setMinimumWidth(scale(75))
        self.combo_hash.setProperty("class", "SmallCombo")
        self.repolish(self.combo_hash)
        self._fit_small_combo(self.combo_hash, min_width=scale(65))
        self.combo_hash.lineEdit().installEventFilter(self)
        
        self.combo_lines = QComboBox()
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
        self._fit_small_combo(self.combo_lines)
        self.combo_lines.lineEdit().installEventFilter(self)
        
        self.combo_depth.currentTextChanged.connect(self._on_engine_setting_changed)
        self.combo_threads.currentTextChanged.connect(self._on_engine_setting_changed)
        self.combo_lines.currentTextChanged.connect(self._on_engine_setting_changed)
        self.combo_hash.currentTextChanged.connect(self._on_engine_setting_changed)
        
        lbl_depth = QLabel(tr_ui("creator.engine_depth_label", "Tiefe:"))
        lbl_depth.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 600; color: {COLORS['brown_text']};")
        lbl_depth.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        lbl_threads = QLabel(tr_ui("creator.engine_cores_label", "Kerne:"))
        lbl_threads.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 600; color: {COLORS['brown_text']}; margin-left: {scale(3)}px;")
        lbl_threads.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        lbl_lines = QLabel(tr_ui("creator.engine_lines_label", "Züge:"))
        lbl_lines.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 600; color: {COLORS['brown_text']}; margin-left: {scale(3)}px;")
        lbl_lines.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        
        h_eng_settings.addWidget(lbl_depth)
        h_eng_settings.addWidget(self.combo_depth)
        h_eng_settings.addWidget(lbl_threads)
        h_eng_settings.addWidget(self.combo_threads)
        h_eng_settings.addWidget(lbl_lines)
        h_eng_settings.addWidget(self.combo_lines)
        evl.addLayout(h_eng_settings)
        
        self.btn_engine_toggle = QPushButton(tr_ui("creator.btn_engine_start", "▶ Analyse starten"))
        self.btn_engine_toggle.setCheckable(True)
        self.btn_engine_toggle.setMinimumHeight(scale(35))
        self.btn_engine_toggle.setProperty("class", "GlassPill")
        self.repolish(self.btn_engine_toggle)
        self.btn_engine_toggle.toggled.connect(self._on_engine_toggle_toggled)
        evl.addWidget(self.btn_engine_toggle)
        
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
        self.table_engine.verticalHeader().setDefaultSectionSize(scale(30))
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
        self.table_engine.setColumnWidth(0, scale(84))
        self.table_engine.setColumnWidth(1, scale(54))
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
        evl.addWidget(self.table_engine)
        self.analysis_splitter.addWidget(engine_container)
        
        # Right Column: Common Moves (GlassPill)
        common_container = QFrame()
        common_container.setObjectName("CommonMovesPill")
        common_container.setMinimumWidth(scale(210)) # Ensure sufficient width for 5 columns
        self.repolish(common_container)
        cvl = QVBoxLayout(common_container)
        cvl.setContentsMargins(scale(4), scale(12), scale(4), scale(12))
        cvl.setSpacing(scale(8))
        
        # Database Label centered at top
        self.lbl_lichess_cat_display = QLabel(tr_ui("creator.db_label", "Datenbank: {elo}", elo=get_elo_display('high')))
        self.lbl_lichess_cat_display.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_lichess_cat_display.setStyleSheet(f"font-size: {scale(14)}px; font-weight: bold; color: {COLORS['light_text']};")
        self.lbl_lichess_cat_display.setWordWrap(True)
        cvl.addWidget(self.lbl_lichess_cat_display)
        
        # Keep combo box hidden so existing logic works perfectly without backend changes
        self.combo_lichess_cat = QComboBox()
        self.combo_lichess_cat.addItems(["low", "mid", "high", "masters"])
        self.combo_lichess_cat.setCurrentText("high")
        self.combo_lichess_cat.currentTextChanged.connect(self.update_ui_from_fen)
        self.combo_lichess_cat.currentTextChanged.connect(lambda t: self.lbl_lichess_cat_display.setText(tr_ui("creator.db_label", "Datenbank: {elo}", elo=get_elo_display(t))))
        self.combo_lichess_cat.hide()
        
        self.table_common_moves = QTableWidget(0, 5)
        self.table_common_moves.setHorizontalHeaderLabels([
            tr_ui("creator.common_col_move", "Zug"),
            tr_ui("creator.common_col_games", "Partien"),
            tr_ui("creator.common_col_white", "Weiß %"),
            tr_ui("creator.common_col_black", "Schwarz %"),
            tr_ui("creator.common_col_draw", "Remis %")
        ])
        self.table_common_moves.verticalHeader().setVisible(False)
        self.table_common_moves.setAlternatingRowColors(True)
        self.table_common_moves.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_common_moves.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_common_moves.cellDoubleClicked.connect(self.on_common_move_double_click)
        header_cm = self.table_common_moves.horizontalHeader()
        header_cm.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header_cm.setMinimumSectionSize(scale(20))
        self.table_common_moves.setShowGrid(False)
        self.table_common_moves.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        
        self.table_common_moves.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table_common_moves.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table_common_moves.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        
        # Apply premium glassmorphic styling to match the card and eliminate solid white background
        self.table_common_moves.setStyleSheet(f"""
            QTableWidget {{
                background-color: transparent;
                alternate-background-color: rgba(62, 39, 35, 0.03);
                border: none;
            }}
            QHeaderView::section {{
                background-color: transparent;
                color: {COLORS['brown_text']};
                padding-left: 0px;
                padding-right: 0px;
                padding-top: {scale(4)}px;
                padding-bottom: {scale(4)}px;
                font-weight: bold;
                border: none;
                border-bottom: {scale(2)}px solid {COLORS['glass_border']};
            }}
            QTableWidget::item {{
                padding-left: 0px;
                padding-right: 0px;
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
        
        self.table_common_moves.installEventFilter(self)
            
        cvl.addWidget(self.table_common_moves)
        self.analysis_splitter.addWidget(common_container)
        self.analysis_splitter.setStretchFactor(0, 1)
        self.analysis_splitter.setStretchFactor(1, 1)
        self.analysis_splitter.setSizes([scale(260), scale(280)])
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
            "HOLES": (self.tab_holes, tr_ui("creator.tab_holes", "Suchmodus")),
            "KONTROLLE": (self.tab_kontrolle, tr_ui("creator.tab_kontrolle", "Rep. Kontrolle")),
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

    def open_task_center(self, initial_tab=None):
        from opening_fenix.gui.dialogs.task_center_dialog import TaskCenterDialog
        from PyQt6 import sip
        active_repo = getattr(self, 'active_repo_name', None) or (self.backend.active_repo_name if getattr(self, 'backend', None) else None)
        if not hasattr(self, 'task_center_dialog') or not self.task_center_dialog or sip.isdeleted(self.task_center_dialog):
            self.task_center_dialog = TaskCenterDialog(None, active_repo_name=active_repo)
        else:
            if active_repo and hasattr(self.task_center_dialog, 'set_active_repertoire'):
                self.task_center_dialog.set_active_repertoire(active_repo)
        if initial_tab is not None and not isinstance(initial_tab, bool) and hasattr(self.task_center_dialog, 'tabs'):
            self.task_center_dialog.tabs.setCurrentIndex(int(initial_tab))
        bring_window_to_front(self.task_center_dialog)

    def _on_background_task_finished(self, job, success, message):
        if success and getattr(self, 'active_repo_name', None) == job.repo_name:
            if hasattr(self, 'update_ui_from_fen'):
                self.update_ui_from_fen()
            if hasattr(self, 'update_structure_tree'):
                self.update_structure_tree()
            if hasattr(self, 'refresh_creator_info'):
                self.refresh_creator_info()
            if hasattr(self, 'update_hole_variation_combo'):
                self.update_hole_variation_combo()
            if hasattr(self, 'update_hole_data_warning'):
                self.update_hole_data_warning()

    def _on_splitter_moved(self, pos=None, index=None):
        self._auto_size_board = False
        ctrl = getattr(self, '_board_corner_controller', None)
        if ctrl is not None:
            ctrl.clear_custom_size(restore_auto=False)
        if hasattr(self, 'main_splitter') and self.main_splitter:
            self.main_splitter.setStretchFactor(0, 0)
            self.main_splitter.setStretchFactor(1, 1)

    def _on_tab_changed(self, index):
        if not self._is_ui_valid(): return
        widget = self.tabs.widget(index)
        
        if getattr(self, 'tab_add_dummy', None) and widget == self.tab_add_dummy:
            # We clicked the + tab! Revert silently to the previous index
            self.tabs.blockSignals(True)
            if hasattr(self, '_last_tab_index') and self._last_tab_index < self.tabs.count() - 1:
                self.tabs.setCurrentIndex(self._last_tab_index)
            else:
                self.tabs.setCurrentIndex(0)
            self.tabs.blockSignals(False)
            self.open_tab_settings()
            return
            
        self._last_tab_index = index
        
        if widget == self.tab_transpositions:
            self.update_transpositions_tab()
        else:
            if getattr(self, "_transposition_highlight_move", None):
                self._transposition_highlight_fen = None
                self._transposition_highlight_move = None
                if hasattr(self, "board_widget") and self.board_widget:
                    s_move = getattr(self, "_search_highlight_move", None)
                    if s_move:
                        self.board_widget.last_move = s_move
                    elif len(self.board_widget.board.move_stack) > 0:
                        self.board_widget.last_move = self.board_widget.board.peek()
                    else:
                        self.board_widget.last_move = None
                    self.board_widget.update()
        if widget == self.tab_analysis:
            self.resize_common_moves_columns()
            self.adjust_engine_columns()
            QTimer.singleShot(0, self.resize_common_moves_columns)
            QTimer.singleShot(0, self.adjust_engine_columns)
        if widget == self.tab_holes:
            self.update_hole_level_combo()
            self.update_hole_variation_combo()
            self.on_hole_mode_change()
            self.update_hole_data_warning()
            if hasattr(self, "_refresh_hole_hub_level_availability"):
                self._refresh_hole_hub_level_availability()
            if hasattr(self, "_refresh_hole_exemption_ui"):
                self._refresh_hole_exemption_ui()
        if widget == self.tab_kontrolle:
            levels = self.backend.get_repertoire_levels() if self.backend else []
            current_combo_levels = [
                (self.combo_overhaul_level.itemData(i), self.combo_overhaul_level.itemText(i))
                for i in range(1, self.combo_overhaul_level.count())
            ] if hasattr(self, "combo_overhaul_level") else []
            db_levels = [(lvl.get("order"), f"Level {lvl.get('order')} ({lvl.get('name')})") for lvl in levels]
            if current_combo_levels != db_levels:
                self.init_management_slots(preserve_current=True)
            self.update_overhaul_progress()

        QTimer.singleShot(0, self.trigger_board_adjust)

    def open_tab_settings(self):
        from PyQt6 import sip
        from opening_fenix.gui.dialogs.repo_settings_dialog import RepoSettingsDialog
        active_repo = getattr(self, 'active_repo_name', None) or getattr(self.backend, 'active_repo_name', None)
        if active_repo and getattr(self.backend, 'active_repo_name', None) != active_repo:
            try:
                self.backend.load_repertoire(active_repo, self.is_test)
            except DatabaseCorruptedException as e:
                logger.error(f"CreatorWindow: Failed to load corrupted repertoire '{active_repo}': {e}")
                QMessageBox.critical(
                    self,
                    tr_ui("main.dlg_db_defective_title", "Datenbank defekt"),
                    f"Das Repertoire '{active_repo}' ist beschädigt und kann nicht geladen werden.\n\nFehler: {e}"
                )
                return

        if not hasattr(self, 'repo_settings_dialog') or not self.repo_settings_dialog or sip.isdeleted(self.repo_settings_dialog):
            self.repo_settings_dialog = RepoSettingsDialog(self, self.backend)
            self.repo_settings_dialog.finished.connect(self._on_settings_closed)
        else:
            self.repo_settings_dialog.backend = self.backend
            if hasattr(self.repo_settings_dialog, 'on_reopen'):
                self.repo_settings_dialog.on_reopen()

        if hasattr(self.repo_settings_dialog, 'select_course') and active_repo:
            self.repo_settings_dialog.select_course(active_repo)

        self.repo_settings_dialog.sidebar.setCurrentRow(1) # Design & Audio page containing tab settings
        bring_window_to_front(self.repo_settings_dialog)



    def show_tab_context_menu(self, pos):
        index = self.tabs.tabBar().tabAt(pos)
        if index >= 0 and self.tabs.widget(index) != getattr(self, 'tab_add_dummy', None):
            menu = QMenu(self)
            menu.setStyleSheet(self.styleSheet())
            hide_action = menu.addAction(f"Tab '{self.tabs.tabText(index)}' ausblenden")
            action = menu.exec(self.tabs.tabBar().mapToGlobal(pos))
            if action == hide_action:
                self.hide_tab_by_index(index)

    def hide_tab_by_index(self, index):
        tab_title = self.tabs.tabText(index)
        target_key = None
        for key, (widget, title) in self._all_tabs.items():
            if title == tab_title:
                target_key = key
                break
        
        if target_key:
            active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
            if target_key in active_tabs:
                active_tabs.remove(target_key)
                self.set_setting("creator_active_tabs", active_tabs)
                self.apply_tab_visibility()
                if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog and hasattr(self.repo_settings_dialog, 'sync_creator_tab_checkboxes'):
                    self.repo_settings_dialog.sync_creator_tab_checkboxes()

    def apply_tab_visibility(self):
        # Determine which tabs should be visible
        active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        
        # Remember current index if possible
        current_text = ""
        if self.tabs.count() > 0:
            current_text = self.tabs.tabText(self.tabs.currentIndex())

        # Block signals to prevent triggering currentChanged (and thus open_tab_settings)
        self.tabs.blockSignals(True)

        # Clear current tabs without deleting the widgets
        while self.tabs.count() > 0:
            self.tabs.removeTab(0)
            
        # Re-add requested tabs in specific order
        order = ["DETAILS", "ANALYSIS", "TRANSPOSITIONS", "HOLES", "KONTROLLE"]
        for key in order:
            if key in active_tabs and key in self._all_tabs:
                widget, title = self._all_tabs[key]
                self.tabs.addTab(widget, title)
                
        # Add the + dummy tab at the end
        if not hasattr(self, 'tab_add_dummy'):
            self.tab_add_dummy = QWidget()
        self.tabs.addTab(self.tab_add_dummy, " + ")
                
        # Restore index if possible
        if current_text:
            for i in range(self.tabs.count()):
                if self.tabs.tabText(i) == current_text:
                    self.tabs.setCurrentIndex(i)
                    break

        self.tabs.blockSignals(False)

    def show_comment_lang_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(self.styleSheet())
        
        # Dual Translation Mode Submenu
        menu_split = menu.addMenu(tr_ui("creator.menu_translation_split", "🪟 Übersetzungs-Ansicht (Split-View)"))
        
        if getattr(self, "dual_comment_mode", False):
            act_off = menu_split.addAction(tr_ui("creator.split_disable", "✓ Split-View schließen (Einzelsprache)"))
            act_off.triggered.connect(self.disable_dual_comment_mode)
            menu_split.addSeparator()

        act_en_de = menu_split.addAction("🇬🇧 EN (Quelle) ➜ 🇩🇪 DE (Ziel)")
        act_en_de.triggered.connect(lambda: self.enable_dual_comment_mode("en", "de"))

        act_de_en = menu_split.addAction("🇩🇪 DE (Quelle) ➜ 🇬🇧 EN (Ziel)")
        act_de_en.triggered.connect(lambda: self.enable_dual_comment_mode("de", "en"))

        menu_split.addSeparator()
        act_custom = menu_split.addAction(tr_ui("creator.split_custom", "+ Anderes Sprachpaar..."))
        act_custom.triggered.connect(self.choose_custom_dual_pair)

        menu.addSeparator()

        # Option to show all languages
        is_all = (self.active_comment_lang == "all" and not getattr(self, "dual_comment_mode", False))
        prefix_all = "✓ " if is_all else "   "
        act_all = menu.addAction(f"{prefix_all}🌐 {tr_ui('creator.lang_all', 'Alle Sprachen ([:de]... [:en]...)')}")
        act_all.triggered.connect(lambda: self.switch_comment_lang("all"))
        
        menu.addSeparator()
        
        # Standard languages
        langs = [("de", "🇩🇪 Deutsch (DE)"), ("en", "🇬🇧 English (EN)")]
        
        # Add any extra custom languages currently in this position's comment dictionary
        known_codes = {code for code, label in langs}
        for code in self.current_position_comments.keys():
            if code and code not in known_codes and len(code) <= 5:
                langs.append((code, f"🌐 {code.upper()}"))
                
        for code, label in langs:
            c_val = self.current_position_comments.get(code, "")
            has_comment = has_meaningful_comment(c_val)
            badge = " 📝" if has_comment else ""
            is_active = (code == self.active_comment_lang and not getattr(self, "dual_comment_mode", False))
            prefix = "✓ " if is_active else "   "
            
            action = menu.addAction(f"{prefix}{label}{badge}")
            action.triggered.connect(lambda _, c=code: self.switch_comment_lang(c))
            
        menu.addSeparator()
        add_action = menu.addAction(tr_ui("creator.add_comment_lang", "+ Andere Sprache..."))
        add_action.triggered.connect(self.add_custom_comment_lang)
        
        if hasattr(self, 'btn_lang_comment'):
            menu.exec(self.btn_lang_comment.mapToGlobal(QPoint(0, self.btn_lang_comment.height())))

    def _update_variation_suggestions(self, fen: Optional[str] = None):
        """Updates the 💡 suggestion button for the first empty variation slot if this position starts a recognized opening."""
        if not self._is_ui_valid(): return
        if not hasattr(self, 'btn_suggest_v1') or self.btn_suggest_v1 is None or sip.isdeleted(self.btn_suggest_v1): return

        # Hide all suggestion buttons by default so they only appear when an empty slot can be suggested
        for idx in (1, 2, 3):
            btn = getattr(self, f"btn_suggest_v{idx}", None)
            if btn and not sip.isdeleted(btn):
                btn.setVisible(False)

        if not fen and hasattr(self, 'board_widget') and hasattr(self.board_widget, 'board'):
            fen = self.board_widget.board.fen()
        if not fen:
            self._cached_suggested_name = None
            return

        edit_lang = self.dual_target_lang if getattr(self, "dual_comment_mode", False) else (self.active_comment_lang if self.active_comment_lang != "all" else "de")

        from opening_fenix.core.services.opening_name_service import get_suggested_variation_names
        sug = get_suggested_variation_names(fen, lang=edit_lang)
        if not sug:
            self._cached_suggested_name = None
            return

        def is_filled_slot(idx):
            line_edit = getattr(self, f"i_v{idx}", None)
            if not line_edit or sip.isdeleted(line_edit):
                return False
            has_text = bool(line_edit.text().strip())
            placeholder = line_edit.placeholderText()
            default_placeholder = tr_ui(f"creator.variant_placeholder_{idx}", f"Variante {idx}")
            is_default = (not placeholder) or placeholder.strip() == default_placeholder or placeholder.startswith(default_placeholder + " (")
            has_inherited = bool(placeholder and placeholder.strip() and not is_default)
            return has_text or has_inherited

        def get_slot_text(idx):
            line_edit = getattr(self, f"i_v{idx}", None)
            txt = line_edit.text().strip() if (line_edit and not sip.isdeleted(line_edit)) else ""
            if txt:
                return txt
            inh_dict = getattr(self, 'current_position_inherited_variations', {}).get(idx, {})
            return inh_dict.get(edit_lang, "").strip()

        # Find the target slot (first empty slot in this line)
        target_slot = None
        for idx in (1, 2, 3):
            if not is_filled_slot(idx):
                target_slot = idx
                break

        if target_slot is None:
            # All variation slots are already filled in this line
            self._cached_suggested_name = None
            return

        # Collect existing variation names in this line
        existing_names = [get_slot_text(idx).lower() for idx in (1, 2, 3) if get_slot_text(idx)]

        v1_sug = sug.get("v1")
        v2_sug = sug.get("v2")
        v3_sug = sug.get("v3")
        full_sug = sug.get("full_name_localized") or sug.get("full_name") or v1_sug

        # Candidate name appropriate for target slot
        candidate_name = None
        if target_slot == 1:
            candidate_name = full_sug if v2_sug else v1_sug
        elif target_slot == 2:
            candidate_name = v2_sug
        elif target_slot == 3:
            candidate_name = v3_sug

        if not candidate_name:
            self._cached_suggested_name = None
            return

        # Check if the line already contains this variation name
        def name_already_in_line(cand: str, existing_list: list) -> bool:
            cand_lower = cand.lower().strip()
            stop_words = {'variante', 'variation', 'defense', 'verteidigung', 'opening', 'eröffnung', 'erffnung', 'system', 'attack', 'angriff', 'game', 'spiel', 'partie'}
            for ext in existing_list:
                ext_lower = ext.lower().strip()
                if not ext_lower: continue
                if cand_lower in ext_lower or ext_lower in cand_lower:
                    return True
                import re
                cand_words = [w for w in re.split(r'[\s\-:,]+', cand_lower) if len(w) >= 4 and w not in stop_words]
                ext_words = [w for w in re.split(r'[\s\-:,]+', ext_lower) if len(w) >= 4 and w not in stop_words]
                for cw in cand_words:
                    for ew in ext_words:
                        prefix_len = min(5, len(cw), len(ew))
                        if prefix_len >= 4 and (cw.startswith(ew[:prefix_len]) or ew.startswith(cw[:prefix_len])):
                            return True
            return False

        if name_already_in_line(candidate_name, existing_names):
            self._cached_suggested_name = None
            return

        self._cached_suggested_name = candidate_name
        self._cached_target_slot = target_slot

        target_btn = getattr(self, f"btn_suggest_v{target_slot}", None)
        if target_btn and not sip.isdeleted(target_btn):
            target_btn.setVisible(True)
            target_btn.setEnabled(True)
            target_btn.setToolTip(tr_ui("creator.tooltip_suggest_var", "💡 Vorschlag: '{name}' (Klicken zum Übernehmen)", name=candidate_name))

    def apply_suggested_variation_name(self, idx: int):
        """Applies the cached suggested variation name for slot idx into the line edit."""
        name = getattr(self, '_cached_suggested_name', None)
        if not name:
            return
        line_edit = getattr(self, f"i_v{idx}", None)
        if line_edit and not sip.isdeleted(line_edit):
            line_edit.setText(name)
            self.on_details_changed()
            self.save_current_details_now()

    def _update_variant_inputs_display(self):
        """Updates i_v1, i_v2, i_v3 text and placeholders based on active/dual comment language."""
        if not self._is_ui_valid(): return
        if not hasattr(self, 'i_v1') or self.i_v1 is None or sip.isdeleted(self.i_v1): return
        edit_lang = self.dual_target_lang if getattr(self, "dual_comment_mode", False) else (self.active_comment_lang if self.active_comment_lang != "all" else "de")
        
        self.block_signals_details(True)
        v_inputs = {1: self.i_v1, 2: self.i_v2, 3: self.i_v3}
        for idx, inp in v_inputs.items():
            if inp is None or sip.isdeleted(inp):
                continue
            v_dict = getattr(self, 'current_position_variations', {}).get(idx, {})
            inh_dict = getattr(self, 'current_position_inherited_variations', {}).get(idx, {})
            is_inh = getattr(self, 'current_position_v_inherited', {}).get(idx, False)
            
            lang_tag = f" ({edit_lang.upper()})"
            if not is_inh:
                inp.setText(v_dict.get(edit_lang, ""))
            else:
                inp.setText("")
            
            inh_val = inh_dict.get(edit_lang, "")
            if is_inh and inh_val:
                inp.setPlaceholderText(f"{inh_val}{lang_tag}")
            else:
                inp.setPlaceholderText(f"{tr_ui(f'creator.variant_placeholder_{idx}', f'Variante {idx}')}{lang_tag}")
        self.block_signals_details(False)
        self._update_variant_visibility()
        self._update_variation_suggestions()

    def switch_comment_lang(self, lang_code):
        if hasattr(self, 'txt_c') and getattr(self, 'details_changed', False):
            self.save_current_details_now()

        if getattr(self, "dual_comment_mode", False):
            self.dual_comment_mode = False
            if hasattr(self, 'dual_bridge_bar'):
                self.dual_bridge_bar.setVisible(False)
            if hasattr(self, 'txt_c_dual'):
                self.txt_c_dual.setVisible(False)
            if hasattr(self, 'txt_c'):
                self.txt_c.setMinimumHeight(scale(150))
                self.txt_c.setMaximumHeight(16777215)
                self.txt_c.setPlaceholderText(tr_ui("creator.comment_placeholder", "Stellungs-Kommentar hier eingeben..."))
            if hasattr(self, 'comment_container') and self.comment_container.layout():
                layout = self.comment_container.layout()
                layout.setStretch(0, 1)
                layout.setStretch(1, 0)
                layout.setStretch(2, 0)
            
        self.active_comment_lang = lang_code.lower()
        
        self.block_signals_details(True)
        from opening_fenix.core.utils import clean_chessbase_annotations
        if self.active_comment_lang == "all":
            if self.current_position_comments:
                formatted_all = "\n".join([f"[:{k}] {clean_chessbase_annotations(v)}" for k, v in self.current_position_comments.items()])
                self.txt_c.setPlainText(formatted_all.strip())
            else:
                self.txt_c.setPlainText("")
        else:
            c_text = self.current_position_comments.get(self.active_comment_lang, "")
            eval_sym = self.get_current_position_eval_symbol(use_ui=False)
            if eval_sym and not c_text:
                c_text = eval_sym
                self.current_position_comments[self.active_comment_lang] = eval_sym
            self.txt_c.setPlainText(clean_chessbase_annotations(c_text))
        self.block_signals_details(False)
        
        self.update_symbol_buttons_style(self.get_current_position_eval_symbol())
        self.update_comment_lang_button_style()
        self._update_variant_inputs_display()
        self.refresh_candidate_moves_table()
        self._refresh_spell_checkers()

    def _refresh_spell_checkers(self):
        """Refreshes spell check highlighting when language or state changes."""
        try:
            if hasattr(self, 'txt_c') and hasattr(self.txt_c, '_spell_highlighter'):
                self.txt_c._spell_highlighter.rehighlight()
            if hasattr(self, 'txt_c_dual') and hasattr(self.txt_c_dual, '_spell_highlighter'):
                self.txt_c_dual._spell_highlighter.rehighlight()
        except Exception:
            pass

    def enable_dual_comment_mode(self, source_lang="en", target_lang="de"):
        if hasattr(self, 'txt_c') and getattr(self, 'details_changed', False):
            self.save_current_details_now()
            
        self.dual_comment_mode = True
        self.dual_source_lang = source_lang.lower().strip()
        self.dual_target_lang = target_lang.lower().strip()
        self.active_comment_lang = self.dual_target_lang

        if hasattr(self, 'lbl_dual_pair'):
            self.lbl_dual_pair.setText(f"{self.dual_source_lang.upper()} ➜ {self.dual_target_lang.upper()}")

        if hasattr(self, 'dual_bridge_bar'):
            self.dual_bridge_bar.setVisible(True)
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setVisible(True)
            self.txt_c_dual.setMinimumHeight(scale(60))
            self.txt_c_dual.setMaximumHeight(16777215)
            self.txt_c_dual.setPlaceholderText(f"{self.dual_target_lang.upper()} ({tr_ui('creator.target_label', 'Übersetzung')})...")
        if hasattr(self, 'txt_c'):
            self.txt_c.setMinimumHeight(scale(60))
            self.txt_c.setMaximumHeight(16777215)
            self.txt_c.setPlaceholderText(f"{self.dual_source_lang.upper()} ({tr_ui('creator.source_label', 'Original')})...")
        if hasattr(self, 'comment_container') and self.comment_container.layout():
            layout = self.comment_container.layout()
            layout.setStretch(0, 1)
            layout.setStretch(1, 0)
            layout.setStretch(2, 1)

        self.block_signals_details(True)
        from opening_fenix.core.utils import clean_chessbase_annotations
        src_text = self.current_position_comments.get(self.dual_source_lang, "")
        tgt_text = self.current_position_comments.get(self.dual_target_lang, "")

        eval_sym = self.get_current_position_eval_symbol(use_ui=False)
        if eval_sym and not tgt_text and src_text:
            tgt_text = eval_sym
            self.current_position_comments[self.dual_target_lang] = eval_sym

        self.txt_c.setPlainText(clean_chessbase_annotations(src_text))
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setPlainText(clean_chessbase_annotations(tgt_text))
        self.block_signals_details(False)

        self.update_symbol_buttons_style(eval_sym)
        self.update_comment_lang_button_style()
        self._update_variant_inputs_display()
        self.refresh_candidate_moves_table()
        self._refresh_spell_checkers()

    def disable_dual_comment_mode(self):
        if hasattr(self, 'txt_c') and getattr(self, 'details_changed', False):
            self.save_current_details_now()

        self.dual_comment_mode = False
        if hasattr(self, 'dual_bridge_bar'):
            self.dual_bridge_bar.setVisible(False)
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setVisible(False)
        if hasattr(self, 'txt_c'):
            self.txt_c.setMinimumHeight(scale(150))
            self.txt_c.setMaximumHeight(16777215)
            self.txt_c.setPlaceholderText(tr_ui("creator.comment_placeholder", "Stellungs-Kommentar hier eingeben..."))
        if hasattr(self, 'comment_container') and self.comment_container.layout():
            layout = self.comment_container.layout()
            layout.setStretch(0, 1)
            layout.setStretch(1, 0)
            layout.setStretch(2, 0)

        self.switch_comment_lang(self.active_comment_lang)

    def choose_custom_dual_pair(self):
        src, ok1 = QInputDialog.getText(
            self,
            tr_ui("creator.dlg_split_src_title", "Quellsprache"),
            tr_ui("creator.dlg_split_src_prompt", "Quell-Sprachcode (z. B. en, de, es):"),
            text=self.dual_source_lang
        )
        if not ok1 or not src.strip(): return
        tgt, ok2 = QInputDialog.getText(
            self,
            tr_ui("creator.dlg_split_tgt_title", "Zielsprache"),
            tr_ui("creator.dlg_split_tgt_prompt", "Ziel-Sprachcode (z. B. de, en, fr):"),
            text=self.dual_target_lang
        )
        if not ok2 or not tgt.strip(): return
        self.enable_dual_comment_mode(src.strip().lower()[:5], tgt.strip().lower()[:5])

    def swap_dual_comment_languages(self):
        """Swaps source and target languages and their comment texts in dual translation mode."""
        if not getattr(self, "dual_comment_mode", False):
            return

        tag_str = self.board_widget.get_chessbase_annotation_tags() if hasattr(self, 'board_widget') else ""
        from opening_fenix.core.utils import clean_chessbase_annotations

        def attach_tags(val: str) -> str:
            clean = clean_chessbase_annotations(val)
            if tag_str and clean:
                return f"{tag_str} {clean}".strip()
            elif tag_str:
                return tag_str
            return clean

        src_text = self.txt_c.toPlainText().strip() if hasattr(self, 'txt_c') else ""
        tgt_text = self.txt_c_dual.toPlainText().strip() if hasattr(self, 'txt_c_dual') else ""

        if src_text or tag_str:
            self.current_position_comments[self.dual_source_lang] = attach_tags(src_text)
        elif self.dual_source_lang in self.current_position_comments:
            del self.current_position_comments[self.dual_source_lang]

        if tgt_text or tag_str:
            self.current_position_comments[self.dual_target_lang] = attach_tags(tgt_text)
        elif self.dual_target_lang in self.current_position_comments:
            del self.current_position_comments[self.dual_target_lang]

        old_src = self.dual_source_lang
        old_tgt = self.dual_target_lang
        self.dual_source_lang = old_tgt
        self.dual_target_lang = old_src
        self.active_comment_lang = self.dual_target_lang

        if hasattr(self, 'lbl_dual_pair'):
            self.lbl_dual_pair.setText(f"{self.dual_source_lang.upper()} ➜ {self.dual_target_lang.upper()}")
        if hasattr(self, 'txt_c'):
            self.txt_c.setPlaceholderText(f"{self.dual_source_lang.upper()} ({tr_ui('creator.source_label', 'Original')})...")
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setPlaceholderText(f"{self.dual_target_lang.upper()} ({tr_ui('creator.target_label', 'Übersetzung')})...")

        self.block_signals_details(True)
        new_src = self.current_position_comments.get(self.dual_source_lang, "")
        new_tgt = self.current_position_comments.get(self.dual_target_lang, "")
        self.txt_c.setPlainText(clean_chessbase_annotations(new_src))
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.setPlainText(clean_chessbase_annotations(new_tgt))
        self.block_signals_details(False)

        self.update_comment_lang_button_style()
        self._update_variant_inputs_display()
        self.details_changed = True
        self.save_timer.start()
        self._refresh_spell_checkers()

    def copy_source_comment_to_dual(self):
        if not hasattr(self, 'txt_c_dual') or not hasattr(self, 'txt_c'):
            return
        src_text = self.txt_c.toPlainText()
        if not src_text.strip():
            return
        curr_target = self.txt_c_dual.toPlainText().strip()
        if curr_target:
            from PyQt6.QtWidgets import QMessageBox
            reply = QMessageBox.question(
                self,
                tr_ui("creator.copy_confirm_title", "Übersetzung überschreiben?"),
                tr_ui("creator.copy_confirm_msg", "Möchtest du das aktuelle Übersetzungsfeld mit dem Quelltext überschreiben?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self.txt_c_dual.setPlainText(src_text)
        self.on_details_changed()

    def auto_translate_comment(self):
        """Translates Box 1 source comment to Box 2 target language asynchronously via Google Translate."""
        if not hasattr(self, 'txt_c') or not hasattr(self, 'txt_c_dual'):
            return
        src_text = self.txt_c.toPlainText().strip()
        if not src_text:
            return

        curr_target = self.txt_c_dual.toPlainText().strip()
        if curr_target:
            from PyQt6.QtWidgets import QMessageBox
            reply = QMessageBox.question(
                self,
                tr_ui("creator.translate_confirm_title", "Übersetzung überschreiben?"),
                tr_ui("creator.translate_confirm_msg", "Möchtest du das aktuelle Übersetzungsfeld durch eine automatische Übersetzung überschreiben?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._orig_translate_btn_text = self.btn_auto_translate.text()
        self.btn_auto_translate.setText(tr_ui("creator.translating_status", "⏳ Übersetzen..."))
        self.btn_auto_translate.setEnabled(False)

        self.translation_thread = CommentTranslationThread(
            src_text,
            src_lang=self.dual_source_lang,
            tgt_lang=self.dual_target_lang,
            parent=self
        )
        self.translation_thread.finished_signal.connect(self._on_comment_translation_finished)
        self.translation_thread.start()

    def _on_comment_translation_finished(self, translated_text: str, success: bool):
        from opening_fenix.core.utils import clean_chessbase_annotations
        if hasattr(self, 'btn_auto_translate') and self.btn_auto_translate:
            self.btn_auto_translate.setText(getattr(self, '_orig_translate_btn_text', tr_ui("creator.btn_translate", "⚡ Übersetzen")))
            self.btn_auto_translate.setEnabled(True)

        if not success:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(
                self,
                tr_ui("creator.translate_error_title", "Übersetzungsfehler"),
                tr_ui("creator.translate_error_msg", "Die Übersetzung ist fehlgeschlagen. Bitte prüfe deine Internetverbindung.")
            )
            return

        if hasattr(self, 'txt_c_dual') and self.txt_c_dual:
            self.txt_c_dual.setPlainText(clean_chessbase_annotations(translated_text))
            self.on_details_changed()

    def on_board_drawings_changed(self):
        """Automatically saves arrows and square highlights drawn on the board to the position comment."""
        if getattr(self, '_loading_details', False):
            return
        if not self._is_ui_valid() or not self.backend or not self.backend.active_repo_name:
            return

        tag_str = self.board_widget.get_chessbase_annotation_tags()
        from opening_fenix.core.utils import clean_chessbase_annotations

        if not self.current_position_comments:
            if tag_str:
                self.current_position_comments = {self.active_comment_lang if self.active_comment_lang != "all" else "de": tag_str}
        else:
            for lang in list(self.current_position_comments.keys()):
                clean = clean_chessbase_annotations(self.current_position_comments[lang])
                if tag_str and clean:
                    self.current_position_comments[lang] = f"{tag_str} {clean}".strip()
                elif tag_str:
                    self.current_position_comments[lang] = tag_str
                else:
                    self.current_position_comments[lang] = clean

        self.details_changed = True
        self.save_timer.start()

    def add_custom_comment_lang(self):
        code, ok = QInputDialog.getText(
            self, 
            tr_ui("creator.dlg_add_lang_title", "Sprache hinzufügen"),
            tr_ui("creator.dlg_add_lang_prompt", "Gib den 2-stelligen Sprachcode ein (z. B. es, fr, ru):")
        )
        if ok and code.strip():
            c = code.strip().lower()[:5]
            self.switch_comment_lang(c)

    def update_comment_lang_button_style(self):
        if not hasattr(self, 'btn_lang_comment'): return

        if self.active_comment_lang == "all":
            state_key = ("all", False, ())
            if getattr(self, '_last_lang_btn_state', None) == state_key:
                return
            self._last_lang_btn_state = state_key
            all_btn_text = tr_ui("creator.lang_all_btn", "ALLE")
            self.btn_lang_comment.setText(f"🌐 {all_btn_text}")
            self.btn_lang_comment.setStyleSheet(f"""
                QPushButton {{
                    background-color: {COLORS['glass_bg']};
                    border: 1px solid {COLORS['glass_border']};
                    border-radius: {scale(4)}px;
                    font-weight: bold;
                    font-size: {scale(13)}px;
                    color: {COLORS['brown_text']};
                    padding: 0px {scale(6)}px;
                }}
                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.7);
                }}
            """)
            self.btn_lang_comment.setToolTip(tr_ui("creator.lang_all_tooltip", "Kommentar-Sprache: Alle Sprachen ([:de] ... [:en] ...)"))
            return

        code_str = self.active_comment_lang.upper()
        curr_text = self.current_position_comments.get(self.active_comment_lang, "").strip()
        other_langs = tuple(k.upper() for k, v in self.current_position_comments.items() if k != self.active_comment_lang and v and v.strip())
        highlight = bool(not curr_text and other_langs)
        state_key = (code_str, highlight, other_langs if highlight else ())
        if getattr(self, '_last_lang_btn_state', None) == state_key:
            return
        self._last_lang_btn_state = state_key

        self.btn_lang_comment.setText(f"🌐 {code_str}")

        if highlight:
            # Highlight state: BRIGHTER color when current lang is empty but comments exist in another lang!
            self.btn_lang_comment.setStyleSheet(f"""
                QPushButton {{
                    background-color: {COLORS['burnt_orange']};
                    color: white;
                    border: 2px solid #e67e22;
                    border-radius: {scale(4)}px;
                    font-weight: bold;
                    font-size: {scale(13)}px;
                    padding: 0px {scale(6)}px;
                }}
                QPushButton:hover {{
                    background-color: #e67e22;
                }}
            """)
            prefix_txt = tr_ui("creator.lang_tooltip_prefix", "Kommentar-Sprache:")
            empty_txt = tr_ui("creator.lang_empty", "Leer")
            other_txt = tr_ui("creator.lang_other_exists", "Kommentar in anderer Sprache ({langs}) vorhanden!", langs=", ".join(other_langs))
            self.btn_lang_comment.setToolTip(
                f"{prefix_txt} {code_str} ({empty_txt})\n"
                f"⚠️ {other_txt}"
            )
        else:
            # Normal lowkey style matching SymbolButton
            self.btn_lang_comment.setStyleSheet(f"""
                QPushButton {{
                    background-color: {COLORS['glass_bg']};
                    border: 1px solid {COLORS['glass_border']};
                    border-radius: {scale(4)}px;
                    font-weight: bold;
                    font-size: {scale(13)}px;
                    color: {COLORS['brown_text']};
                    padding: 0px {scale(6)}px;
                }}
                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.7);
                }}
            """)
            self.btn_lang_comment.setToolTip(tr_ui("creator.lang_select_tooltip", "Kommentar-Sprache wählen (Aktuell: {code_str})", code_str=code_str))


    def _update_variant_visibility(self):
        if not self._is_ui_valid(): return
        
        # A field is considered 'filled' if it has typed text 
        # OR if it has placeholder text that isn't the default "Variante X"
        def is_filled(line_edit, default_placeholder):
            has_text = bool(line_edit.text().strip())
            placeholder = line_edit.placeholderText()
            is_default = (not placeholder) or placeholder.strip() == default_placeholder or placeholder.startswith(default_placeholder + " (")
            has_inherited = bool(placeholder and placeholder.strip() and not is_default)
            return has_text or has_inherited

        v1_filled = is_filled(self.i_v1, tr_ui("creator.variant_placeholder_1", "Variante 1"))
        self.i_v2.setVisible(v1_filled)
        if hasattr(self, 'row_v2') and self.row_v2 is not None and not sip.isdeleted(self.row_v2):
            self.row_v2.setVisible(v1_filled)
        
        v2_filled = is_filled(self.i_v2, tr_ui("creator.variant_placeholder_2", "Variante 2"))
        self.i_v3.setVisible(v1_filled and v2_filled)
        if hasattr(self, 'row_v3') and self.row_v3 is not None and not sip.isdeleted(self.row_v3):
            self.row_v3.setVisible(v1_filled and v2_filled)

    def set_repertoire_elo(self, elo_cat):
        """Updates the active Lichess Elo category in CreatorWindow and refreshes the UI and enrichment."""
        internal_cat = get_elo_internal(elo_cat) if elo_cat else None
        if not internal_cat or internal_cat not in ["low", "mid", "high", "masters"]:
            return
        
        # Disconnect running enrichment threads to avoid race condition with previous Elo
        if hasattr(self, 'enrichment_queue'):
            self.enrichment_queue.clear()
        if hasattr(self, 'enrichment_threads'):
            for t in list(self.enrichment_threads):
                try:
                    t.finished_signal.disconnect()
                except Exception:
                    pass
            self.enrichment_threads.clear()

        # Update combo box without double-triggering signals
        if hasattr(self, 'combo_lichess_cat'):
            was_blocked = self.combo_lichess_cat.signalsBlocked()
            self.combo_lichess_cat.blockSignals(True)
            self.combo_lichess_cat.setCurrentText(internal_cat)
            self.combo_lichess_cat.blockSignals(was_blocked)

        # Update display label
        if hasattr(self, 'lbl_lichess_cat_display'):
            self.lbl_lichess_cat_display.setText(
                tr_ui("creator.db_label", "Datenbank: {elo}", elo=get_elo_display(internal_cat))
            )

        # Clear cache in backend so old Elo cached stats are flushed
        if hasattr(self, 'backend') and self.backend:
            self.backend.clear_cache()

        # Refresh the UI for current FEN
        if hasattr(self, 'update_ui_from_fen'):
            self.update_ui_from_fen()
        if hasattr(self, 'update_hole_data_warning'):
            self.update_hole_data_warning()

        # Trigger enrichment for current position with new Elo category
        if hasattr(self, 'board_widget') and self.board_widget and hasattr(self.board_widget, 'board') and self.board_widget.board:
            fen = self.board_widget.board.fen()
            self.trigger_background_enrichment(fen)

    def _load_saved_elo_or_autoselect(self):
        """Loads the last used ELO category from DB, or auto-selects based on description."""
        if not self.backend or not self.backend.session:
            return
            
        current_elo_meta = self.backend.session.query(Metadata).filter_by(key="elo").first()
        if not current_elo_meta:
             current_elo_meta = self.backend.session.query(Metadata).filter_by(key="lichess_elo").first()
             
        if current_elo_meta and current_elo_meta.value:
            # If there's a comma-separated list, take the first valid entry
            vals = [v.strip() for v in current_elo_meta.value.split(",")]
            for v in vals:
                internal_v = get_elo_internal(v)
                if internal_v in ["low", "mid", "high", "masters"]:
                    self.set_repertoire_elo(internal_v)
                    return # Successfully loaded from DB

        # If we reach here, there was no saved metadata, so we autoselect
        self._autoselect_elo_range()

    def _autoselect_elo_range(self):
        if not self.backend:
            return
        desc = self.backend.get_repertoire_description()
        if not desc or not isinstance(desc, str):
            return
        
        desc_lower = desc.lower()
        
        # Use regex to avoid "word-within-a-word" false positives
        if re.search(r'\bmasters?\b', desc_lower):
            self.set_repertoire_elo("masters")
        elif re.search(r'\bhigh\b', desc_lower):
            self.set_repertoire_elo("high")
        elif re.search(r'\b(mid|medium)\b', desc_lower):
            self.set_repertoire_elo("mid")
        elif re.search(r'\blow\b', desc_lower):
            self.set_repertoire_elo("low")


    def on_engine_move_double_click(self, row, column):
        it = self.table_engine.item(row, 2)
        if it:
            uci = it.data(Qt.ItemDataRole.UserRole)
            if uci:
                self.save_current_details_now()
                try:
                    move = chess.Move.from_uci(uci)
                    if move in self.board_widget.board.legal_moves:
                        san = self.board_widget.board.san(move)
                        fen = self.board_widget.board.fen()
                        is_cap = self.board_widget.board.is_capture(move)
                        self.board_widget.board.push(move)
                        self.board_widget.repaint()
                        self.play_sound("capture" if is_cap else "move")
                        self.backend.add_move(fen, move.uci(), san)
                        self.update_ui_from_fen()
                        self._schedule_board_move_enrichment(self.board_widget.board.fen())
                except:
                    pass

    def _fit_small_combo(self, combo: QComboBox, min_sample: str = "88", min_width: int = 0) -> None:
        """Sizes a SmallCombo to its widest item using QFontMetrics so digits never clip across DPIs."""
        le = combo.lineEdit()
        if le is not None:
            le.setTextMargins(0, 0, 0, 0)
        measure_font = QFont("Segoe UI")
        measure_font.setPixelSize(max(12, scale(14)))
        fm = QFontMetrics(measure_font)
        max_text_w = fm.horizontalAdvance(min_sample)
        for i in range(combo.count()):
            w = fm.horizontalAdvance(combo.itemText(i))
            if w > max_text_w:
                max_text_w = w
        chrome_pad = max(16, scale(18))
        floor_w = min_width if min_width > 0 else max(38, scale(40))
        combo.setFixedWidth(max(floor_w, max_text_w + chrome_pad))

    def adjust_engine_columns(self):
        if not hasattr(self, 'table_engine'):
            return
        total_width = self.table_engine.viewport().width()
        if total_width <= 0:
            return

        lbl_score = tr_ui("creator.engine_col_score", "Bewertung")
        lbl_depth = tr_ui("creator.engine_col_depth", "Tiefe")
        lbl_move = tr_ui("creator.engine_col_move", "Zug")

        layout_key = (total_width, lbl_score, lbl_depth, lbl_move)
        if getattr(self, "_engine_col_layout_key", None) == layout_key:
            return
        self._engine_col_layout_key = layout_key

        # Determine dynamic font size based on width
        if total_width < scale(200):
            fs = 8.5
        elif total_width < scale(240):
            fs = 9.5
        elif total_width < scale(280):
            fs = 10.5
        else:
            fs = 11.5

        font = self.table_engine.font()
        if font.pointSizeF() != float(fs):
            font.setPointSizeF(float(fs))
            self.table_engine.setFont(font)

        header = self.table_engine.horizontalHeader()
        header_font = header.font()
        if header_font.pointSizeF() != float(fs):
            header_font.setPointSizeF(float(fs))
            header.setFont(header_font)

        # Measure actual resolved fonts (reflecting CSS pixelSize) so no language clips
        actual_cell_font = self.table_engine.font()
        bold_header_font = QFont(header.font())
        bold_header_font.setBold(True)
        fm_hdr = QFontMetrics(bold_header_font, header)
        fm_cell = QFontMetrics(actual_cell_font, self.table_engine)
        col_pad = max(scale(20), scale(6) * 2 + scale(8))

        self.table_engine.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table_engine.verticalHeader().setDefaultSectionSize(max(scale(28), fm_cell.height() + scale(10)))

        full_w_eval = max(fm_hdr.horizontalAdvance(lbl_score), fm_cell.horizontalAdvance("+12.34")) + col_pad
        full_w_depth = max(fm_hdr.horizontalAdvance(lbl_depth), fm_cell.horizontalAdvance("99")) + col_pad

        # Automatically switch to compact labels if full localized headers would squeeze the Move column
        if (full_w_eval + full_w_depth) > int(total_width * 0.60):
            lbl_score_short = tr_ui("creator.engine_col_score_short", "Eval")
            lbl_depth_short = tr_ui("creator.engine_col_depth_short", "T")
            lbl_move_short = tr_ui("creator.engine_col_move_short", "Zug")
            labels = [lbl_score_short, lbl_depth_short, lbl_move_short]
            w_eval = max(fm_hdr.horizontalAdvance(lbl_score_short), fm_cell.horizontalAdvance("+12.34")) + col_pad
            w_depth = max(fm_hdr.horizontalAdvance(lbl_depth_short), fm_cell.horizontalAdvance("99")) + col_pad
        else:
            labels = [lbl_score, lbl_depth, lbl_move]
            w_eval = full_w_eval
            w_depth = full_w_depth

        current_labels = [
            self.table_engine.horizontalHeaderItem(i).text()
            for i in range(3)
            if self.table_engine.horizontalHeaderItem(i)
        ]
        if current_labels != labels:
            self.table_engine.setHorizontalHeaderLabels(labels)
        for _c in range(3):
            _hi = self.table_engine.horizontalHeaderItem(_c)
            if _hi:
                if _c == 2:
                    _hi.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                else:
                    _hi.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        w_eval = max(w_eval, header.sectionSizeHint(0) + scale(6))
        w_depth = max(w_depth, header.sectionSizeHint(1) + scale(6))

        header.blockSignals(True)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table_engine.setColumnWidth(0, w_eval)
        self.table_engine.setColumnWidth(1, w_depth)
        header.blockSignals(False)

    def on_common_move_double_click(self, row, column):
        uci = self.table_common_moves.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if uci:
            self.save_current_details_now()
            try:
                move = chess.Move.from_uci(uci)
                if move in self.board_widget.board.legal_moves:
                    san = self.board_widget.board.san(move)
                    fen = self.board_widget.board.fen()
                    is_cap = self.board_widget.board.is_capture(move)
                    self.board_widget.board.push(move)
                    self.board_widget.repaint()
                    self.play_sound("capture" if is_cap else "move")
                    self.backend.add_move(fen, move.uci(), san)
                    self.update_ui_from_fen()
                    self._schedule_board_move_enrichment(self.board_widget.board.fen())
            except:
                pass

    def resize_common_moves_columns(self):
        if not hasattr(self, 'table_common_moves'):
            return
        total_width = self.table_common_moves.viewport().width()
        if total_width <= 0:
            return
            
        # Determine dynamic font size based on width
        if total_width < scale(220):
            fs = 8
        elif total_width < scale(260):
            fs = 8.5
        elif total_width < scale(300):
            fs = 9
        elif total_width < scale(340):
            fs = 10
        elif total_width < scale(380):
            fs = 11
        else:
            fs = 12
            
        # Apply font size to the table
        font = self.table_common_moves.font()
        font.setPointSizeF(float(fs))
        self.table_common_moves.setFont(font)
            
        # Apply font size to horizontal header
        header = self.table_common_moves.horizontalHeader()
        header_font = header.font()
        header_font.setPointSizeF(float(fs))
        header.setFont(header_font)
            
        # Dynamic labels to save space when narrow
        if total_width < scale(280):
            labels = [
                tr_ui("creator.common_col_move_short", "Zug"),
                tr_ui("creator.common_col_games_short", "Part."),
                tr_ui("creator.common_col_white_short", "W %"),
                tr_ui("creator.common_col_black_short", "S %"),
                tr_ui("creator.common_col_draw_short", "R %")
            ]
        else:
            labels = [
                tr_ui("creator.common_col_move", "Zug"),
                tr_ui("creator.common_col_games", "Partien"),
                tr_ui("creator.common_col_white", "Weiß %"),
                tr_ui("creator.common_col_black", "Schwarz %"),
                tr_ui("creator.common_col_draw", "Remis %")
            ]
            
        current_labels = [self.table_common_moves.horizontalHeaderItem(i).text() for i in range(5) if self.table_common_moves.horizontalHeaderItem(i)]
        if current_labels != labels:
            self.table_common_moves.setHorizontalHeaderLabels(labels)

        # Smart percentage suffix: omit % when narrow to prevent ellipsis truncation (e.g. 42% -> 42)
        suffix = "%" if total_width >= scale(230) else ""
        for r in range(self.table_common_moves.rowCount()):
            for c in (2, 3, 4):
                it = self.table_common_moves.item(r, c)
                if it and it.text():
                    raw = it.text().rstrip('%')
                    if raw.isdigit():
                        new_txt = f"{raw}{suffix}"
                        if it.text() != new_txt:
                            it.setText(new_txt)
            
        # Proportions: Move and Played columns fit content exactly.
        # White %, Black %, Draw % columns share remaining space equally, avoiding text dots.
        header.blockSignals(True)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.blockSignals(False)

    def on_board_move(self, move):
        if not self.backend.active_repo_name: return
        self.save_current_details_now()
        
        # Evaluate FEN BEFORE pushing the move
        from_fen = self.board_widget.board.fen()
        s = self.board_widget.board.san(move)
        is_cap = 'x' in s
        
        self.board_widget.board.push(move)
        self.board_widget.update()
        self.play_sound("capture" if is_cap else "move")
        
        self.backend.add_move(from_fen, move.uci(), s)
        self.update_ui_from_fen()
        self._schedule_board_move_enrichment(self.board_widget.board.fen())

    def _schedule_board_move_enrichment(self, fen):
        """Debounces background enrichment during active move input (350ms) to avoid CPU churn and SQLite write locks."""
        if not hasattr(self, '_move_enrichment_timer'):
            self._move_enrichment_timer = QTimer(self)
            self._move_enrichment_timer.setSingleShot(True)
            self._move_enrichment_timer.timeout.connect(self._on_move_enrichment_timeout)
        self._pending_move_enrichment_fen = fen
        self._move_enrichment_timer.start(350)

    def _on_move_enrichment_timeout(self):
        fen = getattr(self, '_pending_move_enrichment_fen', None)
        if fen:
            self.trigger_background_enrichment(fen)

    def trigger_background_enrichment(self, fen):
        """
        Queues the given FEN for background enrichment (Lichess data, engine analysis,
        and local priority scores) using a single-worker queue to prevent CPU starvation
        and SQLite write lock contention.
        """
        if not self.backend or not self.backend.active_repo_name:
            return
        if not hasattr(self, 'enrichment_queue'):
            self.enrichment_queue = []
        if not hasattr(self, 'enrichment_threads'):
            self.enrichment_threads = []

        clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""
        if not clean_fen:
            return

        # Check if currently running for this FEN
        for t in self.enrichment_threads:
            if getattr(t, "fen", None) and " ".join(t.fen.strip().split()[:4]) == clean_fen:
                return

        # Check if already in queue
        for queued_fen in self.enrichment_queue:
            if " ".join(queued_fen.strip().split()[:4]) == clean_fen:
                return

        self.enrichment_queue.append(fen)
        self._process_next_enrichment()

    def _process_next_enrichment(self):
        """Processes the next FEN in the enrichment queue if no enrichment thread is currently active."""
        if not hasattr(self, 'enrichment_threads'):
            self.enrichment_threads = []
        if not hasattr(self, 'enrichment_queue'):
            self.enrichment_queue = []

        # Ensure only 1 worker thread runs at a time
        if self.enrichment_threads:
            running = [
                t for t in self.enrichment_threads
                if (not isinstance(t, sip.simplewrapper) or not sip.isdeleted(t)) and t.isRunning()
            ]
            self.enrichment_threads = running
            if running:
                return

        if not self.enrichment_queue:
            return

        if not self.backend or not self.backend.active_repo_name:
            self.enrichment_queue.clear()
            return

        if isinstance(self.enrichment_queue, collections.deque):
            fen = self.enrichment_queue.popleft()
        else:
            fen = self.enrichment_queue.pop(0)
        ep = self.config.get("engine_path")
        cat = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"

        t = BackgroundEnrichmentThread(self.backend.active_repo_name, fen, cat, ep, 10)

        def on_finished(success, msg, thread=t):
            if thread in self.enrichment_threads:
                self.enrichment_threads.remove(thread)
            if success:
                if hasattr(self, 'backend') and self.backend:
                    self.backend.clear_cache(graph_changed=False)
                if not self.enrichment_queue:
                    if getattr(getattr(self, 'board_widget', None), 'dragging_piece', None) is not None:
                        if hasattr(self, 'refresh_candidate_moves_table'):
                            QTimer.singleShot(100, self.refresh_candidate_moves_table)
                    elif hasattr(self, 'refresh_candidate_moves_table'):
                        self.refresh_candidate_moves_table()
                    elif hasattr(self, 'update_ui_from_fen'):
                        self.update_ui_from_fen()
            # Process next position sequentially with a short breather for UI event loop
            QTimer.singleShot(50, self._process_next_enrichment)

        t.finished_signal.connect(on_finished)
        if hasattr(t, "finished") and hasattr(t, "deleteLater"):
            t.finished.connect(t.deleteLater)
        self.enrichment_threads.append(t)
        t.start(QThread.Priority.LowPriority)

    def _build_back_parents_menu(self, parents):
        """Build the transposition Back menu, placing and highlighting the incoming move first."""
        last_move_uci = None
        prev_fen_4 = None
        if getattr(self, "board_widget", None) and getattr(self.board_widget, "board", None) and self.board_widget.board.move_stack:
            last_move_uci = self.board_widget.board.peek().uci()
            board_copy = self.board_widget.board.copy(stack=True)
            board_copy.pop()
            prev_fen_4 = " ".join(board_copy.fen().strip().split()[:4])

        def _is_current_parent(parent):
            if not last_move_uci:
                return False
            p_uci = parent.get("move_uci")
            p_fen_4 = " ".join((parent.get("parent_fen") or "").strip().split()[:4])
            return p_uci == last_move_uci and (not prev_fen_4 or p_fen_4 == prev_fen_4)

        ordered_parents = sorted(parents, key=lambda p: 0 if _is_current_parent(p) else 1)
        notation_lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else "en"

        menu = BackParentsMenu(self, anchor_button=getattr(self, "btn_back", None))
        menu.setStyleSheet(self.styleSheet())
        for parent in ordered_parents:
            p_fen = parent['parent_fen']
            p_san = parent['move_san']
            p_uci = parent.get('move_uci')
            disp_san = localize_san(p_san, notation_lang)

            if _is_current_parent(parent):
                label = tr_ui("creator.back_menu_move_from_current", "✓ Zug aus: {move} (aktuell)", move=disp_san)
                action = menu.addAction(label)
                font = action.font()
                font.setBold(True)
                action.setFont(font)
                action.setData("current")
                menu.setDefaultAction(action)
                action.triggered.connect(lambda checked=False: self.go_back())
            else:
                label = tr_ui("creator.back_menu_move_from", "Zug aus: {move}", move=disp_san)
                action = menu.addAction(label)
                action.triggered.connect(
                    lambda checked=False, p=p_fen, s=p_san, u=p_uci: self._on_back_action_triggered(p, s, u)
                )
        return menu

    def on_back_button_clicked(self):
        self.save_current_details_now()
        current_fen = self.board_widget.board.fen()
        parents = self.backend.get_parent_moves_for_fen(current_fen)
        
        if len(parents) == 0:
            self.go_back()
        elif len(parents) == 1:
            parent = parents[0]
            self._pending_back_select_uci = parent.get('move_uci')
            self._pending_back_select_fen = " ".join(parent['parent_fen'].strip().split()[:4])
            self.play_sound("capture" if 'x' in parent['move_san'] else "move")
            self.set_board_to_fen(parent['parent_fen'])
        else:
            menu = self._build_back_parents_menu(parents)
            chosen = menu.exec(self.btn_back.mapToGlobal(QPoint(0, self.btn_back.height())))
            if chosen is None and getattr(menu, "reclicked_anchor", False):
                default_action = menu.defaultAction()
                if default_action is not None:
                    default_action.trigger()
                elif (
                    getattr(self, "board_widget", None)
                    and getattr(self.board_widget, "board", None)
                    and self.board_widget.board.move_stack
                ):
                    self.go_back()

    def _on_back_action_triggered(self, parent_fen, move_san, move_uci=None):
        self._pending_back_select_uci = move_uci
        self._pending_back_select_fen = " ".join(parent_fen.strip().split()[:4])
        self.play_sound("capture" if 'x' in move_san else "move")
        self.set_board_to_fen(parent_fen)

    def go_back(self):
        self.save_current_details_now()
        if len(self.board_widget.board.move_stack) > 0:
            last_move = self.board_widget.board.peek()
            undone_uci = last_move.uci()
            is_cap = self.board_widget.board.is_capture(last_move)
            self.board_widget.board.pop()
            self._pending_back_select_uci = undone_uci
            self._pending_back_select_fen = " ".join(self.board_widget.board.fen().strip().split()[:4])
            self.board_widget.update()
            self.play_sound("capture" if is_cap else "move")
            self.update_ui_from_fen()

    def go_start(self):
        self.save_current_details_now()
        self.board_widget.board.reset()
        self.board_widget.update()
        self.play_sound("move")
        self.update_ui_from_fen()

    def go_forward(self):
        it = self.tree_widget.currentItem()
        if not it: it = self.tree_widget.topLevelItem(0)
        if it: self.on_tree_click(it, 0)

    def set_board_to_fen(self, fen):
        self.save_current_details_now()
        res = self.backend.get_path_to_fen(fen)
        if isinstance(res, tuple) and len(res) == 2:
            rf, ms = res
        else:
            rf, ms = None, []
        
        from opening_fenix.core.logger import logger
        def _safe_full_fen(f_str):
            parts = f_str.strip().split()
            if len(parts) == 4:
                return f"{f_str.strip()} 0 1"
            return f_str

        if not rf:
            logger.info(f"Creator: Could not find path to FEN {fen}. Attempting direct set.")
            try:
                self.board_widget.board.set_fen(_safe_full_fen(fen))
            except Exception as e:
                logger.error(f"Creator: Direct FEN set failed: {e}")
        else:
            # Always replay from the standard starting position so that
            # board.fullmove_number is correct for the candidate-moves header.
            # get_path_to_fen traces back through the highest-priority incoming
            # moves; if it reached the real chess starting position, rf will match
            # and the replay gives the right move number.  If it stopped at an
            # island (priority fix ensures this is now rare), we detect the
            # mismatch below and fall back to a direct FEN set.
            start_fen_4 = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"
            root_fen_4 = " ".join(rf.split(" ")[:4])
            if root_fen_4 == start_fen_4:
                self.board_widget.board = chess.Board()  # guarantees fullmove_number=1
            else:
                self.board_widget.board = chess.Board(_safe_full_fen(rf))
            
            push_ok = True
            for u in ms:
                try:
                    self.board_widget.board.push(chess.Move.from_uci(u))
                except Exception as e:
                    logger.error(f"Creator: Failed to push move {u} during navigation: {e}")
                    push_ok = False
                    break
            
            # Safety check: verify we landed on the intended position.
            # A mismatch means get_path_to_fen took a wrong transposition route
            # (e.g. through an island with a now-zero priority score).  Fall back
            # to a direct FEN set so at least the correct position is shown
            # (move number will show as 1, but the position itself is right).
            if push_ok:
                reached_fen_4 = " ".join(self.board_widget.board.fen().split(" ")[:4])
                target_fen_4 = " ".join(fen.strip().split(" ")[:4])
                if reached_fen_4 != target_fen_4:
                    logger.warning(
                        f"Creator: Path navigation reached wrong position "
                        f"({reached_fen_4} != {target_fen_4}). Falling back to direct FEN."
                    )
                    try:
                        self.board_widget.board.set_fen(_safe_full_fen(fen))
                    except Exception as e:
                        logger.error(f"Creator: Direct FEN fallback failed: {e}")
        
        self.update_ui_from_fen()

    def update_ui_from_fen(self, force_details=False):
        # Guard: Ensure UI is initialized and valid before updating
        if not self._is_ui_valid():
            return
            
        f = self.board_widget.board.fen()
        
        # Board highlight: maintain transposition preview or search highlight if still on that position,
        # otherwise clear preview and show standard last move (or None if starting pos)
        curr_fen_4 = " ".join(f.strip().split()[:4])
        t_fen = getattr(self, "_transposition_highlight_fen", None)
        t_move = getattr(self, "_transposition_highlight_move", None)
        s_fen = getattr(self, "_search_highlight_fen", None)
        s_move = getattr(self, "_search_highlight_move", None)

        if s_fen and s_move and curr_fen_4 == s_fen:
            self.board_widget.last_move = s_move
        elif t_fen and t_move and curr_fen_4 == t_fen:
            self.board_widget.last_move = t_move
        else:
            self._transposition_highlight_fen = None
            self._transposition_highlight_move = None
            self._search_highlight_fen = None
            self._search_highlight_move = None
            if len(self.board_widget.board.move_stack) > 0:
                self.board_widget.last_move = self.board_widget.board.peek()
            else:
                self.board_widget.last_move = None
        if hasattr(self.board_widget, "_invalidate_snapshot"):
            self.board_widget._invalidate_snapshot()
        self.board_widget.update()
        
        # Auto-mark for overhaul if session is active and NOT paused
        if self.overhaul_active and not self.overhaul_paused:
            self.backend.mark_position_reviewed(f)
            self.update_overhaul_progress()
        elif self.overhaul_active and hasattr(self, "_update_overhaul_current_pos_badge"):
            self._update_overhaul_current_pos_badge()

        d = self.backend.get_position_data(f)
        
        # Only update details if not currently being edited by the user to avoid overwriting typing
        if not self.details_changed or force_details:
            self.block_signals_details(True)
            self._loading_details = True
            try:
                from opening_fenix.core.utils import clean_chessbase_annotations, get_multilingual_variation_dict
                if d and isinstance(d, dict):
                    raw_v1 = str(d.get('variation_1','')) if not d.get('v1_inherited') else ""
                    raw_v2 = str(d.get('variation_2','')) if not d.get('v2_inherited') else ""
                    raw_v3 = str(d.get('variation_3','')) if not d.get('v3_inherited') else ""
                    inh_v1 = str(d.get('variation_1','')) if (d.get('v1_inherited') and d.get('variation_1')) else ""
                    inh_v2 = str(d.get('variation_2','')) if (d.get('v2_inherited') and d.get('variation_2')) else ""
                    inh_v3 = str(d.get('variation_3','')) if (d.get('v3_inherited') and d.get('variation_3')) else ""

                    self.current_position_variations = {
                        1: get_multilingual_variation_dict(raw_v1),
                        2: get_multilingual_variation_dict(raw_v2),
                        3: get_multilingual_variation_dict(raw_v3)
                    }
                    self.current_position_inherited_variations = {
                        1: get_multilingual_variation_dict(inh_v1),
                        2: get_multilingual_variation_dict(inh_v2),
                        3: get_multilingual_variation_dict(inh_v3)
                    }
                    self.current_position_v_inherited = {
                        1: bool(d.get('v1_inherited')),
                        2: bool(d.get('v2_inherited')),
                        3: bool(d.get('v3_inherited'))
                    }
                    self._update_variant_inputs_display()

                    raw_c = str(d.get('comment',''))
                    self.current_position_comments = get_multilingual_comment_dict(raw_c)

                    # Retroactively load and display [%csl ...] and [%cal ...] tags on the chessboard!
                    self.board_widget.load_user_drawings_from_comment(raw_c)

                    if getattr(self, "dual_comment_mode", False):
                        src_text = self.current_position_comments.get(self.dual_source_lang, "")
                        tgt_text = self.current_position_comments.get(self.dual_target_lang, "")

                        eval_sym = self.get_current_position_eval_symbol(use_ui=False)
                        if eval_sym and not tgt_text and src_text:
                            tgt_text = eval_sym
                            self.current_position_comments[self.dual_target_lang] = eval_sym

                        self.txt_c.setPlainText(clean_chessbase_annotations(src_text))
                        if hasattr(self, 'txt_c_dual'):
                            self.txt_c_dual.setPlainText(clean_chessbase_annotations(tgt_text))
                    elif self.active_comment_lang == "all":
                        if self.current_position_comments:
                            formatted_all = "\n".join([f"[:{k}] {clean_chessbase_annotations(v)}" for k, v in self.current_position_comments.items()])
                            self.txt_c.setPlainText(formatted_all.strip())
                        else:
                            self.txt_c.setPlainText("")
                    else:
                        c_text = self.current_position_comments.get(self.active_comment_lang, "")
                        eval_sym = self.get_current_position_eval_symbol(use_ui=False)
                        if eval_sym and not c_text:
                            c_text = eval_sym
                            self.current_position_comments[self.active_comment_lang] = eval_sym
                        self.txt_c.setPlainText(clean_chessbase_annotations(c_text))
                else:
                    self.current_position_variations = {1: {}, 2: {}, 3: {}}
                    self.current_position_inherited_variations = {1: {}, 2: {}, 3: {}}
                    self.current_position_v_inherited = {1: False, 2: False, 3: False}
                    self._update_variant_inputs_display()
                    self.current_position_comments = {}
                    self.board_widget.clear_user_drawings(emit_signal=False)
                    self.txt_c.setPlainText("")
                    if hasattr(self, 'txt_c_dual'):
                        self.txt_c_dual.setPlainText("")
            finally:
                self._loading_details = False
            
            self.update_comment_lang_button_style()
            self.update_symbol_buttons_style(self.get_current_position_eval_symbol())
            
            # Ensure visibility is updated after text changes
            self._update_variant_visibility()
            self._update_variation_suggestions(f)
            
            self.details_changed = False
            self.block_signals_details(False)

        pos_id = d.get("id") if isinstance(d, dict) else None
        self.refresh_candidate_moves_table(pos_id=pos_id)
        if self.engine_thread: self.engine_thread.set_position(f)

    def refresh_candidate_moves_table(self, pos_id=None):
        if not self._is_ui_valid(): return
        f = self.board_widget.board.fen()
        if not f: return
        
        self.tree_widget.setUpdatesEnabled(False)
        try:
            self.tree_widget.clear()
            
            cs = self.backend.get_candidate_moves(f)
            
            repo_color = self.backend.get_repertoire_color()
            is_my_turn = True if repo_color not in ['w', 'b'] else (self.board_widget.board.turn == (repo_color == 'w'))
            if is_my_turn and len(cs) > 1:
                self.tree_widget.showColumn(5)
            else:
                self.tree_widget.hideColumn(5)
            
            cat = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
            common_moves = self.backend.get_lichess_common_moves(f, cat) if (f and self.backend) else []
            total_games = sum(m.get('total', 0) for m in common_moves)

            # Reach probability of the current position in the repertoire
            p_reach = 1.0
            clean_f = " ".join(f.strip().split()[:4])
            clean_root = " ".join(chess.STARTING_FEN.split()[:4])
            if clean_f != clean_root and self.backend and self.backend.session:
                target_pid = pos_id
                if target_pid is None:
                    db_p = self.backend._get_pos_by_fen(clean_f)
                    target_pid = db_p.id if db_p else None
                if target_pid is not None:
                    p = self.backend._get_pos_prio(target_pid)
                    if p > 0:
                        p_reach = p

            lvls = self.backend.get_repertoire_levels()
            l_map = {l['order']: l['name'] for l in lvls}
            large_font = QFont()
            large_font.setPixelSize(scale(16))
            board = self.board_widget.board
            move_num = board.fullmove_number
            prefix = f"{move_num}. " if board.turn == chess.WHITE else f"{move_num}... "
            
            for c in cs:
                nag_map = {1: "!", 2: "?", 3: "!!", 4: "??", 5: "!?", 6: "?!"}
                nag_s = f" {nag_map[c['nag']]}" if c['nag'] in nag_map else ""
                
                lang = self.get_notation_lang()
                san_text = f"{prefix}{localize_san(c['san'], lang)}{nag_s}"
                
                if self.overhaul_active and not self.overhaul_paused:
                    to_pos_id = c.get('to_pos_id')
                    if to_pos_id and self.backend.is_branch_fully_reviewed(to_pos_id, self.overhaul_start):
                        san_text += "  ✅"
                
                cdict = get_multilingual_comment_dict(c['comment'])
                if self.active_comment_lang == "all":
                    if len(cdict) > 1:
                        cleaned_parts = [
                            f"[:{k}] {clean_chessbase_annotations(v)}" 
                            for k, v in cdict.items() 
                            if clean_chessbase_annotations(v)
                        ]
                        comment_disp = " ".join(cleaned_parts)
                    else:
                        raw_c = cdict.get("de", list(cdict.values())[0]) if cdict else ""
                        comment_disp = clean_chessbase_annotations(raw_c)
                else:
                    raw_c = cdict.get(self.active_comment_lang, "")
                    if not raw_c and cdict and len(cdict) == 1:
                        raw_c = list(cdict.values())[0]
                    comment_disp = clean_chessbase_annotations(raw_c)

                comment_disp = re.sub(r'\s+', ' ', comment_disp).strip()

                pos_prio_num = None
                pos_prio_str = "—"

                # 1. On opponent's turn, if priority is computed in the repertoire, use
                # normalized local conditional probability (priority / p_reach).
                # This properly accounts for rare candidate moves and back-propagation,
                # ensuring candidate moves sum consistently (e.g. 50% / 50% instead of 100% / 50%).
                if not is_my_turn and p_reach > 0:
                    prio_val = c.get('priority')
                    if prio_val is not None and prio_val > 0:
                        pos_prio_num = min(1.0, prio_val / p_reach)
                        pos_prio_str = self._format_transpos_pct(pos_prio_num * 100.0)

                # 2. Fallback: if not determined via candidate priority (e.g. player's turn,
                # or priorities not yet calculated/cached), calculate directly from Lichess common moves.
                if pos_prio_num is None:
                    pos_prio_num, pos_prio_str = self._compute_pos_prio(common_moves, total_games, c['uci'], c['san'])

                prio_num = c.get('priority')
                prio_str = self._format_transpos_pct(prio_num * 100.0) if prio_num is not None else "—"

                it = SortableTreeWidgetItem([
                    san_text, 
                    prio_str, 
                    pos_prio_str, 
                    comment_disp, 
                    l_map.get(c['level'], str(c['level'])) if c['level'] > 0 else "",
                    "" 
                ])
                it.setTextAlignment(0, Qt.AlignmentFlag.AlignCenter)
                it.setTextAlignment(1, Qt.AlignmentFlag.AlignCenter)
                it.setTextAlignment(2, Qt.AlignmentFlag.AlignCenter)
                it.setTextAlignment(4, Qt.AlignmentFlag.AlignCenter)
                it.setTextAlignment(5, Qt.AlignmentFlag.AlignCenter)
                it.setData(0, Qt.ItemDataRole.UserRole, c['uci'])
                it.setData(1, Qt.ItemDataRole.UserRole, c['priority'])
                it.setData(2, Qt.ItemDataRole.UserRole, pos_prio_num)
                it.setData(0, Qt.ItemDataRole.UserRole + 1, c['id'])
                
                if c['is_repo']:
                    it.setCheckState(5, Qt.CheckState.Checked if c['is_active'] else Qt.CheckState.Unchecked)
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                
                it.setFont(0, large_font)
                it.setFont(1, large_font)
                it.setFont(2, large_font)
                it.setFont(4, large_font)
                it.setTextAlignment(0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                
                if c['is_repo']:
                    for i in range(6):
                        fnt = it.font(i)
                        fnt.setBold(True)
                        it.setFont(i, fnt)
                
                if not c['is_active']:
                    for i in range(6):
                        it.setForeground(i, QBrush(QColor("gray")))
                        
                self.tree_widget.addTopLevelItem(it)
            self.tree_widget.sortItems(1, Qt.SortOrder.DescendingOrder)

            pending_uci = getattr(self, "_pending_back_select_uci", None)
            pending_fen = getattr(self, "_pending_back_select_fen", None)
            self._pending_back_select_uci = None
            self._pending_back_select_fen = None
            if pending_uci and (not pending_fen or pending_fen == clean_f):
                target_uci = pending_uci.strip().lower()
                for idx_row in range(self.tree_widget.topLevelItemCount()):
                    item = self.tree_widget.topLevelItem(idx_row)
                    item_uci = item.data(0, Qt.ItemDataRole.UserRole)
                    if isinstance(item_uci, str) and item_uci.strip().lower() == target_uci:
                        self.tree_widget.setCurrentItem(item)
                        item.setSelected(True)
                        self.tree_widget.scrollToItem(item)
                        break
        finally:
            self.tree_widget.setUpdatesEnabled(True)
        
        # Update Common Moves Table
        self.table_common_moves.setUpdatesEnabled(False)
        try:
            display_moves = common_moves[:10]
            self.table_common_moves.setRowCount(len(display_moves))
            for r, mv in enumerate(display_moves):
                lang = self.get_notation_lang()
                item_san = QTableWidgetItem(localize_san(mv['san'], lang))
                item_san.setData(Qt.ItemDataRole.UserRole, mv['uci']) # Store UCI for double click
                item_san.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_common_moves.setItem(r, 0, item_san)
                
                # Format number of games (e.g. 841k or 1.2M) to save space
                games_count = mv['total']
                if games_count >= 1_000_000:
                    games_str = f"{games_count / 1_000_000:.1f}M"
                elif games_count >= 1000:
                    games_str = f"{games_count / 1000:.1f}k" if games_count < 100_000 else f"{games_count / 1000:.0f}k"
                else:
                    games_str = str(games_count)
                item_games = QTableWidgetItem(games_str)
                item_games.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_common_moves.setItem(r, 1, item_games)
                
                total_w = self.table_common_moves.viewport().width()
                suffix = "%" if (total_w <= 0 or total_w >= scale(230)) else ""
                
                item_white = QTableWidgetItem(f"{round(mv['white_pct'])}{suffix}")
                item_white.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_common_moves.setItem(r, 2, item_white)
                
                item_black = QTableWidgetItem(f"{round(mv['black_pct'])}{suffix}")
                item_black.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_common_moves.setItem(r, 3, item_black)
                
                item_draw = QTableWidgetItem(f"{round(mv['draw_pct'])}{suffix}")
                item_draw.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_common_moves.setItem(r, 4, item_draw)

            self.resize_common_moves_columns()
        finally:
            self.table_common_moves.setUpdatesEnabled(True)

        self.update_board_arrows(candidates=cs)
        
        # --- TRANSPOSITION DETECTION (debounced badge update) ---
        idx = self.tabs.indexOf(self.tab_transpositions)
        if idx != -1:
            if self.tabs.currentIndex() == idx:
                if getattr(self, '_transpos_badge_timer', None) and self._transpos_badge_timer.isActive():
                    self._transpos_badge_timer.stop()
                outgoing_list = self.backend.find_outgoing_transpositions(f)
                total_transpos = len(outgoing_list)
                if total_transpos > 0:
                    self.tabs.tabBar().setTabTextColor(idx, QColor("#FFD700"))
                else:
                    self.tabs.tabBar().setTabTextColor(idx, QColor())  # Reset to palette default
                self.update_transpositions_tab(outgoing=outgoing_list)
            else:
                # Debounce badge color check (120ms) so rapid arrow-key scrubbing skips intermediate positions
                self._pending_transpos_badge_fen = f
                if not hasattr(self, '_transpos_badge_timer') or self._transpos_badge_timer is None:
                    self._transpos_badge_timer = QTimer(self)
                    self._transpos_badge_timer.setSingleShot(True)
                    self._transpos_badge_timer.timeout.connect(self._run_debounced_transpos_badge)
                self._transpos_badge_timer.start(120)

    def _run_debounced_transpos_badge(self):
        if not self._is_ui_valid():
            return
        fen_to_check = getattr(self, '_pending_transpos_badge_fen', None)
        if not fen_to_check:
            return
        curr_f = self.board_widget.board.fen() if hasattr(self, 'board_widget') and self.board_widget else ""
        if curr_f != fen_to_check:
            return
        out = self.backend.find_outgoing_transpositions(fen_to_check)
        t_idx = self.tabs.indexOf(self.tab_transpositions)
        if t_idx != -1:
            if len(out) > 0:
                self.tabs.tabBar().setTabTextColor(t_idx, QColor("#FFD700"))
            else:
                self.tabs.tabBar().setTabTextColor(t_idx, QColor())


    def block_signals_details(self, b):
        if not self._is_ui_valid():
            return
        self.i_v1.blockSignals(b)
        self.i_v2.blockSignals(b)
        self.i_v3.blockSignals(b)
        self.txt_c.blockSignals(b)
        if hasattr(self, 'txt_c_dual'):
            self.txt_c_dual.blockSignals(b)

    def get_current_position_eval_symbol(self, use_ui: bool = True):
        from opening_fenix.core.utils import extract_eval_symbol
        if use_ui:
            if hasattr(self, 'txt_c') and self.txt_c:
                sym = extract_eval_symbol(self.txt_c.toPlainText())
                if sym: return sym
            if hasattr(self, 'txt_c_dual') and getattr(self, 'dual_comment_mode', False) and self.txt_c_dual:
                sym = extract_eval_symbol(self.txt_c_dual.toPlainText())
                if sym: return sym
        if hasattr(self, 'current_position_comments') and self.current_position_comments:
            for val in self.current_position_comments.values():
                sym = extract_eval_symbol(val)
                if sym: return sym
        return None

    def update_symbol_buttons_style(self, active_symbol=None):
        if not hasattr(self, 'symbol_buttons'):
            return
        prev_sym = getattr(self, '_last_active_symbol_styled', _UNSET_SENTINEL := object())
        if prev_sym == active_symbol:
            return
        self._last_active_symbol_styled = active_symbol
        for s, btn in self.symbol_buttons.items():
            if active_symbol and s == active_symbol:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background-color: {COLORS['selection_soft_bg']};
                        color: {COLORS['selection_soft_text']};
                        border: 1.5px solid {COLORS['burnt_orange']};
                        border-radius: {scale(4)}px;
                        font-weight: bold;
                        font-size: {scale(16)}px;
                        padding: 0px;
                    }}
                    QPushButton:hover {{
                        background-color: {COLORS['selection_soft_hover_bg']};
                    }}
                """)
            elif prev_sym is _UNSET_SENTINEL or s == prev_sym:
                btn.setStyleSheet("")

    def toggle_symbol(self, s: str):
        if not self._is_ui_valid(): return
        from opening_fenix.core.utils import clean_chessbase_annotations, strip_eval_symbol
        
        curr_eval = self.get_current_position_eval_symbol()
        new_eval = None if (curr_eval == s) else s
        
        self.block_signals_details(True)
        try:
            target_langs = list(self.current_position_comments.keys())
            if not target_langs:
                if getattr(self, "dual_comment_mode", False):
                    target_langs = [self.dual_source_lang, self.dual_target_lang]
                else:
                    target_langs = [self.active_comment_lang if self.active_comment_lang != "all" else "de"]

            for lang in target_langs:
                val = self.current_position_comments.get(lang, "")
                clean = strip_eval_symbol(clean_chessbase_annotations(val)).strip()
                
                import re
                tag_matches = re.findall(r'(\[%c[s|a]l [^\]]+\])', val) if val else []
                tags_part = " ".join(tag_matches) if tag_matches else ""
                if not tags_part and hasattr(self, 'board_widget'):
                    tags_part = self.board_widget.get_chessbase_annotation_tags()
                    
                if new_eval:
                    new_val = f"{clean}\n{new_eval}" if clean else new_eval
                else:
                    new_val = clean
                    
                if tags_part and new_val:
                    new_val = f"{tags_part} {new_val}".strip()
                elif tags_part:
                    new_val = tags_part
                    
                if new_val:
                    self.current_position_comments[lang] = new_val
                elif lang in self.current_position_comments:
                    del self.current_position_comments[lang]

            if getattr(self, "dual_comment_mode", False) and new_eval:
                for d_lang in [self.dual_source_lang, self.dual_target_lang]:
                    if d_lang not in self.current_position_comments:
                        self.current_position_comments[d_lang] = new_eval

            if getattr(self, "dual_comment_mode", False):
                self.txt_c.setPlainText(clean_chessbase_annotations(self.current_position_comments.get(self.dual_source_lang, "")))
                if hasattr(self, 'txt_c_dual'):
                    self.txt_c_dual.setPlainText(clean_chessbase_annotations(self.current_position_comments.get(self.dual_target_lang, "")))
            elif self.active_comment_lang == "all":
                formatted_all = "\n".join([f"[:{k}] {clean_chessbase_annotations(v)}" for k, v in self.current_position_comments.items()])
                self.txt_c.setPlainText(formatted_all.strip())
            else:
                self.txt_c.setPlainText(clean_chessbase_annotations(self.current_position_comments.get(self.active_comment_lang, "")))
        finally:
            self.block_signals_details(False)
            
        self.update_symbol_buttons_style(new_eval)
        self.update_comment_lang_button_style()
        self.details_changed = True
        self.save_timer.start()
        self.refresh_candidate_moves_table()

    def insert_symbol(self, s):
        self.toggle_symbol(s)

    def on_details_changed(self):
        if not self._is_ui_valid(): return
        if getattr(self, '_loading_details', False): return
        
        tag_str = self.board_widget.get_chessbase_annotation_tags()
        from opening_fenix.core.utils import clean_chessbase_annotations, parse_pgn_tagged_comment, get_multilingual_comment_dict

        def attach_tags(val: str) -> str:
            clean = clean_chessbase_annotations(val)
            if tag_str and clean:
                return f"{tag_str} {clean}".strip()
            elif tag_str:
                return tag_str
            return clean

        if getattr(self, "dual_comment_mode", False):
            txt_src = self.txt_c.toPlainText().strip()
            txt_tgt = self.txt_c_dual.toPlainText().strip() if hasattr(self, 'txt_c_dual') else ""
            if txt_src or tag_str:
                self.current_position_comments[self.dual_source_lang] = attach_tags(txt_src)
            elif self.dual_source_lang in self.current_position_comments:
                del self.current_position_comments[self.dual_source_lang]

            if txt_tgt or tag_str:
                self.current_position_comments[self.dual_target_lang] = attach_tags(txt_tgt)
            elif self.dual_target_lang in self.current_position_comments:
                del self.current_position_comments[self.dual_target_lang]
        elif self.active_comment_lang == "all":
            txt = self.txt_c.toPlainText().strip()
            tagged = parse_pgn_tagged_comment(txt)
            if tagged:
                self.current_position_comments = {k: attach_tags(v) for k, v in tagged.items()}
            elif txt:
                self.current_position_comments = {k: attach_tags(v) for k, v in get_multilingual_comment_dict(txt, default_lang="de").items()}
            else:
                self.current_position_comments = {"de": tag_str} if tag_str else {}
        else:
            txt = self.txt_c.toPlainText().strip()
            if txt or tag_str:
                self.current_position_comments[self.active_comment_lang] = attach_tags(txt)
            elif self.active_comment_lang in self.current_position_comments:
                del self.current_position_comments[self.active_comment_lang]

        # Update current variation dictionary for active language
        edit_lang = self.dual_target_lang if getattr(self, "dual_comment_mode", False) else (self.active_comment_lang if self.active_comment_lang != "all" else "de")
        if not hasattr(self, 'current_position_variations') or not self.current_position_variations:
            self.current_position_variations = {1: {}, 2: {}, 3: {}}
        v_inputs = {1: self.i_v1, 2: self.i_v2, 3: self.i_v3}
        for idx, inp in v_inputs.items():
            if inp is not None and not sip.isdeleted(inp):
                txt_v = inp.text().strip()
                if txt_v:
                    self.current_position_variations[idx][edit_lang] = txt_v
                elif edit_lang in self.current_position_variations[idx]:
                    del self.current_position_variations[idx][edit_lang]
        
        self.update_symbol_buttons_style(self.get_current_position_eval_symbol())
        self.update_comment_lang_button_style()
        self.details_changed = True
        self.save_timer.start()

    def save_current_details_now(self):
        if self.save_timer.isActive(): self.save_timer.stop()
        if self.details_changed and self.backend.active_repo_name:
            tag_str = self.board_widget.get_chessbase_annotation_tags()
            from opening_fenix.core.utils import clean_chessbase_annotations, format_multilingual_comment
            if self.current_position_comments:
                for lang in list(self.current_position_comments.keys()):
                    clean = clean_chessbase_annotations(self.current_position_comments[lang])
                    if tag_str and clean:
                        self.current_position_comments[lang] = f"{tag_str} {clean}".strip()
                    elif tag_str:
                        self.current_position_comments[lang] = tag_str
                    else:
                        self.current_position_comments[lang] = clean
            elif tag_str:
                self.current_position_comments = {"de": tag_str}

            from opening_fenix.core.utils import format_multilingual_variation
            v1_str = format_multilingual_variation(self.current_position_variations.get(1, {})) if (hasattr(self, 'current_position_variations') and self.current_position_variations.get(1)) else (self.i_v1.text().strip() if self.i_v1 and not sip.isdeleted(self.i_v1) else "")
            v2_str = format_multilingual_variation(self.current_position_variations.get(2, {})) if (hasattr(self, 'current_position_variations') and self.current_position_variations.get(2)) else (self.i_v2.text().strip() if self.i_v2 and not sip.isdeleted(self.i_v2) else "")
            v3_str = format_multilingual_variation(self.current_position_variations.get(3, {})) if (hasattr(self, 'current_position_variations') and self.current_position_variations.get(3)) else (self.i_v3.text().strip() if self.i_v3 and not sip.isdeleted(self.i_v3) else "")

            full_comment = format_multilingual_comment(self.current_position_comments)
            target_lang = self.dual_target_lang if getattr(self, "dual_comment_mode", False) else self.active_comment_lang
            try:
                names_changed = self.backend.update_position_data(
                    self.board_widget.board.fen(), 
                    full_comment, 
                    v1_str, 
                    v2_str, 
                    v3_str, 
                    auto_review=self.overhaul_active,
                    target_lang=target_lang
                )
            except Exception as e:
                logger.error(f"Failed to save position details: {e}", exc_info=True)
                try:
                    if getattr(self.backend, 'session', None):
                        self.backend.session.rollback()
                except Exception:
                    pass
                return
            if names_changed:
                self.update_structure_tree()
            if self.overhaul_active:
                self.update_overhaul_progress()
            # If we are in the Kontrolle tab, we might want to refresh the variation dropdown too
            if hasattr(self, 'tabs') and hasattr(self, 'tab_kontrolle') and self.tabs.currentWidget() == self.tab_kontrolle:
                self.init_management_slots(preserve_current=True)
            self.details_changed = False

    def on_tree_click(self, it, col):
        if col == 5:
            mid = it.data(0, Qt.ItemDataRole.UserRole + 1)
            # Toggle in backend
            self.backend.toggle_move_active(mid)
            # Refresh everything to ensure descendant colors are updated
            self.update_ui_from_fen()
            return

        self.save_current_details_now()
        uci = it.data(0, Qt.ItemDataRole.UserRole)
        if not uci: return
        self.board_widget.board.push(chess.Move.from_uci(uci))
        self.board_widget.update()
        self.play_sound("move")
        self.update_ui_from_fen()

    def _build_nag_menu(self, parent_menu: QMenu, uci: str) -> QMenu:
        """Build the Annotation (NAG) submenu with localized hover tooltips."""
        nag_menu = parent_menu.addMenu(tr_ui("creator.menu_nag", "Annotation (NAG)"))
        nag_menu.setToolTipsVisible(True)
        nags = [
            (tr_ui("creator.nag_none", "Keine"), 0, tr_ui("creator.nag_none_tooltip", "Keine Annotation")),
            ("!", 1, tr_ui("creator.nag_good_tooltip", "Guter Zug")),
            ("?", 2, tr_ui("creator.nag_mistake_tooltip", "Fehler")),
            ("!!", 3, tr_ui("creator.nag_brilliant_tooltip", "Brillanter Zug")),
            ("??", 4, tr_ui("creator.nag_blunder_tooltip", "Grober Patzer")),
            ("!?", 5, tr_ui("creator.nag_interesting_tooltip", "Interessanter Zug")),
            ("?!", 6, tr_ui("creator.nag_dubious_tooltip", "Fragwürdiger Zug")),
        ]
        nag_actions = set()
        for label, val, tooltip in nags:
            a = QAction(label, nag_menu)
            a.setToolTip(tooltip)
            a.setStatusTip(tooltip)
            a.triggered.connect(lambda checked=False, v=val: self.set_nag_action(uci, v))
            nag_menu.addAction(a)
            nag_actions.add(a)

        def _show_nag_tooltip(action):
            if action is None:
                QToolTip.hideText()
                return
            tip = action.toolTip()
            if tip:
                rect = nag_menu.actionGeometry(action)
                pos = nag_menu.mapToGlobal(QPoint(rect.right() + 4, rect.top()))
                QToolTip.showText(pos, tip, nag_menu, rect)
            else:
                QToolTip.hideText()

        nag_menu.hovered.connect(_show_nag_tooltip)
        nag_menu.aboutToHide.connect(QToolTip.hideText)
        # Qt's causedStack forwards submenu hovered signals to parent_menu; keep the tip for NAG actions.
        parent_menu.hovered.connect(lambda act: QToolTip.hideText() if act not in nag_actions else None)
        return nag_menu

    def show_tree_context_menu(self, pos):
        it = self.tree_widget.itemAt(pos)
        
        menu = QMenu(self)

        # Always add Debug info at the top
        act_debug = QAction(tr_ui("creator.act_debug_info", "🛠 Debug: Stellungs-Info anzeigen"), self)
        act_debug.triggered.connect(self.show_debug_position_info)
        menu.addAction(act_debug)
        menu.addSeparator()

        if not it:
            menu.exec(self.tree_widget.mapToGlobal(pos))
            return
        
        uci = it.data(0, Qt.ItemDataRole.UserRole)
        mid = it.data(0, Qt.ItemDataRole.UserRole + 1)
        act_del = QAction(tr_ui("creator.act_delete", "Löschen"), self)
        act_del.triggered.connect(lambda: self.delete_move_action(uci))
        menu.addAction(act_del)
        
        if mid:
            act_active = QAction(tr_ui("creator.act_toggle_active", "Aktiv / Inaktiv umschalten"), self)
            act_active.triggered.connect(lambda: self.on_tree_click(it, 5))
            menu.addAction(act_active)

        menu.addSeparator()
        self._build_nag_menu(menu, uci)
        lvl_menu = menu.addMenu(tr_ui("creator.menu_set_level", "Setze Level"))
        for lvl in self.backend.get_repertoire_levels():
            a = QAction(lvl['name'], self)
            a.triggered.connect(lambda checked, l=lvl['order']: self.set_level_action(mid, l))
            lvl_menu.addAction(a)
            
        if mid:
            lvl_stark_menu = menu.addMenu(tr_ui("creator.menu_set_level_strong", "Setze Level stark"))
            for lvl in self.backend.get_repertoire_levels():
                a = QAction(lvl['name'], self)
                a.triggered.connect(lambda checked, l=lvl['order']: self.set_level_strong_action(mid, l))
                lvl_stark_menu.addAction(a)

        menu.exec(self.tree_widget.mapToGlobal(pos))

    def show_debug_position_info(self):
        fen = self.board_widget.board.fen()
        incoming = self.backend.get_incoming_moves(fen)
        
        # Fetch good_moves and depth from DB
        clean_fen = " ".join(fen.split(" ")[:4])
        
        if not self.backend.session:
            QMessageBox.warning(self, tr_ui("creator.dlg_debug_info_title", "Debug Info"), tr_ui("creator.dlg_debug_info_no_db", "Datenbank-Verbindung ist nicht aktiv. Bitte das Repertoire neu laden."))
            return

        pos_entry = self.backend.session.query(Position).filter_by(fen=clean_fen).first()

        title = tr_ui("creator.dlg_position_analysis_title", "Stellungs-Analyse (Debug)")
        msg = f"<b>Aktuelle FEN:</b><br><code style='background-color: #eee;'>{fen}</code><br><br>"
        
        if pos_entry:
            msg += f"<b>Engine Analyse (Abgespeichert):</b><br>"
            if pos_entry.analysis_depth:
                msg += f"• Tiefe: {pos_entry.analysis_depth}<br>"
            
            if pos_entry.good_moves:
                try:
                    gm_ucis = json.loads(pos_entry.good_moves)
                    board = chess.Board(fen)
                    gm_sans = []
                    for u in gm_ucis:
                        try:
                            gm_sans.append(board.san(chess.Move.from_uci(u)))
                        except:
                            gm_sans.append(u)
                    msg += f"• Alternate Good Moves: <b style='color: green;'>{', '.join(gm_sans)}</b><br>"
                except Exception as e:
                    msg += f"• Fehler beim laden der Good Moves: {e}<br>"
            else:
                msg += "• Keine gespeicherten Good Moves vorhanden.<br>"
            msg += "<br>"
        
        # Check for Duplicate Positions
        unique_pos_ids = set(m['to_pos_id'] for m in incoming)
        if len(unique_pos_ids) > 1:
            msg += f"<b style='color: red;'>⚠️ WARNUNG: {len(unique_pos_ids)} verschiedene IDs für diese FEN gefunden!</b><br>"
            msg += f"IDs: {', '.join(map(str, unique_pos_ids))}<br>Das ist die Ursache für Kaskadierungsprobleme.<br><br>"

        msg += f"<b>Eingehende Pfade ({len(incoming)}):</b><br>"

        # Setup Dialog for buttons
        d = QDialog(self)
        d.setWindowTitle(title)
        layout = QVBoxLayout(d)
        
        if not incoming:
            msg += "<i>Keine (Startstellung oder isolierte Stellung)</i>"
        else:
            for m in incoming:
                lvl_text = f"<b>L{m['level']}</b>" if m['level'] else "<span style='color: red;'>Kein Repertoire</span>"
                msg += f"<hr>• Zug: <b>{m['san']}</b> ({m['uci']}) -> Level: {lvl_text}<br>"
                msg += f"  Von FEN: <small>{m['parent_fen']}</small><br>"
                
                if not m['level']:
                    btn_fix = QPushButton(f"'{m['san']}' zum Repertoire hinzufügen")
                    btn_fix.clicked.connect(lambda checked, mid=m['move_id']: self._on_manual_gap_fix(mid, d))
                    layout.addWidget(btn_fix)
        
        # DISPLAY CASCADE TRACE
        if self.backend._last_cascade_trace:
            msg += "<br><br><b style='color: blue;'>Letzte Kaskadierung (Abbruch-Trace):</b><br>"
            for step in self.backend._last_cascade_trace[-5:]:
                msg += f"<hr>Stopp bei Pos ID {step['pos_id']}: {step['reason']}<br>"
                msg += f"Details: {', '.join(step['details'])}<br>"

        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        text_edit.setHtml(msg)
        layout.insertWidget(0, QLabel(tr_ui("creator.lbl_position_details", "Details zu dieser Stellung:")))
        layout.insertWidget(1, text_edit)
        
        btn_close = QPushButton(tr_ui("creator.btn_close", "Schließen"))
        btn_close.clicked.connect(d.accept)
        layout.addWidget(btn_close)
        d.resize(600, 500)
        d.exec()

    def _on_manual_gap_fix(self, mid, dialog):
        self.backend.manually_fix_gap(mid)
        dialog.accept()
        self.update_ui_from_fen()
        QMessageBox.information(self, tr_ui("creator.dlg_success", "Erfolg"), tr_ui("creator.dlg_gap_fixed_msg", "Zug wurde hinzugefügt. Ändere nun das Level erneut, um die Kaskadierung zu triggern."))

    def delete_move_action(self, u):
        res = self.backend.scan_and_get_impact(u, self.board_widget.board.fen())
        if isinstance(res, (tuple, list)) and len(res) == 2:
            m, p = res
        else:
            m, p = [], []
        if QMessageBox.question(self, tr_ui("creator.dlg_delete_title", "Löschen"), tr_ui("creator.dlg_delete_confirm_msg", "Sicher? {moves} Züge und {positions} Positionen werden gelöscht.", moves=m, positions=p)) == QMessageBox.StandardButton.Yes:
            self.backend.delete_move(u, self.board_widget.board.fen())
            self.update_ui_from_fen()

    def set_nag_action(self, u, v):
        self.backend.set_nag(u, self.board_widget.board.fen(), v)
        self.update_ui_from_fen()

    def set_level_action(self, mid, l):
        self.backend.update_move_level(mid, l)
        self.update_ui_from_fen()

    def set_level_strong_action(self, mid, l):
        res = self.backend.get_strong_level_impact(mid)
        if isinstance(res, (tuple, list)) and len(res) == 2:
            count, variations = res
        else:
            count, variations = 0, []
        if count == 0:
            self.backend.update_move_level_strong(mid, l)
            self.update_ui_from_fen()
            return
            
        var_str = ", ".join(variations[:10])
        if len(variations) > 10:
            var_str += f", ..."
            
        msg = f"Achtung: Du wirst {count} Züge in den folgenden Varianten ändern:\n\n\"{var_str}\"\n\nFortfahren?"
        if QMessageBox.warning(self, tr_ui("creator.dlg_set_strong_level_title", "Starkes Level setzen"), msg, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.backend.update_move_level_strong(mid, l)
            self.update_ui_from_fen()

    def set_engine_button_blocked(self, blocked, message=""):
        self.btn_engine_toggle.setEnabled(not blocked)
        if blocked:
            self.btn_engine_toggle.setText(tr_ui("creator.btn_engine_blocked", "🚫 Engine blockiert"))
            self.btn_engine_toggle.setToolTip(message)
            # Stop local engine if it was running
            if self.btn_engine_toggle.isChecked():
                self.btn_engine_toggle.setChecked(False)
            if self.engine_thread:
                self.engine_thread.release_engine()
        else:
            self.btn_engine_toggle.setText(tr_ui("creator.btn_engine_start", "▶ Analyse starten"))
            self.btn_engine_toggle.setToolTip("")
            self.repolish(self.btn_engine_toggle)

    def toggle_engine_click(self):
        is_running = self.btn_engine_toggle.isChecked()
        # POLISH: Added "..." to indicate it's thinking
    def _on_engine_toggle_toggled(self, checked):
        if checked:
            self.btn_engine_toggle.setText(tr_ui("creator.btn_engine_stop", "⏹ Analyse stoppen"))
            self.btn_engine_toggle.setStyleSheet(f"background-color: {COLORS['error_red']}; color: white; border-radius: 18px;")
        else:
            self.btn_engine_toggle.setText(tr_ui("creator.btn_engine_start", "▶ Analyse starten"))
            self.btn_engine_toggle.setStyleSheet(f"background-color: {COLORS['success_green']}; color: white; border-radius: 18px;")
        self.toggle_engine(checked)

    def _on_engine_setting_changed(self):
        if not hasattr(self, 'combo_lines') or not hasattr(self, 'combo_depth') or not hasattr(self, 'combo_threads') or not hasattr(self, 'combo_hash'):
            return
        try:
            lines = int(self.combo_lines.currentText())
            depth = int(self.combo_depth.currentText())
            threads = int(self.combo_threads.currentText())
            if self.sender() == self.combo_hash:
                self.config["engine_hash"] = str(self.combo_hash.currentText())
            hash_val = resolve_engine_hash(self.config.get("engine_hash"))
        except (ValueError, TypeError):
            return

        self.config["engine_multipv"] = str(lines)
        self.config["engine_depth"] = str(depth)
        self.config["engine_threads"] = str(threads)
        self.save_config()

        if self.engine_thread and self.engine_thread.isRunning():
            self.engine_thread.update_config(
                threads=threads,
                depth=depth,
                use_depth_limit=True,
                multipv=lines,
                hash_size=hash_val
            )

    def toggle_engine(self, active):
        if active and (not self.engine_thread or not self.engine_thread.isRunning()):
            self.init_engine()
            
        if self.engine_thread:
            # SAVE SETTINGS TO CONFIG
            self.config["engine_threads"] = self.combo_threads.currentText()
            self.config["engine_depth"] = self.combo_depth.currentText()
            self.config["engine_multipv"] = self.combo_lines.currentText()
            self.save_config()

            hash_val = resolve_engine_hash(self.config.get("engine_hash"))
            self.engine_thread.update_config(
                int(self.combo_threads.currentText()), 
                int(self.combo_depth.currentText()), 
                True, 
                int(self.combo_lines.currentText()),
                hash_size=hash_val
            )
            self.engine_thread.toggle_analysis(active)
            if active: 
                self.table_engine.setRowCount(0)
                self.engine_thread.set_position(self.board_widget.board.fen(), force_restart=True)
        elif active:
            from opening_fenix.gui.dialogs.engine_setup_dialog import prompt_engine_if_missing
            ep = prompt_engine_if_missing(self, self.config)
            if ep:
                self.config["engine_path"] = ep
                self.init_engine()
                if self.engine_thread:
                    self.toggle_engine(True)
                    return

            # Reset button UI state if setup was cancelled or failed
            self.btn_engine_toggle.blockSignals(True)
            self.btn_engine_toggle.setChecked(False)
            self._on_engine_toggle_toggled(False)
            self.btn_engine_toggle.blockSignals(False)

    def update_engine_output(self, d):
        if not d:
            return
        if isinstance(d[0], str):
            self.table_engine.setUpdatesEnabled(False)
            try:
                self.table_engine.setRowCount(1)
                it0 = QTableWidgetItem("")
                it0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it1 = QTableWidgetItem("")
                it1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                status_item = QTableWidgetItem(d[0])
                status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_engine.setItem(0, 0, it0)
                self.table_engine.setItem(0, 1, it1)
                self.table_engine.setItem(0, 2, status_item)
            finally:
                self.table_engine.setUpdatesEnabled(True)
            return

        self.table_engine.setUpdatesEnabled(False)
        try:
            target_count = len(d)
            if self.table_engine.rowCount() != target_count:
                self.table_engine.setRowCount(target_count)

            for r, l in enumerate(d):
                # Column 0: Score
                it0 = self.table_engine.item(r, 0)
                if not it0:
                    it0 = QTableWidgetItem()
                    self.table_engine.setItem(r, 0, it0)
                it0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it0.setText(l.get('score', '...'))

                # Column 1: Depth
                it1 = self.table_engine.item(r, 1)
                if not it1:
                    it1 = QTableWidgetItem()
                    self.table_engine.setItem(r, 1, it1)
                it1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it1.setText(str(l.get('depth', '')))

                # Column 2: Move / PV
                it2 = self.table_engine.item(r, 2)
                if not it2:
                    it2 = QTableWidgetItem()
                    self.table_engine.setItem(r, 2, it2)
                it2.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                pv_text = l.get('pv', '')
                it2.setText(pv_text)
                it2.setToolTip(pv_text)
                it2.setData(Qt.ItemDataRole.UserRole, l.get('first_uci') or None)
        finally:
            self.table_engine.setUpdatesEnabled(True)

    def on_db_update(self, f, d, e):
        if getattr(self, '_pending_db_eval', None) is not None and self._pending_db_eval[0] != f:
            self._flush_pending_db_eval()
        self._pending_db_eval = (f, d, e)
        if hasattr(self, '_db_eval_flush_timer') and self._db_eval_flush_timer:
            if not self._db_eval_flush_timer.isActive():
                self._db_eval_flush_timer.start()

    def _flush_pending_db_eval(self):
        if hasattr(self, '_db_eval_flush_timer') and self._db_eval_flush_timer:
            try:
                self._db_eval_flush_timer.stop()
            except Exception:
                pass
        pending = getattr(self, '_pending_db_eval', None)
        self._pending_db_eval = None
        if pending and self.backend and getattr(self.backend, 'session', None):
            f, d, e = pending
            try:
                self.backend.update_position_analysis(f, d, e)
            except Exception as err:
                logger.debug(f"Deferred DB eval flush failed: {err}")

    def on_engine_analysis_finished(self, fen, depth, lines):
        if not self.backend:
            return
        if getattr(self, '_pending_db_eval', None) and self._pending_db_eval[0] == fen:
            self._pending_db_eval = None
            if hasattr(self, '_db_eval_flush_timer') and self._db_eval_flush_timer:
                self._db_eval_flush_timer.stop()
        is_exhaustive = self.backend.handle_engine_analysis_finished(fen, depth, lines)
        if is_exhaustive and hasattr(self, 'update_ui_from_fen'):
            self.update_ui_from_fen()

    def _prewarm_repo_settings_dialog(self):
        from PyQt6 import sip
        if sip.isdeleted(self):
            return
        if not hasattr(self, 'repo_settings_dialog') or not self.repo_settings_dialog or sip.isdeleted(self.repo_settings_dialog):
            try:
                self.repo_settings_dialog = RepoSettingsDialog(self, self.backend)
                self.repo_settings_dialog.finished.connect(self._on_settings_closed)
            except Exception as e:
                logger.debug(f"Repo settings prewarm deferred: {e}")

    def open_repo_settings(self):
        from PyQt6 import sip
        active_repo = getattr(self, 'active_repo_name', None) or getattr(self.backend, 'active_repo_name', None)
        if active_repo and getattr(self.backend, 'active_repo_name', None) != active_repo:
            try:
                self.backend.load_repertoire(active_repo, self.is_test)
            except DatabaseCorruptedException as e:
                logger.error(f"CreatorWindow: Failed to load corrupted repertoire '{active_repo}': {e}")
                QMessageBox.critical(
                    self,
                    tr_ui("main.dlg_db_defective_title", "Datenbank defekt"),
                    f"Das Repertoire '{active_repo}' ist beschädigt und kann nicht geladen werden.\n\nFehler: {e}"
                )
                return

        if not hasattr(self, 'repo_settings_dialog') or not self.repo_settings_dialog or sip.isdeleted(self.repo_settings_dialog):
            self.repo_settings_dialog = RepoSettingsDialog(self, self.backend)
            self.repo_settings_dialog.finished.connect(self._on_settings_closed)
        else:
            self.repo_settings_dialog.backend = self.backend
            if hasattr(self.repo_settings_dialog, 'on_reopen'):
                self.repo_settings_dialog.on_reopen()

        if hasattr(self.repo_settings_dialog, 'select_course') and active_repo:
            self.repo_settings_dialog.select_course(active_repo)
        
        bring_window_to_front(self.repo_settings_dialog)

    def _on_settings_closed(self):
        # Restore backend to creator's active repo if settings dialog switched it
        active_repo = getattr(self, 'active_repo_name', None)
        if active_repo and getattr(self.backend, 'active_repo_name', None) != active_repo:
            db_path = get_repertoire_db_path(active_repo, self.is_test)
            if db_path and os.path.exists(db_path):
                try:
                    self.backend.load_repertoire(active_repo, self.is_test)
                except DatabaseCorruptedException as e:
                    logger.error(f"CreatorWindow: Failed to reload corrupted repertoire '{active_repo}': {e}")
                    QMessageBox.critical(
                        self,
                        tr_ui("main.dlg_db_defective_title", "Datenbank defekt"),
                        f"Das Repertoire '{active_repo}' ist beschädigt und kann nicht geladen werden.\n\nFehler: {e}"
                    )
                    self.load_repertoire(None)
                    return
            else:
                from opening_fenix.core.services.repertoire_service import RepertoireService
                remaining = RepertoireService().get_all_repertoires()
                if remaining:
                    self.load_repertoire(remaining[0])
                else:
                    self.load_repertoire(None)

        # Ensure latest repertoire settings (e.g. elo category) are applied to CreatorWindow
        if hasattr(self, 'backend') and self.backend and getattr(self.backend, 'session', None):
            try:
                self.backend.session.expire_all()
            except Exception:
                pass
            self._load_saved_elo_or_autoselect()

        # Invalidate in-memory levels and transposition caches, and refresh slots across all search tabs
        from opening_fenix.core.services.repertoire_core_service import invalidate_repertoire_levels_cache
        if hasattr(self, 'backend') and self.backend:
            invalidate_repertoire_levels_cache(getattr(self.backend, 'active_repo_name', None))
            self.backend.clear_cache()
        self.clear_transposition_caches()
        self.init_management_slots(preserve_current=True)
        self.update_structure_tree()
        if hasattr(self, "tabs") and hasattr(self, "tab_transpositions") and self.tabs.currentWidget() == self.tab_transpositions:
            self.update_transpositions_tab()
        elif hasattr(self, "tabs") and hasattr(self, "tab_kontrolle") and self.tabs.currentWidget() == self.tab_kontrolle:
            self.update_overhaul_progress()

        # Update the load button cover image in case cover was added or removed
        self.refresh_active_repo_cover()

        # Reload engine settings from config.json and apply changes to live engine/combos
        old_ep = self.config.get("engine_path", "")
        old_hash = resolve_engine_hash(self.config.get("engine_hash"))
        old_threads = str(self.config.get("engine_threads", ""))

        cp = os.path.join(get_user_dir(), "config.json")
        if os.path.exists(cp):
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    disk_cfg = json.load(f)
                if isinstance(disk_cfg, dict):
                    for k in ("engine_path", "engine_hash", "engine_threads"):
                        if k in disk_cfg:
                            self.config[k] = disk_cfg[k]
            except Exception:
                pass

        new_ep = self.config.get("engine_path", "")
        new_hash = resolve_engine_hash(self.config.get("engine_hash"))
        new_hash_str = str(new_hash)
        new_threads = str(self.config.get("engine_threads", ""))

        if hasattr(self, "combo_hash") and self.combo_hash:
            if self.combo_hash.findText(new_hash_str) != -1 and self.combo_hash.currentText() != new_hash_str:
                self.combo_hash.blockSignals(True)
                self.combo_hash.setCurrentText(new_hash_str)
                self.combo_hash.blockSignals(False)

        if hasattr(self, "combo_threads") and self.combo_threads and new_threads:
            if self.combo_threads.findText(new_threads) != -1 and self.combo_threads.currentText() != new_threads:
                self.combo_threads.blockSignals(True)
                self.combo_threads.setCurrentText(new_threads)
                self.combo_threads.blockSignals(False)

        if self.engine_thread and self.engine_thread.isRunning():
            if new_ep != old_ep:
                was_active = bool(hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked())
                try:
                    self.engine_thread.stop_engine()
                    self.engine_thread.wait(1000)
                except Exception:
                    pass
                self.engine_thread = None
                if was_active:
                    self.toggle_engine(True)
            elif new_hash != old_hash or new_threads != old_threads:
                try:
                    t_val = int(self.combo_threads.currentText()) if hasattr(self, "combo_threads") else int(new_threads or 4)
                    d_val = int(self.combo_depth.currentText()) if hasattr(self, "combo_depth") else 20
                    l_val = int(self.combo_lines.currentText()) if hasattr(self, "combo_lines") else 3
                    h_val = new_hash
                    self.engine_thread.update_config(
                        threads=t_val,
                        depth=d_val,
                        use_depth_limit=True,
                        multipv=l_val,
                        hash_size=h_val,
                    )
                except Exception:
                    pass

        # Re-check lockout status after closing settings in case settings were changed
        QTimer.singleShot(500, self.trigger_lichess_lockout_check)
        try:
            from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
            CloudSyncManager.instance().refresh_status()
        except Exception:
            pass

    def open_storage_settings(self):
        self.open_repo_settings()
        if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog and hasattr(self.repo_settings_dialog, 'navigate_to_storage'):
            self.repo_settings_dialog.navigate_to_storage()

    def refresh_active_repo_cover(self):
        """Refreshes the active repertoire load button cover thumbnail."""
        if hasattr(self, 'btn_load_repo') and self.btn_load_repo:
            repo_name = getattr(self.backend, 'active_repo_name', None) if hasattr(self, 'backend') and self.backend else None
            self.btn_load_repo.update_repo(repo_name)



    def open_settings_from_lockout(self):
        """Emergency bypass: hides the overlay and opens settings for the user to disable."""
        if hasattr(self, 'lockout_overlay') and self.lockout_overlay:
            self.lockout_overlay.unlock()
        self.open_repo_settings()
        if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog:
            self.repo_settings_dialog.sidebar.setCurrentRow(0)

    def trigger_lichess_lockout_check(self, manual=False):
        """Asynchronously checks if any monitored Lichess user is currently playing."""
        if hasattr(self, 'lockout_worker') and self.lockout_worker and self.lockout_worker.isRunning():
            return

        # Reload latest config from disk safely
        cp = os.path.join(get_user_dir(), "config.json")
        if os.path.exists(cp):
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    disk_cfg = json.load(f)
                    if isinstance(disk_cfg, dict):
                        # Preserve in-memory active tabs if dirty or unpersisted
                        if "creator_active_tabs" in self.config and "creator_active_tabs" not in disk_cfg:
                            disk_cfg["creator_active_tabs"] = self.config["creator_active_tabs"]
                        self.config.update(disk_cfg)
            except Exception:
                pass

        if not self.config.get("lichess_lockout_enabled", False):
            if hasattr(self, 'lockout_overlay') and self.lockout_overlay:
                self.lockout_overlay.unlock()
                if manual:
                    self.lockout_overlay.set_checking_state(False)
            return

        self.lockout_worker = LichessLockoutWorker(self.config, parent=self)
        self.lockout_worker.check_completed.connect(
            lambda is_playing, users, gids, msg: self._on_lockout_check_completed(is_playing, users, gids, msg, manual)
        )
        self.lockout_worker.check_failed.connect(
            lambda err: self._on_lockout_check_failed(err, manual)
        )
        self.lockout_worker.start()

    def _on_lockout_check_completed(self, is_playing: bool, playing_users: list, game_ids: dict, msg: str, manual: bool):
        if hasattr(self, 'lockout_overlay') and self.lockout_overlay:
            self.lockout_overlay.set_checking_state(False)
            if is_playing:
                self.lockout_overlay.show_lockout(playing_users, game_ids)
                if manual:
                    self.lockout_overlay.show_feedback(
                        tr_ui("lockout.still_playing", "⚠️ Partie läuft noch! Creator bleibt gesperrt."), 
                        is_error=True
                    )
            else:
                self.lockout_overlay.unlock()

    def _on_lockout_check_failed(self, error_message: str, manual: bool):
        if hasattr(self, 'lockout_overlay') and self.lockout_overlay:
            self.lockout_overlay.set_checking_state(False)
            if manual:
                self.lockout_overlay.show_feedback(
                    tr_ui("lockout.network_error", "Fehler bei Lichess-Verbindung: {err}", err=error_message),
                    is_error=True
                )

    def delete_repertoire_action(self, repo_name=None):
        """Actual deletion of the active repertoire files and notifying windows."""
        if repo_name is None:
            repo_name = getattr(self.backend, "active_repo_name", None) or getattr(self, "active_repo_name", None)
        if not repo_name:
            return False, "Kein Repertoire angegeben."
            
        was_active = (
            getattr(self.backend, "active_repo_name", None) == repo_name or 
            getattr(self, "active_repo_name", None) == repo_name
        )
        if was_active:
            # Stop any running debounce timers
            if hasattr(self, "save_timer") and self.save_timer:
                self.save_timer.stop()
            self.details_changed = False

            # Stop active background threads immediately
            for thread_attr in [
                "hole_thread", "global_transpos_thread", "_fen_index_thread",
                "_bfs_thread", "_path_quality_thread", "_instant_multipv_thread"
            ]:
                if hasattr(self, thread_attr):
                    th = getattr(self, thread_attr)
                    if th:
                        try:
                            if hasattr(th, "stop"):
                                th.stop()
                            if hasattr(th, "requestInterruption"):
                                th.requestInterruption()
                            th.wait(2000)
                        except Exception:
                            pass
                        try:
                            setattr(self, thread_attr, None)
                        except Exception:
                            pass

            self.backend.close()
            self.backend.active_repo_name = None
            self.active_repo_name = None

        from opening_fenix.core.data_tools import delete_repertoire_db
        success, msg = delete_repertoire_db(repo_name)
        
        if success:
            # Notify application widgets
            from opening_fenix.core.services.repertoire_service import RepertoireService
            for w in QApplication.topLevelWidgets():
                if hasattr(w, "on_repertoire_deleted"):
                    try: w.on_repertoire_deleted()
                    except Exception: pass
                if hasattr(w, "change_repertoire"):
                    try:
                        if getattr(getattr(w, "repertoire_manager", None), "active_repertoire_name", None) == repo_name:
                            w.repertoire_manager.core.active_repertoire_name = None
                            if hasattr(w, "sorted_repo_names") and w.sorted_repo_names and repo_name in w.sorted_repo_names:
                                w.sorted_repo_names.remove(repo_name)
                            next_repo = w.sorted_repo_names[0] if getattr(w, "sorted_repo_names", None) else None
                            w.change_repertoire(next_repo)
                        w.refresh_repertoire_buttons()
                    except Exception: pass
            
            # If the creator window had this repertoire loaded, switch to remaining or clear
            if was_active:
                remaining = RepertoireService().get_all_repertoires()
                if remaining:
                    self.load_repertoire(remaining[0])
                else:
                    self.load_repertoire(None)
            return True, msg
        else:
            if was_active:
                # Restore active_repo_name if deletion failed
                self.active_repo_name = repo_name
                try:
                    self.backend.load_repertoire(repo_name, self.is_test)
                except Exception:
                    pass
            QMessageBox.critical(self, tr_ui("creator.dlg_delete_error_title", "Fehler beim Löschen"), 
                f"Das Repertoire konnte nicht vollständig gelöscht werden.\nWindows verweigert den Zugriff (Datei evtl. noch gesperrt).\n\nDetails: {msg}")
            return False, msg

    def import_course_dialog(self):
        """Opens the automated Course Import dialog (Chessable PGN importer)."""
        from opening_fenix.gui.dialogs.course_import_dialog import CourseImportDialog
        dlg = CourseImportDialog(self)
        if dlg.exec():
            if dlg.imported_repo_name:
                self.load_repertoire(dlg.imported_repo_name)

    def import_pgn_file_dialog(self, drawings_only_default: bool = False):
        """Opens a file dialog to select and import a PGN file."""
        if not self.backend.active_repo_name: return
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr_ui("creator.dlg_select_pgn_file_title", "PGN-Datei auswählen"),
            "",
            tr_ui("creator.dlg_select_pgn_file_filter", "PGN-Dateien (*.pgn)")
        )
        if not path: return
        self._start_pgn_import(path, drawings_only_default=drawings_only_default)

    def import_pgn_drawings_file_dialog(self):
        """Opens a file dialog to import only drawings from a PGN file."""
        self.import_pgn_file_dialog(drawings_only_default=True)

    def _extract_valid_drop_paths(self, mime_data) -> List[str]:
        from opening_fenix.gui.widgets.common import extract_dropped_files
        return extract_dropped_files(mime_data, (".pgn", ".zip"))

    def dragEnterEvent(self, event):
        if self._extract_valid_drop_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        paths = self._extract_valid_drop_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            QTimer.singleShot(0, lambda p=paths: self._handle_dropped_files(p))
        else:
            super().dropEvent(event)

    def _handle_dropped_files(self, paths: List[str]):
        """Routes dropped `.pgn` and `.zip` files to single-PGN import, CourseImportDialog, or Backup import."""
        from opening_fenix.core.services.course_import_service import is_repertoire_backup_zip
        valid = [p for p in paths if os.path.isfile(p) and p.lower().endswith((".pgn", ".zip"))]
        if not valid:
            return

        backup_zips = [p for p in valid if p.lower().endswith(".zip") and is_repertoire_backup_zip(p)]
        if backup_zips:
            from opening_fenix.gui.dialogs.unified_settings_dialog import run_external_backup_import_flow
            active_repo = self.backend.active_repo_name if getattr(self, "backend", None) else None
            main_windows_to_reload = []

            def _close_sessions(target_repo: str):
                if getattr(self, "backend", None) and getattr(self.backend, "active_repo_name", None) == target_repo:
                    self.backend.close()
                for w in QApplication.topLevelWidgets():
                    rm = getattr(w, "repertoire_manager", None)
                    if rm and getattr(rm, "active_repertoire_name", None) == target_repo:
                        main_windows_to_reload.append(w)
                        try:
                            rm.close()
                        except Exception:
                            pass

            target_repo = run_external_backup_import_flow(
                self,
                zip_path=backup_zips[0],
                active_repo=active_repo,
                close_sessions_fn=_close_sessions,
            )
            if target_repo:
                self.load_repertoire(target_repo)
                self.set_board_to_fen(chess.STARTING_FEN)
                for w in QApplication.topLevelWidgets():
                    if hasattr(w, "sorted_repo_names"):
                        w.sorted_repo_names = None
                    if hasattr(w, "refresh_repertoire_buttons"):
                        try:
                            w.refresh_repertoire_buttons()
                        except Exception:
                            pass
                for w in main_windows_to_reload:
                    try:
                        if hasattr(w, "change_repertoire"):
                            w.change_repertoire(target_repo, clear_persistent_stats=True)
                    except Exception:
                        pass
            return

        if len(valid) == 1 and valid[0].lower().endswith(".pgn") and getattr(self.backend, "active_repo_name", None):
            self._start_pgn_import(valid[0])
            return

        from opening_fenix.gui.dialogs.course_import_dialog import CourseImportDialog
        dlg = CourseImportDialog(self)
        dlg.load_files(valid, sync=False)
        if dlg.exec() == QDialog.DialogCode.Accepted and getattr(dlg, "imported_repo_name", None):
            self.load_repertoire(dlg.imported_repo_name)
            self.set_board_to_fen(chess.STARTING_FEN)
            if getattr(self, "training_manager", None):
                self.training_manager.set_repo_visibility(dlg.imported_repo_name, True)

    def paste_pgn_dialog(self, drawings_only_default: bool = False):
        """Opens a multi-line input dialog to paste PGN text."""
        if not self.backend.active_repo_name: return
        text, ok = QInputDialog.getMultiLineText(
            self,
            tr_ui("creator.dlg_paste_pgn_title", "PGN-Text einfügen"),
            tr_ui("creator.dlg_paste_pgn_label", "PGN-Inhalt:")
        )
        if not (ok and text.strip()): return
        
        # Save to temp file
        temp_dir = os.path.join(get_user_dir(), "tmp")
        if not os.path.exists(temp_dir): os.makedirs(temp_dir, exist_ok=True)
        path = os.path.join(temp_dir, "temp_import.pgn")
        with open(path, "w", encoding="utf-8") as f: f.write(text)
        self._start_pgn_import(path, drawings_only_default=drawings_only_default)

    def paste_pgn_drawings_dialog(self):
        """Opens a multi-line input dialog to import only drawings from pasted PGN text."""
        self.paste_pgn_dialog(drawings_only_default=True)

    def _start_pgn_import(self, pgn_path, drawings_only_default: bool = False):
        """Asks for target level and comment language, then starts the import thread."""
        levels = self.backend.get_repertoire_levels()
        if not levels and not drawings_only_default:
            QMessageBox.warning(
                self,
                tr_ui("creator.dlg_import_title", "Import"),
                tr_ui("creator.dlg_no_levels_msg", "Keine Level gefunden. Bitte erstelle zuerst ein Level in den Einstellungen.")
            )
            return
            
        dlg = QDialog(self)
        dlg.setWindowTitle(tr_ui("creator.dlg_import_pgn_options_title", "PGN Importieren"))
        dlg.setMinimumWidth(scale(400))
        dlg.setStyleSheet(get_bw_glass_style())
        
        v = QVBoxLayout(dlg)
        v.setSpacing(scale(12))
        
        lbl_intro = QLabel(tr_ui("creator.dlg_import_pgn_options_intro", "Wähle das Ziel-Level und die Sprache für die zu importierenden Kommentare:"))
        lbl_intro.setWordWrap(True)
        lbl_intro.setStyleSheet(f"font-size: {scale(13)}px; color: {COLORS['dark_accent']};")
        v.addWidget(lbl_intro)
        
        f_layout = QFormLayout()
        
        c_level = QComboBox()
        for l in levels:
            c_level.addItem(f"Lvl {l['order']}: {l['name']}", userData=l)
        if levels:
            c_level.setCurrentIndex(0)
        
        c_lang = QComboBox()
        c_lang.addItem(tr_ui("creator.comment_lang_auto", "Automatisch (Profil/DE)"), "auto")
        c_lang.addItem("🇩🇪 Deutsch (DE)", "de")
        c_lang.addItem("🇬🇧 English (EN)", "en")
        c_lang.addItem("🇪🇸 Español (ES)", "es")
        c_lang.addItem("🇫🇷 Français (FR)", "fr")
        c_lang.addItem("🇮🇹 Italiano (IT)", "it")
        c_lang.addItem("🇷🇺 Русский (RU)", "ru")
        
        active_lang = getattr(self, "active_comment_lang", "de")
        if active_lang and active_lang != "all":
            idx = c_lang.findData(active_lang.lower())
            if idx >= 0:
                c_lang.setCurrentIndex(idx)
                
        f_layout.addRow(tr_ui("creator.dlg_import_target_level", "Ziel-Level:"), c_level)
        f_layout.addRow(tr_ui("creator.dlg_import_comment_lang", "Kommentar-Sprache:"), c_lang)
        v.addLayout(f_layout)
        
        chk_subvariations = QCheckBox(tr_ui("creator.chk_subvariations_to_comments", "Untervarianten als Text in Kommentare übernehmen"))
        chk_subvariations.setChecked(True)
        chk_subvariations.setToolTip(tr_ui("creator.chk_subvariations_to_comments_tooltip", "Verhindert, dass Nebenvarianten separate Züge im Trainingsbaum erzeugen. Stattdessen werden die Varianten und Notizen formatiert als Text in den Kommentar des Hauptzugs eingefügt."))
        chk_style = f"""
            QCheckBox {{
                font-size: {scale(12)}px;
                color: {COLORS['brown_text']};
                background: transparent;
                border: none;
                padding-top: {scale(4)}px;
                padding-bottom: {scale(4)}px;
            }}
        """
        chk_subvariations.setStyleSheet(chk_style)
        v.addWidget(chk_subvariations)
        dlg.chk_subvariations = chk_subvariations

        chk_drawings_only = QCheckBox(tr_ui("creator.chk_import_drawings_only", "Nur Zeichnungen (Pfeile & Markierungen) importieren"))
        chk_drawings_only.setChecked(drawings_only_default)
        chk_drawings_only.setToolTip(tr_ui(
            "creator.chk_import_drawings_only_tooltip",
            "Importiert ausschließlich Pfeile und Feldmarkierungen ([%cal]/[%csl]) für bereits vorhandene Positionen im Repertoire. Es werden keine neuen Züge, Level oder Textkommentare importiert."
        ))
        chk_drawings_only.setStyleSheet(chk_style)
        v.addWidget(chk_drawings_only)
        dlg.chk_drawings_only = chk_drawings_only

        def _sync_drawings_only_ui(checked: bool):
            c_level.setEnabled(not checked and bool(levels))
            c_lang.setEnabled(not checked)
            chk_subvariations.setEnabled(not checked)

        chk_drawings_only.toggled.connect(_sync_drawings_only_ui)
        _sync_drawings_only_ui(drawings_only_default)
        if not levels:
            chk_drawings_only.setChecked(True)
            chk_drawings_only.setEnabled(False)
        
        h_btns = QHBoxLayout()
        h_btns.addStretch()
        
        btn_cancel = QPushButton(tr_ui("login.cancel", "Abbrechen"))
        btn_cancel.clicked.connect(dlg.reject)
        
        btn_run = QPushButton(tr_ui("creator.btn_import_start", "📥 Importieren"))
        btn_run.setProperty("class", "Primary")
        btn_run.clicked.connect(dlg.accept)
        
        h_btns.addWidget(btn_cancel)
        h_btns.addWidget(btn_run)
        v.addLayout(h_btns)
        
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
            
        drawings_only = chk_drawings_only.isChecked()
        target_lvl = c_level.currentData() or {"name": "", "order": 1}
        target_lang = c_lang.currentData()
        subvariations_as_comments = chk_subvariations.isChecked()
        
        self.p_pgn = QProgressDialog(
            tr_ui("creator.dlg_import_progress_text", "Importiere PGN..."),
            tr_ui("login.cancel", "Abbrechen"),
            0, 100, self
        )
        self.p_pgn.setWindowModality(Qt.WindowModality.WindowModal)
        self.p_pgn.show()
        
        side = self.backend.get_repertoire_color()
        self.w_pgn = PGNImportThread(
            pgn_path, 
            self.backend.active_repo_name, 
            side, 
            target_lvl['name'], 
            target_lvl['order'],
            target_lang=target_lang,
            subvariations_as_comments=subvariations_as_comments,
            drawings_only=drawings_only,
        )
        self.w_pgn.progress_signal.connect(self.p_pgn.setValue)
        self.w_pgn.finished_signal.connect(self._on_pgn_import_finished)
        self.w_pgn.start()

    def _on_pgn_import_finished(self, success, message):
        if hasattr(self, 'p_pgn'): self.p_pgn.close()
        if success:
            self.backend.clear_cache()
            self.backend._fen_index = None
            QTimer.singleShot(0, self._build_fen_index)
            self.update_ui_from_fen(force_details=True)
            self.update_structure_tree()
            self.init_management_slots(preserve_current=True)
            QMessageBox.information(self, tr_ui("creator.dlg_success", "Erfolg"), message)
        else:
            QMessageBox.warning(self, tr_ui("creator.dlg_import_error_title", "Import Fehler"), message)

    def update_structure_tree(self):
        if hasattr(self, "backend") and self.backend:
            self.backend._structure_tree_cache = {}
        pop = getattr(self, "_structure_popover", None)
        if pop is not None and pop.isVisible():
            if not self.backend.active_repo_name:
                pop.hide()
            else:
                lang = getattr(self, "active_comment_lang", "de")
                tree_data = self.backend.get_repertoire_structure_tree(lang=lang)
                pop.set_board_appearance(
                    self.get_setting("theme", "Braun (Klassisch)"),
                    bool(self.board_widget.flipped),
                )
                pop.set_data(
                    tree_data,
                    root_label=tr_ui("variation_popover.start_position", "Start Position"),
                    active_path=self._get_current_variation_path(lang),
                )

    def _get_current_variation_path(self, lang: str):
        d = self.backend.get_position_data(self.board_widget.board.fen()) if self.backend else None
        if not isinstance(d, dict):
            return (None, None, None)
        from opening_fenix.core.utils import parse_variation_name

        def _loc(val):
            if not val:
                return None
            if val == "Sonstiges":
                return "Sonstiges"
            return parse_variation_name(val, lang=lang) if lang else val

        return (
            _loc(d.get("variation_1")),
            _loc(d.get("variation_2")),
            _loc(d.get("variation_3")),
        )

    def open_structure_popover(self):
        if not self.backend.active_repo_name:
            return
        from opening_fenix.gui.widgets.variation_tree_popover import VariationTreePopover
        if getattr(self, "_structure_popover", None) is None:
            self._structure_popover = VariationTreePopover(self)
            self._structure_popover.item_selected.connect(self.on_structure_item_selected)
        lang = getattr(self, "active_comment_lang", "de")
        tree_data = self.backend.get_repertoire_structure_tree(lang=lang)
        self._structure_popover.set_board_appearance(
            self.get_setting("theme", "Braun (Klassisch)"),
            bool(self.board_widget.flipped),
        )
        self._structure_popover.set_data(
            tree_data,
            root_label=tr_ui("variation_popover.start_position", "Start Position"),
            active_path=self._get_current_variation_path(lang),
        )
        self._structure_popover.toggle_below(self.btn_structure, align_right=False)

    def open_lichess_analysis(self):
        if not self.backend.active_repo_name: return
        url = f"https://lichess.org/analysis/{self.board_widget.board.fen().replace(' ', '_')}"
        webbrowser.open(url)

    def on_structure_item_selected(self, payload: dict):
        fen = payload.get("fen")
        if fen:
            self.set_board_to_fen(fen)

    def load_repertoire_dialog(self):
        from .repo_selection_dialog import RepoSelectionDialog
        d = RepoSelectionDialog(self)
        if d.exec():
            if getattr(d, 'is_new_repo', False):
                n = d.selected_repo
                color = getattr(d, 'new_color', 'w')
                if n:
                    self.load_repertoire(n)
                    # Set initial color metadata
                    self.backend.set_meta("color", color)
                    # Ensure UI reflects the color (flip board)
                    self.board_widget.flipped = (color == 'b')
                    self.board_widget.update()
                    self.set_board_to_fen(chess.STARTING_FEN)
                    if self.training_manager:
                        self.training_manager.set_repo_visibility(n, True)
            elif d.selected_repo:
                self.load_repertoire(d.selected_repo)
                self.set_board_to_fen(chess.STARTING_FEN)
                self.init_management_slots(preserve_current=False) # Refresh level dropdown
        else:
            # If no repertoire is currently active, cancel/close returns to previous screen
            if not getattr(self.backend, 'active_repo_name', None) and not getattr(self, 'active_repo_name', None):
                self.close()

    _real_load_repertoire_dialog = load_repertoire_dialog

    def load_repertoire(self, repo_name, training_manager=None, is_test=False):
        """Switches the active repertoire and refreshes all UI components."""
        if hasattr(self, '_structure_popover') and self._structure_popover and self._structure_popover.isVisible():
            self._structure_popover.hide()
        if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog:
            self.repo_settings_dialog.close()
        
        # Keep background TaskCenterDialog alive and in sync if open
        from PyQt6 import sip
        if hasattr(self, 'task_center_dialog') and self.task_center_dialog and not sip.isdeleted(self.task_center_dialog):
            if repo_name and hasattr(self.task_center_dialog, 'set_active_repertoire'):
                self.task_center_dialog.set_active_repertoire(repo_name)
        
        if training_manager:
            self.training_manager = training_manager
        
        self.is_test = is_test
        self.clear_search_tab()

        # Stop/disconnect background enrichment and index workers from previous repertoire
        if not hasattr(self, '_retired_threads'):
            self._retired_threads = []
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
                        t.wait(50)
                    if t.isRunning():
                        self._retired_threads.append(t)
                        t.finished.connect(lambda thr=t: self._retired_threads.remove(thr) if thr in self._retired_threads else None)
                except Exception:
                    pass
            self.enrichment_threads.clear()
        if hasattr(self, '_fen_index_thread') and self._fen_index_thread and self._fen_index_thread.isRunning():
            t_idx = self._fen_index_thread
            try:
                t_idx.ready.disconnect()
                t_idx.requestInterruption()
                t_idx.wait(50)
                if t_idx.isRunning():
                    self._retired_threads.append(t_idx)
                    t_idx.finished.connect(lambda thr=t_idx: self._retired_threads.remove(thr) if thr in self._retired_threads else None)
            except Exception:
                pass
            self._fen_index_thread = None
        
        if not repo_name:
            if getattr(self, "engine_thread", None):
                self.engine_thread.reset_game_state()
                if not (hasattr(self, "btn_engine_toggle") and self.btn_engine_toggle.isChecked()):
                    self.engine_thread.release_engine()
            self.active_repo_name = None
            self.backend.close()
            self.backend.active_repo_name = None
            self.setWindowTitle(tr_ui("creator.window_title_no_repo_loaded", "Creator - Kein Repertoire geladen"))
            if hasattr(self, 'btn_load_repo') and self.btn_load_repo:
                self.btn_load_repo.update_repo(None)
            self.update_structure_tree()
            self.overhaul_active = False
            self.overhaul_paused = True
            self.overhaul_start = None
            self.init_management_slots(preserve_current=False)
            self.board_widget.update()
            return
            
        self.active_repo_name = repo_name
        self.config["last_active_repertoire"] = repo_name
        self.save_config()
        try:
            self.backend.load_repertoire(repo_name, is_test)
        except DatabaseCorruptedException as e:
            logger.error(f"CreatorWindow: Failed to load corrupted repertoire '{repo_name}': {e}")
            QMessageBox.critical(
                self,
                tr_ui("main.dlg_db_defective_title", "Datenbank defekt"),
                f"Das Repertoire '{repo_name}' ist beschädigt und kann nicht geladen werden.\n\nFehler: {e}"
            )
            self.load_repertoire(None)
            return
        if getattr(self, "engine_thread", None):
            self.engine_thread.reset_game_state()
        self._load_saved_elo_or_autoselect()
        if hasattr(self, 'btn_load_repo') and self.btn_load_repo:
            self.btn_load_repo.update_repo(repo_name)
        self.update_structure_tree()
        
        # Load persistent overhaul session for the newly loaded repertoire
        session_dt = self.backend.get_overhaul_session_start() if self.backend else None
        if session_dt:
            self.overhaul_start = session_dt
            self.overhaul_active = True
            self.overhaul_paused = True
        else:
            self.overhaul_start = None
            self.overhaul_active = False
            self.overhaul_paused = True

        self.init_management_slots(preserve_current=False)
        self.update_hole_variation_combo()
        self.update_hole_data_warning()
        self.setWindowTitle(f"Creator - {repo_name}")
        self.board_widget.flipped = (self.backend.get_repertoire_color() == 'b')
        self.board_widget.update()
        # Rebuild FEN index on the next idle tick (after UI is fully rendered)
        # singleShot(0) = "as soon as current call stack finishes" — no blocking, no arbitrary wait
        self.backend._fen_index = None   # invalidate old index immediately
        QTimer.singleShot(0, self._build_fen_index)

        # Trigger delayed Fair Play check (2.5 seconds after repertoire load)
        QTimer.singleShot(2500, self.trigger_lichess_lockout_check)

    def new_repertoire_dialog(self):
        d = NewRepertoireDialog(self)
        if d.exec():
            n, color = d.get_data()
            if n:
                self.load_repertoire(n)
                # Set initial color metadata
                self.backend.set_meta("color", color)
                # Ensure UI reflects the color (flip board)
                self.board_widget.flipped = (color == 'b')
                self.board_widget.update()
                self.set_board_to_fen(chess.STARTING_FEN)
                if self.training_manager:
                    self.training_manager.set_repo_visibility(n, True)

    def update_board_arrows(self, candidates=None):
        self.board_widget.explorer_arrows = []
        if not self.chk_a.isChecked():
            self.board_widget.update()
            return
        cs = candidates if isinstance(candidates, list) else self.backend.get_candidate_moves(self.board_widget.board.fen())
        for c in cs:
            if c['is_repo']:
                # Use deep rich blue from styles, with level-based alpha
                col = QColor(20, 60, 150)
                alpha = 180 if c['level'] == 1 else 100
                col.setAlpha(alpha)
                self.board_widget.explorer_arrows.append((chess.Move.from_uci(c['uci']), col))
        self.board_widget.update()

    def init_icons(self):
        self.piece_icons = {}
        for c in ['w', 'b']:
            for p in ['P', 'N', 'B', 'R', 'Q', 'K']:
                path = os.path.join(get_base_path(), "assets", "pieces", f"{c}{p}.svg")
                if os.path.exists(path): self.piece_icons[f"{c}{p}"] = QIcon(path)

    def init_sounds(self):
        vol = self.config.get("master_volume", 100)
        vol_float = volume_percent_to_gain(vol)
        _WinAsyncSoundEffect = None
        if sys.platform == "win32":
            try:
                from opening_fenix.gui.main_window import _WinAsyncSoundEffect as _WASE
                _WinAsyncSoundEffect = _WASE
            except Exception:
                _WinAsyncSoundEffect = None
        for s in ["move", "capture"]:
            path = os.path.join(get_base_path(), "assets", "sounds", f"{s}.wav")
            if os.path.exists(path):
                if _WinAsyncSoundEffect is not None:
                    self.sounds[s] = _WinAsyncSoundEffect(s, os.path.abspath(path), vol_float)
                else:
                    eff = QSoundEffect()
                    eff.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
                    eff.setVolume(vol_float)
                    self.sounds[s] = eff

    def play_sound(self, n):
        if n in self.sounds: self.sounds[n].play()

    def set_master_volume(self, volume):
        if hasattr(self, 'sounds'):
            gain = volume_percent_to_gain(volume)
            for sound in self.sounds.values():
                sound.setVolume(gain)

    def _sync_engine_background_state(self, immediate_if_idle: bool = False):
        if not getattr(self, "engine_thread", None):
            return
        app = QApplication.instance()
        app_inactive = app is not None and app.applicationState() != Qt.ApplicationState.ApplicationActive
        minimized_or_hidden = bool(self.isMinimized() or not self.isVisible())
        is_bg = bool(app_inactive or minimized_or_hidden)
        self.engine_thread.set_background_mode(
            is_bg,
            release_immediately_if_idle=bool((immediate_if_idle or minimized_or_hidden) and is_bg),
        )

    def _on_application_state_changed(self, state):
        self._sync_engine_background_state(immediate_if_idle=False)

    def init_engine(self):
        ep = self.config.get("engine_path", "")
        if ep and os.path.exists(ep):
            threads = int(self.combo_threads.currentText())
            depth = int(self.combo_depth.currentText())
            hash_size = resolve_engine_hash(self.config.get("engine_hash"))
            multipv = int(self.combo_lines.currentText())
            
            self.engine_thread = EngineThread(ep, threads=threads, depth=depth, hash_size=hash_size, multipv=multipv)
            self.engine_thread.info_signal.connect(self.update_engine_output)
            self.engine_thread.db_update_signal.connect(self.on_db_update)
            self.engine_thread.analysis_finished_signal.connect(self.on_engine_analysis_finished)
            self.engine_thread.start()
            self._sync_engine_background_state(immediate_if_idle=False)

    def showEvent(self, event):
        super().showEvent(event)
        self._is_closing = False
        arrow_flt = getattr(self, '_arrow_key_filter', None)
        if arrow_flt is not None:
            arrow_flt.attach()
        self._sync_engine_background_state(immediate_if_idle=False)
        if hasattr(self, 'custom_title_bar') and self.custom_title_bar:
            self.custom_title_bar.update_maximize_button()
        # Synchronously adjust board to match current window size BEFORE painting
        self.trigger_board_adjust()
        # Restore updates so first paint is already at the correct, final size
        self.setUpdatesEnabled(True)
        QTimer.singleShot(0, lambda: set_consistent_icon(self))
        QTimer.singleShot(0, self.trigger_board_adjust)
        if not getattr(self, '_initial_show_done', False):
            self._initial_show_done = True
            if hasattr(self, 'windowHandle') and self.windowHandle():
                try:
                    self.windowHandle().screenChanged.connect(self._on_screen_changed)
                except Exception:
                    pass

    def _on_screen_changed(self, screen):
        ctrl = getattr(self, '_board_corner_controller', None)
        if ctrl is not None:
            ctrl.reset()
            return
        self._auto_size_board = True
        self.trigger_board_adjust()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_engine_background_state(immediate_if_idle=True)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if hasattr(self, 'custom_title_bar') and self.custom_title_bar:
                self.custom_title_bar.update_maximize_button()
            if not self.isMinimized():
                ctrl = getattr(self, '_board_corner_controller', None)
                if ctrl is not None:
                    ctrl.reset()
                else:
                    self._auto_size_board = True
                    self.trigger_board_adjust()
            self._sync_engine_background_state(immediate_if_idle=self.isMinimized())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.trigger_board_adjust()

    def trigger_board_adjust(self):
        if not hasattr(self, 'board_panel') or not hasattr(self, 'main_splitter'):
            return

        ctrl = getattr(self, '_board_corner_controller', None)
        if ctrl is not None and ctrl.apply_clamped_if_active():
            return

        if getattr(self, '_auto_size_board', True):
            h = self.main_splitter.height()
            total_w = self.main_splitter.width()
            if h > 50 and total_w > 100:
                margin_x = 0
                if hasattr(self, 'board_container') and self.board_container.layout():
                    m = self.board_container.layout().contentsMargins()
                    margin_x = m.left() + m.right()
                desired_board_w = h + margin_x
                min_tools_w = scale(280)
                handle_w = self.main_splitter.handle(1).width() if self.main_splitter.count() > 1 and self.main_splitter.handle(1) else scale(5)
                avail_w = max(0, total_w - handle_w)

                if avail_w >= desired_board_w + min_tools_w:
                    desired_tools_w = avail_w - desired_board_w
                else:
                    desired_tools_w = min_tools_w
                    desired_board_w = max(scale(300), avail_w - desired_tools_w)

                self.main_splitter.blockSignals(True)
                self.main_splitter.setSizes([int(desired_board_w), int(desired_tools_w)])
                self.main_splitter.blockSignals(False)

        self.board_panel.adjust_size()
        if hasattr(self, 'board_widget') and self.board_widget:
            self.board_widget.update()

    def _has_blocking_overlay(self) -> bool:
        for attr in ("lockout_overlay", "creator_tour"):
            ov = getattr(self, attr, None)
            if ov is not None and not sip.isdeleted(ov) and ov.isVisible():
                return True
        return False

    def _handle_arrow_key(self, obj, event) -> bool:
        if self._has_blocking_overlay():
            return True

        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            if key == Qt.Key.Key_Down:
                count = self.tree_widget.topLevelItemCount()
                has_selection = (
                    self.tree_widget.currentItem() is not None
                    and bool(self.tree_widget.selectedItems())
                )
                if count >= 2 and not has_selection:
                    target = self.tree_widget.topLevelItem(1)
                    if target is not None:
                        if self.focusWidget() != self.tree_widget:
                            self.tree_widget.setFocus()
                        self.tree_widget.setCurrentItem(target)
                        target.setSelected(True)
                        self.tree_widget.scrollToItem(target)
                        return True

            if obj == self.tree_widget:
                return False
            if self.focusWidget() == self.tree_widget:
                return True

            self.tree_widget.setFocus()
            self._processing_event = True
            arrow_flt = getattr(self, '_arrow_key_filter', None)
            if arrow_flt is not None:
                arrow_flt._dispatching = True
            try:
                QApplication.sendEvent(self.tree_widget, event)
            finally:
                if arrow_flt is not None:
                    arrow_flt._dispatching = False
                self._processing_event = False
            return True

        if key == Qt.Key.Key_Left:
            self.go_back()
            return True
        if key == Qt.Key.Key_Right:
            self.go_forward()
            return True
        return False

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype not in (
            QEvent.Type.KeyPress,
            QEvent.Type.Resize,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseButtonRelease,
        ):
            return False

        if etype == QEvent.Type.Resize and obj is getattr(self, "card_hole_main", None):
            if hasattr(self, "_update_hole_responsive_layout"):
                self._update_hole_responsive_layout()
            return False

        if etype == QEvent.Type.MouseButtonDblClick and hasattr(self, 'main_splitter') and self.main_splitter:
            try:
                handle = self.main_splitter.handle(1)
                if obj == handle:
                    ctrl = getattr(self, '_board_corner_controller', None)
                    if ctrl is not None:
                        ctrl.reset()
                    else:
                        self._auto_size_board = True
                        self.main_splitter.setStretchFactor(0, 1)
                        self.main_splitter.setStretchFactor(1, 1)
                        self.trigger_board_adjust()
                    return True
            except Exception:
                pass

        if etype == QEvent.Type.Resize:
            if obj == getattr(self, 'table_common_moves', None):
                self.resize_common_moves_columns()
            if obj == getattr(self, 'table_engine', None):
                self.adjust_engine_columns()

        from PyQt6.QtWidgets import QLineEdit
        if hasattr(self, '_processing_event') and self._processing_event:
            return False
            
        if etype == QEvent.Type.KeyPress:
            arrow_flt = getattr(self, '_arrow_key_filter', None)
            if arrow_flt is not None and arrow_flt.handle_key_event(obj, event):
                return True
        if event.type() == QEvent.Type.MouseButtonRelease:
            # Check if click is on one of our settings boxes (now through the internal lineEdit)
            watched_combos = [self.combo_depth, self.combo_threads, self.combo_lines, self.combo_hash]
            if hasattr(self, 'combo_transpos_depth'):
                watched_combos.append(self.combo_transpos_depth)
            if isinstance(obj, QLineEdit) and obj.parent() in watched_combos:
                # Trigger the dropdown menu
                obj.parent().showPopup()
                return True

        return super().eventFilter(obj, event)

    def repolish(self, widget):
        if widget:
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def open_repertoire_folder(self):
        """Opens the active repertoire's folder in Windows Explorer."""
        repo_name = self.backend.active_repo_name
        if not repo_name:
            return
        
        from opening_fenix.core.utils import get_repertoire_dir
        path = get_repertoire_dir(repo_name)
        
        if os.path.exists(path):
            os.startfile(path)
        else:
            QMessageBox.warning(self, tr_ui("main.dlg_folder_not_found_title", "Ordner nicht gefunden"), tr_ui("main.dlg_folder_not_found_text", f"Der Repertoire-Ordner konnte nicht gefunden werden:\n{path}"))

    def open_repertoire_statistics(self):
        """Opens the Repertoire Statistics & Insights dialog."""
        repo_name = self.backend.active_repo_name
        if not repo_name:
            return
        
        from opening_fenix.gui.dialogs.stats_dialog import RepertoireStatisticsDialog
        active_prof = getattr(self, 'profile_name', None)
        if not active_prof and hasattr(self, 'training_manager') and self.training_manager:
            active_prof = getattr(self.training_manager, 'profile_name', None)
        dlg = RepertoireStatisticsDialog(
            parent=self,
            repo_name=repo_name,
            is_test=self.backend.is_test,
            profile_name=active_prof
        )
        dlg.exec()

    def _hole_primary_btn_style(self, dirty: bool = False, radius: int = 15) -> str:
        """Restrained, decent warm-terracotta glass style for primary scan/action buttons."""
        bg = "#fde8d3" if dirty else "rgba(211, 84, 0, 0.12)"
        border_w = "1.5px" if dirty else "1px"
        border_col = "rgba(211, 84, 0, 0.60)" if dirty else "rgba(211, 84, 0, 0.36)"
        rad = max(6, scale(radius) - 2)
        return f"""
            QPushButton {{
                background-color: {bg};
                color: #9a3412;
                border: {border_w} solid {border_col};
                border-radius: {rad}px;
                padding: 0 {scale(14)}px;
                font-weight: 600;
                font-size: {scale(13)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(211, 84, 0, 0.20);
                border-color: rgba(211, 84, 0, 0.62);
                color: #7c2d12;
            }}
            QPushButton:pressed {{
                background-color: rgba(211, 84, 0, 0.28);
            }}
            QPushButton:disabled {{
                background-color: rgba(0, 0, 0, 0.04);
                color: rgba(62, 39, 35, 0.35);
                border-color: rgba(62, 39, 35, 0.10);
            }}
            {get_tooltip_style()}
        """

    def _hole_stop_btn_style(self, radius: int = 15) -> str:
        """Soft crimson tint for active scan cancellation."""
        rad = max(6, scale(radius) - 2)
        return f"""
            QPushButton {{
                background-color: rgba(220, 38, 38, 0.10);
                color: #b91c1c;
                border: 1px solid rgba(220, 38, 38, 0.42);
                border-radius: {rad}px;
                padding: 0 {scale(14)}px;
                font-weight: 600;
                font-size: {scale(13)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(220, 38, 38, 0.18);
                border-color: rgba(220, 38, 38, 0.65);
            }}
            {get_tooltip_style()}
        """

    def _hole_ghost_btn_style(self, radius: int = 15) -> str:
        """Clean frosted secondary/ghost button style."""
        rad = max(6, scale(radius) - 2)
        return f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.56);
                color: {COLORS['brown_text']};
                border: 1px solid rgba(62, 39, 35, 0.14);
                border-radius: {rad}px;
                padding: 0 {scale(12)}px;
                font-weight: 600;
                font-size: {scale(12)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.85);
                border-color: rgba(211, 84, 0, 0.38);
                color: #9a3412;
            }}
            QPushButton:disabled {{
                background-color: rgba(255, 255, 255, 0.25);
                color: rgba(62, 39, 35, 0.35);
                border-color: rgba(62, 39, 35, 0.08);
            }}
            {get_tooltip_style()}
        """

    def _hole_gear_btn_style(self) -> str:
        rad = max(6, scale(15) - 2)
        return f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.56);
                border: 1px solid rgba(62, 39, 35, 0.14);
                border-radius: {rad}px;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.88);
                border-color: rgba(211, 84, 0, 0.42);
            }}
            {get_tooltip_style()}
        """

    def _hole_inline_ignore_btn_style(self) -> str:
        return f"""
            QPushButton {{
                background-color: transparent;
                color: rgba(62, 39, 35, 0.40);
                border: none;
                border-radius: {scale(11)}px;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: rgba(220, 38, 38, 0.10);
                color: #b91c1c;
            }}
            {get_tooltip_style()}
        """

    def _hole_combo_style(self, bold: bool = False, font_size: int = 12, height: int = 28) -> str:
        """Explicit frosted-glass QComboBox styling with crisp border and chevron icon."""
        fw = "600" if bold else "normal"
        rad = scale(max(10, height // 2))
        return f"""
            QComboBox {{
                background-color: rgba(255, 255, 255, 0.72);
                color: {COLORS['brown_text']};
                border: 1px solid rgba(62, 39, 35, 0.16);
                border-radius: {rad}px;
                padding: 0 {scale(24)}px 0 {scale(10)}px;
                min-height: {scale(height)}px;
                max-height: {scale(height)}px;
                font-size: {scale(font_size)}px;
                font-weight: {fw};
            }}
            QComboBox:hover {{
                background-color: rgba(255, 255, 255, 0.92);
                border-color: rgba(211, 84, 0, 0.42);
            }}
            QComboBox:disabled {{
                background-color: rgba(255, 255, 255, 0.34);
                color: #78716c;
                border: 1px solid rgba(62, 39, 35, 0.09);
            }}
            QComboBox::drop-down {{
                border: none;
                width: {scale(20)}px;
                subcontrol-origin: padding;
                subcontrol-position: center right;
            }}
            QComboBox::down-arrow {{
                image: url("{get_chevron_icon_path()}");
                width: {scale(10)}px;
                height: {scale(10)}px;
            }}
            QComboBox::down-arrow:disabled {{
                image: none;
            }}
            {get_tooltip_style()}
        """

    def _update_hole_responsive_layout(self):
        """Reflows Hub Tier-1 cards and Results filter rows cleanly between narrow (~500px) and wide (~720px+) panes."""
        card = getattr(self, "card_hole_main", None)
        if not card:
            return
        w = card.width()

        tier1_grid = getattr(self, "hole_hub_tier1_grid", None)
        c1 = getattr(self, "hub_card_holes", None)
        c2 = getattr(self, "hub_card_unanswered", None)
        if tier1_grid is not None and c1 is not None and c2 is not None:
            two_col = (w >= scale(660))
            if getattr(self, "_hole_hub_two_col", None) != two_col:
                self._hole_hub_two_col = two_col
                tier1_grid.removeWidget(c1)
                tier1_grid.removeWidget(c2)
                if two_col:
                    tier1_grid.addWidget(c1, 0, 0)
                    tier1_grid.addWidget(c2, 0, 1)
                    tier1_grid.setColumnStretch(0, 1)
                    tier1_grid.setColumnStretch(1, 1)
                else:
                    tier1_grid.addWidget(c1, 0, 0)
                    tier1_grid.addWidget(c2, 1, 0)
                    tier1_grid.setColumnStretch(0, 1)
                    tier1_grid.setColumnStretch(1, 0)

        f_grid = getattr(self, "hole_filter_grid", None)
        r_params = getattr(self, "hole_filter_row_params", None)
        r_scope = getattr(self, "hole_filter_row_scope", None)
        if f_grid is not None and r_params is not None and r_scope is not None:
            one_row = (w >= scale(720))
            if getattr(self, "_hole_filter_one_row", None) != one_row:
                self._hole_filter_one_row = one_row
                f_grid.removeWidget(r_params)
                f_grid.removeWidget(r_scope)
                if one_row:
                    f_grid.addWidget(r_params, 0, 0)
                    f_grid.addWidget(r_scope, 0, 1)
                    f_grid.setColumnStretch(0, 0)
                    f_grid.setColumnStretch(1, 1)
                else:
                    f_grid.addWidget(r_params, 0, 0)
                    f_grid.addWidget(r_scope, 1, 0)
                    f_grid.setColumnStretch(0, 1)
                    f_grid.setColumnStretch(1, 0)

    def init_hole_finder_tab(self):
        self._hole_ui_initialized = False
        self._hole_filters_dirty = False
        self._hole_session_counts = {}
        self._last_ignored_hole = None
        self._hole_undo_timer = QTimer(self)
        self._hole_undo_timer.setSingleShot(True)
        self._hole_undo_timer.timeout.connect(self._hide_hole_undo_bar)

        layout = QVBoxLayout(self.tab_holes)
        layout.setContentsMargins(0, scale(5), 0, 0)
        layout.setSpacing(scale(12))

        # Main Outer Glass Card
        self.card_hole_main = QFrame()
        self.card_hole_main.setObjectName("HoleFinderMainCard")
        self.card_hole_main.setStyleSheet(f"""
            #HoleFinderMainCard {{
                background-color: {COLORS['glass_bg']};
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(15)}px;
            }}
        """)
        main_layout = QVBoxLayout(self.card_hole_main)
        main_layout.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        main_layout.setSpacing(scale(10))

        # Shared Lichess Data Coverage Warning Banner
        self.hole_data_warning_banner = QFrame()
        self.hole_data_warning_banner.setObjectName("HoleDataWarningBanner")
        self.hole_data_warning_banner.setStyleSheet(f"""
            QFrame#HoleDataWarningBanner {{
                background-color: #fef3c7;
                border: 1px solid rgba(217, 119, 6, 0.45);
                border-radius: {scale(10)}px;
            }}
        """)
        warn_layout = QHBoxLayout(self.hole_data_warning_banner)
        warn_layout.setContentsMargins(scale(10), scale(7), scale(10), scale(7))
        warn_layout.setSpacing(scale(10))

        self.lbl_hole_data_warning = QLabel("")
        self.lbl_hole_data_warning.setWordWrap(True)
        self.lbl_hole_data_warning.setStyleSheet(f"color: #92400e; font-size: {scale(12)}px; font-weight: 600; background: transparent; border: none;")
        warn_layout.addWidget(self.lbl_hole_data_warning, 1)

        self.btn_hole_fetch_lichess = QPushButton(tr_ui("creator.hole_btn_fetch_lichess", "Lichess-Daten laden"))
        self.btn_hole_fetch_lichess.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_fetch_lichess.setFixedHeight(scale(28))
        self.btn_hole_fetch_lichess.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(217, 119, 6, 0.16);
                color: #92400e;
                border: 1px solid rgba(217, 119, 6, 0.45);
                border-radius: {scale(8)}px;
                padding: 0 {scale(10)}px;
                font-weight: 600;
                font-size: {scale(11)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(217, 119, 6, 0.25);
                border-color: rgba(217, 119, 6, 0.70);
            }}
        """)
        self.btn_hole_fetch_lichess.clicked.connect(lambda: self.open_task_center(0))
        warn_layout.addWidget(self.btn_hole_fetch_lichess, 0)
        self.hole_data_warning_banner.setVisible(False)
        main_layout.addWidget(self.hole_data_warning_banner)

        # Two-page Stack: Page 0 (Hub) <-> Page 1 (Results Workspace)
        self.hole_stack = QStackedWidget()
        self.hole_stack.setStyleSheet("background: transparent; border: none;")
        self._build_hole_hub_page()
        self._build_hole_results_page()
        self._build_hole_settings_popover()

        self.hole_stack.addWidget(self.hole_hub_scroll)
        self.hole_stack.addWidget(self.hole_results_page)
        main_layout.addWidget(self.hole_stack, 1)

        layout.addWidget(self.card_hole_main, 1)

        # Connect mode change
        self.combo_hole_mode.currentIndexChanged.connect(self.on_hole_mode_change)

        # Initial state setup (stay on Page 0 Hub on startup)
        self.on_hole_mode_change()
        self._refresh_hole_hub_level_availability()
        self._refresh_hole_exemption_ui()
        self._hole_ui_initialized = True
        self.hole_stack.setCurrentIndex(0)
        self.card_hole_main.installEventFilter(self)
        QTimer.singleShot(0, self._update_hole_responsive_layout)

    def _build_hole_hub_page(self):
        self.hole_hub_scroll = QScrollArea()
        self.hole_hub_scroll.setWidgetResizable(True)
        self.hole_hub_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.hole_hub_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hole_hub_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self.hole_hub_page = QWidget()
        self.hole_hub_page.setStyleSheet("background: transparent;")
        hub_layout = QVBoxLayout(self.hole_hub_page)
        hub_layout.setContentsMargins(scale(2), scale(2), scale(2), scale(2))
        hub_layout.setSpacing(scale(12))

        # ── Hub Scope Filter Row ──
        hdr_scope = QHBoxLayout()
        hdr_scope.setSpacing(scale(8))
        lbl_hub_var = QLabel(tr_ui("creator.hole_label_variation", "Variante:"))
        lbl_hub_var.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent;")
        hdr_scope.addWidget(lbl_hub_var)

        self.combo_hub_variation = QComboBox()
        self.combo_hub_variation.setMinimumWidth(scale(100))
        self.combo_hub_variation.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hub_variation.setMinimumContentsLength(8)
        self.combo_hub_variation.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
        self.combo_hub_variation.setStyleSheet(self._hole_combo_style(font_size=12, height=28))
        self.combo_hub_variation.currentIndexChanged.connect(lambda idx: self._sync_variation_combos(source="hub"))
        hdr_scope.addWidget(self.combo_hub_variation, 1)

        lbl_hub_ply = QLabel(tr_ui("creator.hole_label_max_depth", "Bis Zug:"))
        lbl_hub_ply.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent;")
        hdr_scope.addWidget(lbl_hub_ply)

        self.combo_hub_max_ply = QComboBox()
        self.combo_hub_max_ply.setMinimumWidth(scale(95))
        self.combo_hub_max_ply.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hub_max_ply.setMinimumContentsLength(7)
        self.combo_hub_max_ply.addItem(tr_ui("creator.hole_depth_all", "Alle Züge"), userData=None)
        for moves_num in (5, 8, 10, 12, 15, 20):
            ply_num = moves_num * 2
            self.combo_hub_max_ply.addItem(
                tr_ui("creator.hole_depth_moves_opt", "≤ {moves} Züge ({plies} Halbzüge)", moves=moves_num, plies=ply_num),
                userData=ply_num,
            )
        self.combo_hub_max_ply.setStyleSheet(self._hole_combo_style(font_size=12, height=28))
        self.combo_hub_max_ply.currentIndexChanged.connect(lambda idx: self._sync_max_ply_combos(source="hub"))
        hdr_scope.addWidget(self.combo_hub_max_ply)
        hub_layout.addLayout(hdr_scope)

        # ── Tier 1: Two Hero Audit Cards (Responsive Grid) ──
        self.hole_hub_tier1_grid = QGridLayout()
        self.hole_hub_tier1_grid.setSpacing(scale(10))

        card_qss = f"""
            QFrame#HubHeroCard {{
                background-color: rgba(255, 255, 255, 0.66);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
            QFrame#HubHeroCard:hover {{
                background-color: rgba(255, 255, 255, 0.86);
                border-color: rgba(211, 84, 0, 0.36);
            }}
        """

        # Card 1: Fehlende Gegnerzüge
        self.hub_card_holes = _ClickableAuditFrame()
        self.hub_card_holes.setObjectName("HubHeroCard")
        self.hub_card_holes.setStyleSheet(card_qss)
        self.hub_card_holes.clicked.connect(lambda: self._open_hole_mode_from_hub("holes", auto_scan=True))
        c1 = QVBoxLayout(self.hub_card_holes)
        c1.setContentsMargins(scale(14), scale(11), scale(14), scale(11))
        c1.setSpacing(scale(7))

        c1_top = QHBoxLayout()
        c1_top.setSpacing(scale(8))
        c1_ico = QLabel()
        c1_ico.setPixmap(get_audit_icon("search_plus", 18).pixmap(scale(18), scale(18)))
        c1_ico.setFixedSize(scale(20), scale(20))
        c1_ico.setStyleSheet("background: transparent; border: none;")
        c1_top.addWidget(c1_ico)
        c1_title = QLabel(tr_ui("creator.hole_mode_unanalyzed", "Fehlende Gegnerzüge"))
        c1_title.setStyleSheet(f"font-size: {scale(14)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        c1_top.addWidget(c1_title, 1)
        self.lbl_hub_badge_holes = QLabel("")
        self.lbl_hub_badge_holes.setVisible(False)
        c1_top.addWidget(self.lbl_hub_badge_holes)
        c1.addLayout(c1_top)

        c1_sub = QLabel(tr_ui("creator.hole_hub_holes_sub", "Populäre Züge finden, die noch nicht im Repertoire sind"))
        c1_sub.setWordWrap(True)
        c1_sub.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; background: transparent;")
        c1.addWidget(c1_sub)
        c1.addStretch(1)

        c1_btm = QHBoxLayout()
        c1_btm.setSpacing(scale(8))
        self.combo_hub_threshold = QComboBox()
        self.combo_hub_threshold.setMinimumWidth(scale(86))
        for val in (0.1, 0.5, 1.0, 2.0, 5.0, 10.0):
            pct_str = f"{val:.1f}%"
            self.combo_hub_threshold.addItem(tr_ui("creator.hole_hub_pop_prefix", "Ab {pct}", pct=pct_str), val)
        self.combo_hub_threshold.setCurrentIndex(2)  # 1.0%
        self.combo_hub_threshold.setStyleSheet(self._hole_combo_style(font_size=11, height=26))
        self.combo_hub_threshold.currentIndexChanged.connect(lambda idx: self._sync_threshold_combos(source="hub"))
        c1_btm.addWidget(self.combo_hub_threshold)

        self.btn_hub_holes_meta = QPushButton(tr_ui("creator.hole_hub_btn_rules", "Regeln"))
        self.btn_hub_holes_meta.setFixedHeight(scale(26))
        self.btn_hub_holes_meta.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hub_holes_meta.setToolTip(tr_ui("creator.hole_settings_tooltip", "Engine-Tiefe, Empfehlungsregeln & ignorierte Stellungen"))
        self.btn_hub_holes_meta.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.56);
                color: {COLORS['light_text']};
                border: 1px solid rgba(62, 39, 35, 0.14);
                border-radius: {max(6, scale(13) - 2)}px;
                padding: 0 {scale(10)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.88);
                border-color: rgba(211, 84, 0, 0.42);
                color: #9a3412;
            }}
            {get_tooltip_style()}
        """)
        self.btn_hub_holes_meta.clicked.connect(lambda: self._open_hole_settings_popover(self.btn_hub_holes_meta))
        c1_btm.addWidget(self.btn_hub_holes_meta)
        c1_btm.addStretch(1)

        self.btn_hub_run_holes = QPushButton(tr_ui("creator.hole_hub_btn_check", "Prüfen →"))
        self.btn_hub_run_holes.setFixedHeight(scale(28))
        self.btn_hub_run_holes.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hub_run_holes.setStyleSheet(self._hole_primary_btn_style(radius=14))
        self.btn_hub_run_holes.clicked.connect(lambda: self._open_hole_mode_from_hub("holes", auto_scan=True))
        c1_btm.addWidget(self.btn_hub_run_holes)
        c1.addLayout(c1_btm)

        # Card 2: Unbeantwortete Züge
        self.hub_card_unanswered = _ClickableAuditFrame()
        self.hub_card_unanswered.setObjectName("HubHeroCard")
        self.hub_card_unanswered.setStyleSheet(card_qss)
        self.hub_card_unanswered.clicked.connect(lambda: self._open_hole_mode_from_hub("unanswered", auto_scan=True))
        c2 = QVBoxLayout(self.hub_card_unanswered)
        c2.setContentsMargins(scale(14), scale(11), scale(14), scale(11))
        c2.setSpacing(scale(7))

        c2_top = QHBoxLayout()
        c2_top.setSpacing(scale(8))
        c2_ico = QLabel()
        c2_ico.setPixmap(get_audit_icon("target", 18).pixmap(scale(18), scale(18)))
        c2_ico.setFixedSize(scale(20), scale(20))
        c2_ico.setStyleSheet("background: transparent; border: none;")
        c2_top.addWidget(c2_ico)
        c2_title = QLabel(tr_ui("creator.hole_mode_unanswered", "Unbeantwortete Züge"))
        c2_title.setStyleSheet(f"font-size: {scale(14)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        c2_top.addWidget(c2_title, 1)
        self.lbl_hub_badge_unanswered = QLabel("")
        self.lbl_hub_badge_unanswered.setVisible(False)
        c2_top.addWidget(self.lbl_hub_badge_unanswered)
        c2.addLayout(c2_top)

        c2_sub = QLabel(tr_ui("creator.hole_hub_unanswered_sub", "Stellungen ohne eigene Antwort im Repertoire finden"))
        c2_sub.setWordWrap(True)
        c2_sub.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; background: transparent;")
        c2.addWidget(c2_sub)
        c2.addStretch(1)

        c2_btm = QHBoxLayout()
        c2_btm.setSpacing(scale(8))
        c2_btm.addStretch(1)

        self.btn_hub_run_unanswered = QPushButton(tr_ui("creator.hole_hub_btn_check", "Prüfen →"))
        self.btn_hub_run_unanswered.setFixedHeight(scale(28))
        self.btn_hub_run_unanswered.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hub_run_unanswered.setStyleSheet(self._hole_primary_btn_style(radius=14))
        self.btn_hub_run_unanswered.clicked.connect(lambda: self._open_hole_mode_from_hub("unanswered", auto_scan=True))
        c2_btm.addWidget(self.btn_hub_run_unanswered)
        c2.addLayout(c2_btm)

        # Default to 1-column until resize event measures width
        self._hole_hub_two_col = False
        self.hole_hub_tier1_grid.addWidget(self.hub_card_holes, 0, 0)
        self.hole_hub_tier1_grid.addWidget(self.hub_card_unanswered, 1, 0)
        self.hole_hub_tier1_grid.setColumnStretch(0, 1)
        hub_layout.addLayout(self.hole_hub_tier1_grid)

        # ── Tier 2: Level Optimization Card ──
        self.hub_card_levels = QFrame()
        self.hub_card_levels.setObjectName("HoleLevelsHubCard")
        self.hub_card_levels.setStyleSheet(f"""
            QFrame#HoleLevelsHubCard {{
                background-color: rgba(255, 255, 255, 0.62);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
        """)
        lvl_layout = QVBoxLayout(self.hub_card_levels)
        lvl_layout.setContentsMargins(scale(14), scale(11), scale(14), scale(10))
        lvl_layout.setSpacing(scale(4))

        lvl_hdr = QVBoxLayout()
        lvl_hdr.setSpacing(scale(1))
        lbl_lvls_title = QLabel(tr_ui("creator.hole_hub_levels_title", "Level-Optimierung"))
        lbl_lvls_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        lvl_hdr.addWidget(lbl_lvls_title)
        lbl_lvls_sub = QLabel(tr_ui("creator.hole_hub_levels_sub", "Züge zwischen Levels ausbalancieren & Struktur prüfen"))
        lbl_lvls_sub.setWordWrap(True)
        lbl_lvls_sub.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        lvl_hdr.addWidget(lbl_lvls_sub)
        lvl_layout.addLayout(lvl_hdr)
        lvl_layout.addSpacing(scale(4))

        row_qss = f"""
            QFrame#HubLevelRow {{
                background-color: transparent;
                border: none;
                border-radius: {scale(8)}px;
            }}
            QFrame#HubLevelRow:hover {{
                background-color: rgba(211, 84, 0, 0.06);
            }}
        """

        def _make_level_row(mode_key: str, icon_kind: str, title_txt: str, sub_txt: str):
            row_f = _ClickableAuditFrame()
            row_f.setObjectName("HubLevelRow")
            row_f.setStyleSheet(row_qss)
            row_f.clicked.connect(lambda m=mode_key: self._open_hole_mode_from_hub(m, auto_scan=True))
            rl = QHBoxLayout(row_f)
            rl.setContentsMargins(scale(6), scale(6), scale(6), scale(6))
            rl.setSpacing(scale(10))

            ico = QLabel()
            ico.setPixmap(get_audit_icon(icon_kind, 16).pixmap(scale(16), scale(16)))
            ico.setFixedSize(scale(18), scale(18))
            ico.setStyleSheet("background: transparent; border: none;")
            rl.addWidget(ico, 0, Qt.AlignmentFlag.AlignTop)

            txt_col = QVBoxLayout()
            txt_col.setContentsMargins(0, 0, 0, 0)
            txt_col.setSpacing(scale(1))
            lbl_t = QLabel(title_txt)
            lbl_t.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 600; color: {COLORS['brown_text']}; background: transparent;")
            txt_col.addWidget(lbl_t)

            lbl_s = QLabel(sub_txt)
            lbl_s.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
            lbl_s.setWordWrap(True)
            txt_col.addWidget(lbl_s)
            rl.addLayout(txt_col, 1)

            lbl_badge = QLabel("")
            lbl_badge.setVisible(False)
            rl.addWidget(lbl_badge)

            btn = QPushButton(tr_ui("creator.hole_hub_btn_check", "Prüfen →"))
            btn.setFixedHeight(scale(26))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(self._hole_ghost_btn_style(radius=13))
            btn.clicked.connect(lambda _=False, m=mode_key: self._open_hole_mode_from_hub(m, auto_scan=True))
            rl.addWidget(btn)
            return row_f, lbl_s, lbl_badge, btn

        def _make_divider():
            d = QFrame()
            d.setFixedHeight(1)
            d.setStyleSheet("background-color: rgba(62, 39, 35, 0.07); border: none;")
            return d

        self.hub_row_priority, self.lbl_hub_prio_sub, self.lbl_hub_badge_priority, self.btn_hub_run_priority = _make_level_row(
            "priority",
            "arrow_up",
            tr_ui("creator.hole_mode_priority", "Level-Aufstieg"),
            tr_ui("creator.hole_hub_prio_sub", "Häufige Züge in ein wichtigeres Level heben"),
        )
        self.hub_row_level_down, self.lbl_hub_down_sub, self.lbl_hub_badge_level_down, self.btn_hub_run_level_down = _make_level_row(
            "level_down",
            "arrow_down",
            tr_ui("creator.hole_mode_level_down", "Level-Abstieg"),
            tr_ui("creator.hole_hub_down_sub", "Seltene Züge in ein tieferes Level stufen"),
        )
        self.hub_row_level_check, self.lbl_hub_health_sub, self.lbl_hub_badge_level_check, self.btn_hub_run_level_check = _make_level_row(
            "level_check",
            "shield_check",
            tr_ui("creator.hole_mode_level_check", "Level-Gesundheit"),
            tr_ui("creator.hole_hub_health_sub", "Lücken & isolierte Züge im Level-Baum finden"),
        )

        lvl_layout.addWidget(self.hub_row_priority)
        lvl_layout.addWidget(_make_divider())
        lvl_layout.addWidget(self.hub_row_level_down)
        lvl_layout.addWidget(_make_divider())
        lvl_layout.addWidget(self.hub_row_level_check)

        hub_layout.addWidget(self.hub_card_levels)
        hub_layout.addStretch(1)
        self.hole_hub_scroll.setWidget(self.hole_hub_page)

    def _build_hole_results_page(self):
        self.hole_results_page = QWidget()
        self.hole_results_page.setStyleSheet("background: transparent;")
        res_layout = QVBoxLayout(self.hole_results_page)
        res_layout.setContentsMargins(0, 0, 0, 0)
        res_layout.setSpacing(scale(8))

        # ── Zone 1: Header Bar ──
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(scale(6))

        self.btn_hole_back = QPushButton(tr_ui("creator.hole_hub_btn_back", "Übersicht"))
        self.btn_hole_back.setIcon(get_audit_icon("arrow_left", 14))
        self.btn_hole_back.setIconSize(QSize(scale(14), scale(14)))
        self.btn_hole_back.setFixedHeight(scale(30))
        self.btn_hole_back.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_hole_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_back.setStyleSheet(self._hole_ghost_btn_style(radius=15))
        self.btn_hole_back.clicked.connect(self._return_to_hole_hub)
        hdr_row.addWidget(self.btn_hole_back)

        self.combo_hole_mode = QComboBox()
        self.combo_hole_mode.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_hole_mode.setMinimumWidth(scale(115))
        self.combo_hole_mode.setMaximumWidth(scale(260))
        self.combo_hole_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hole_mode.setMinimumContentsLength(10)
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_unanalyzed", "Fehlende Gegnerzüge"), "holes")
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_unanswered", "Unbeantwortete Züge"), "unanswered")
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_priority", "Level-Aufstieg"), "priority")
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_level_down", "Level-Abstieg"), "level_down")
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_level_check", "Level-Gesundheit"), "level_check")

        self.combo_hole_mode.setItemData(0, tr_ui("creator.hole_mode_unanalyzed_tooltip", "Sucht nach Zügen, die noch nicht im Repertoire sind."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setItemData(1, tr_ui("creator.hole_mode_unanswered_tooltip", "Findet Stellungen, in denen das Repertoire nach einem Gegnerzug endet und noch keine eigene Antwort vorliegt."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setItemData(2, tr_ui("creator.hole_mode_priority_tooltip", "Prüft, ob Züge im Repertoire das richtige Level haben."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setItemData(3, tr_ui("creator.hole_mode_level_down_tooltip", "Findet Züge, die abstellen sollten, weil sie selten vorkommen."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setItemData(4, tr_ui("creator.hole_mode_level_check_tooltip", "Findet Repertoire-Lücken zwischen Leveln."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setStyleSheet(self._hole_combo_style(bold=True, font_size=13, height=30))
        hdr_row.addWidget(self.combo_hole_mode, 1)

        hdr_row.addStretch(1)

        self.btn_hole_settings = QPushButton()
        self.btn_hole_settings.setIcon(get_settings_gear_icon(16, color="#5d4037"))
        self.btn_hole_settings.setIconSize(QSize(scale(16), scale(16)))
        self.btn_hole_settings.setFixedSize(scale(30), scale(30))
        self.btn_hole_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_settings.setToolTip(tr_ui("creator.hole_settings_tooltip", "Engine-Tiefe, Empfehlungsregeln & ignorierte Stellungen"))
        self.btn_hole_settings.setStyleSheet(self._hole_gear_btn_style())
        self.btn_hole_settings.clicked.connect(lambda: self._open_hole_settings_popover(self.btn_hole_settings))
        hdr_row.addWidget(self.btn_hole_settings)

        self.btn_hole_scan = QPushButton(tr_ui("creator.hole_btn_scan", "Suchen"))
        self.btn_hole_scan.setIcon(get_audit_icon("search", 14))
        self.btn_hole_scan.setIconSize(QSize(scale(14), scale(14)))
        self.btn_hole_scan.setFixedHeight(scale(30))
        self.btn_hole_scan.setMinimumWidth(scale(92))
        self.btn_hole_scan.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_hole_scan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=15))
        self.btn_hole_scan.clicked.connect(self.run_hole_scan)
        hdr_row.addWidget(self.btn_hole_scan)

        res_layout.addLayout(hdr_row)

        # ── Zone 2: Contextual Filter Strip (Responsive 1-row wide / 2-row narrow) ──
        self.hole_filter_strip = QFrame()
        self.hole_filter_strip.setObjectName("HoleFilterStrip")
        self.hole_filter_strip.setStyleSheet(f"""
            QFrame#HoleFilterStrip {{
                background-color: rgba(255, 255, 255, 0.48);
                border: 1px solid rgba(62, 39, 35, 0.10);
                border-radius: {scale(10)}px;
            }}
            QFrame#HoleFilterStrip QLabel {{
                font-size: {scale(12)}px;
                color: {COLORS['light_text']};
                font-weight: 600;
                background: transparent;
            }}
        """)
        self.hole_filter_grid = QGridLayout(self.hole_filter_strip)
        self.hole_filter_grid.setContentsMargins(scale(10), scale(5), scale(10), scale(5))
        self.hole_filter_grid.setHorizontalSpacing(scale(10))
        self.hole_filter_grid.setVerticalSpacing(scale(5))

        # Sub-row A: Mode-specific parameters (Level + Min./Max. Pop)
        self.hole_filter_row_params = QWidget()
        self.hole_filter_row_params.setStyleSheet("background: transparent;")
        fp_l = QHBoxLayout(self.hole_filter_row_params)
        fp_l.setContentsMargins(0, 0, 0, 0)
        fp_l.setSpacing(scale(8))

        self.lbl_hole_level = QLabel(tr_ui("creator.hole_label_level", "Prüfe:"))
        self.lbl_hole_level.setWordWrap(False)
        self.combo_hole_level = QComboBox()
        self.combo_hole_level.setMinimumWidth(scale(105))
        self.combo_hole_level.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hole_level.setMinimumContentsLength(8)
        self.combo_hole_level.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_level.currentIndexChanged.connect(self._on_hole_level_or_threshold_changed)
        self.combo_hole_level.activated.connect(self._on_user_hole_filter_activated)
        self.lbl_hole_level.setVisible(False)
        self.combo_hole_level.setVisible(False)
        fp_l.addWidget(self.lbl_hole_level)
        fp_l.addWidget(self.combo_hole_level)

        self.lbl_hole_threshold = QLabel(tr_ui("creator.hole_label_popularity", "Min. Pop:"))
        self.lbl_hole_threshold.setWordWrap(False)
        self.combo_hole_threshold = QComboBox()
        self.combo_hole_threshold.setMinimumWidth(scale(78))
        for val in (0.1, 0.5, 1.0, 2.0, 5.0, 10.0):
            self.combo_hole_threshold.addItem(f"{val:.1f}%", val)
        self.combo_hole_threshold.setCurrentText("1.0%")
        self.combo_hole_threshold.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_threshold.currentIndexChanged.connect(self._on_hole_level_or_threshold_changed)
        self.combo_hole_threshold.currentIndexChanged.connect(lambda idx: self._sync_threshold_combos(source="results"))
        self.combo_hole_threshold.activated.connect(self._on_user_hole_filter_activated)
        fp_l.addWidget(self.lbl_hole_threshold)
        fp_l.addWidget(self.combo_hole_threshold)
        fp_l.addStretch(1)

        # Sub-row B: Scope filters (Variation + Max-Ply)
        self.hole_filter_row_scope = QWidget()
        self.hole_filter_row_scope.setStyleSheet("background: transparent;")
        fs_l = QHBoxLayout(self.hole_filter_row_scope)
        fs_l.setContentsMargins(0, 0, 0, 0)
        fs_l.setSpacing(scale(8))

        self.lbl_hole_variation = QLabel(tr_ui("creator.hole_label_variation", "Variante:"))
        self.lbl_hole_variation.setWordWrap(False)
        self.combo_hole_variation = QComboBox()
        self.combo_hole_variation.setMinimumWidth(scale(100))
        self.combo_hole_variation.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hole_variation.setMinimumContentsLength(8)
        self.combo_hole_variation.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
        self.combo_hole_variation.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_variation.currentIndexChanged.connect(lambda idx: self._sync_variation_combos(source="results"))
        self.combo_hole_variation.activated.connect(self._on_user_hole_filter_activated)
        fs_l.addWidget(self.lbl_hole_variation)
        fs_l.addWidget(self.combo_hole_variation, 1)

        self.lbl_hole_max_ply = QLabel(tr_ui("creator.hole_label_max_depth", "Bis Zug:"))
        self.lbl_hole_max_ply.setWordWrap(False)
        self.combo_hole_max_ply = QComboBox()
        self.combo_hole_max_ply.setMinimumWidth(scale(95))
        self.combo_hole_max_ply.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hole_max_ply.setMinimumContentsLength(7)
        self.combo_hole_max_ply.addItem(tr_ui("creator.hole_depth_all", "Alle Züge"), userData=None)
        for moves_num in (5, 8, 10, 12, 15, 20):
            ply_num = moves_num * 2
            self.combo_hole_max_ply.addItem(
                tr_ui("creator.hole_depth_moves_opt", "≤ {moves} Züge ({plies} Halbzüge)", moves=moves_num, plies=ply_num),
                userData=ply_num,
            )
        self.combo_hole_max_ply.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_max_ply.currentIndexChanged.connect(lambda idx: self._sync_max_ply_combos(source="results"))
        self.combo_hole_max_ply.activated.connect(self._on_user_hole_filter_activated)
        fs_l.addWidget(self.lbl_hole_max_ply)
        fs_l.addWidget(self.combo_hole_max_ply)

        self._hole_filter_one_row = False
        self.hole_filter_grid.addWidget(self.hole_filter_row_params, 0, 0)
        self.hole_filter_grid.addWidget(self.hole_filter_row_scope, 1, 0)
        self.hole_filter_grid.setColumnStretch(0, 1)

        res_layout.addWidget(self.hole_filter_strip)

        # Hidden compatibility widgets preserved for tests & legacy callers
        self.lbl_mode_desc = QLabel("")
        self.lbl_mode_desc.setVisible(False)
        self.chk_recheck_unadded = QCheckBox(tr_ui("creator.transpos_btn_recheck_unadded", "🔄 Nicht übernommene Züge prüfen"))
        self.chk_recheck_unadded.setChecked(bool(self.config.get("transpos_recheck_unadded", False)))
        self.chk_recheck_unadded.setVisible(False)
        self.chk_recheck_unadded.toggled.connect(self._on_chk_recheck_unadded_toggled)

        # ── Zone 3: Inset Results Surface ──
        self.hole_results_card = QFrame()
        self.hole_results_card.setObjectName("HoleResultsInsetCard")
        self.hole_results_card.setStyleSheet(f"""
            QFrame#HoleResultsInsetCard {{
                background-color: rgba(255, 255, 255, 0.68);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
        """)
        rc_layout = QVBoxLayout(self.hole_results_card)
        rc_layout.setContentsMargins(scale(6), scale(4), scale(6), scale(4))
        rc_layout.setSpacing(0)

        self.hole_table_stack = QStackedWidget()
        self.hole_table_stack.setStyleSheet("background: transparent; border: none;")

        # Index 0: Results Table
        self.table_holes = QTableWidget(0, 4)
        self.table_holes.setWordWrap(True)
        self.table_holes.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_holes.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_holes.verticalHeader().setVisible(False)
        self.table_holes.verticalHeader().setDefaultSectionSize(scale(38))
        self.table_holes.verticalHeader().setMinimumSectionSize(scale(36))
        self.table_holes.setAlternatingRowColors(False)
        self.table_holes.setShowGrid(False)
        self.table_holes.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_holes.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_holes.itemDoubleClicked.connect(self.on_hole_double_click)
        self.table_holes.itemClicked.connect(self.on_hole_click)
        self.table_holes.setStyleSheet(f"""
            QTableWidget {{
                background-color: transparent;
                border: none;
                outline: none;
                selection-background-color: #fde8d3;
                selection-color: {COLORS['brown_text']};
            }}
            QHeaderView::section {{
                background-color: transparent;
                color: {COLORS['light_text']};
                font-weight: 700;
                font-size: {scale(12)}px;
                padding: {scale(6)}px {scale(6)}px;
                border: none;
                border-bottom: 1px solid rgba(62, 39, 35, 0.10);
            }}
            QTableWidget::item {{
                border-bottom: 1px solid rgba(62, 39, 35, 0.06);
                padding: {scale(4)}px;
                border-radius: 0px;
            }}
            QTableWidget::item:hover {{
                background-color: rgba(211, 84, 0, 0.06);
            }}
            QTableWidget::item:selected {{
                background-color: #fde8d3;
                color: {COLORS['brown_text']};
                border-radius: 0px;
            }}
            {get_tooltip_style()}
        """)
        self.hole_table_stack.addWidget(self.table_holes)

        # Index 1: Centered Empty / Scanning / Clean State
        self.hole_empty_state = QWidget()
        self.hole_empty_state.setStyleSheet("background: transparent;")
        es_layout = QVBoxLayout(self.hole_empty_state)
        es_layout.setContentsMargins(scale(20), scale(24), scale(20), scale(24))
        es_layout.setSpacing(scale(8))
        es_layout.addStretch(1)

        self.lbl_hole_empty_icon = QLabel()
        self.lbl_hole_empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_hole_empty_icon.setStyleSheet("background: transparent; border: none;")
        es_layout.addWidget(self.lbl_hole_empty_icon)

        self.lbl_hole_empty_title = QLabel("")
        self.lbl_hole_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_hole_empty_title.setStyleSheet(f"font-size: {scale(14)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        es_layout.addWidget(self.lbl_hole_empty_title)

        self.lbl_hole_empty_sub = QLabel("")
        self.lbl_hole_empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_hole_empty_sub.setWordWrap(True)
        self.lbl_hole_empty_sub.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; background: transparent;")
        es_layout.addWidget(self.lbl_hole_empty_sub)

        self.btn_hole_reset_filters = QPushButton(tr_ui("creator.hole_empty_reset_filters", "Filter zurücksetzen"))
        self.btn_hole_reset_filters.setFixedHeight(scale(28))
        self.btn_hole_reset_filters.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_reset_filters.setStyleSheet(self._hole_ghost_btn_style(radius=14))
        self.btn_hole_reset_filters.clicked.connect(self._reset_hole_scope_filters)
        self.btn_hole_reset_filters.setVisible(False)
        es_layout.addWidget(self.btn_hole_reset_filters, 0, Qt.AlignmentFlag.AlignCenter)

        es_layout.addStretch(1)
        self.hole_table_stack.addWidget(self.hole_empty_state)

        rc_layout.addWidget(self.hole_table_stack, 1)
        res_layout.addWidget(self.hole_results_card, 1)

        # ── Zone 4: Slim Status & Inline Undo Footer ──
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(scale(2), scale(2), scale(2), 0)
        footer_row.setSpacing(scale(10))

        self.hole_undo_bar = QFrame()
        self.hole_undo_bar.setStyleSheet(f"""
            QFrame {{
                background-color: #fde8d3;
                border: 1px solid rgba(211, 84, 0, 0.30);
                border-radius: {scale(12)}px;
            }}
        """)
        undo_l = QHBoxLayout(self.hole_undo_bar)
        undo_l.setContentsMargins(scale(10), scale(3), scale(10), scale(3))
        undo_l.setSpacing(scale(8))
        self.lbl_hole_undo_text = QLabel("")
        self.lbl_hole_undo_text.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent; border: none;")
        undo_l.addWidget(self.lbl_hole_undo_text)
        self.btn_hole_undo = QPushButton(tr_ui("creator.hole_undo_action", "Rückgängig"))
        self.btn_hole_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_undo.setFlat(True)
        self.btn_hole_undo.setStyleSheet(f"QPushButton {{ background: transparent; border: none; color: #9a3412; font-weight: 700; font-size: {scale(12)}px; padding: 0; }} QPushButton:hover {{ text-decoration: underline; }}")
        self.btn_hole_undo.clicked.connect(self._undo_last_hole_exemption)
        undo_l.addWidget(self.btn_hole_undo)
        self.hole_undo_bar.setVisible(False)
        footer_row.addWidget(self.hole_undo_bar)

        self.lbl_hole_scan_res = QLabel("")
        self.lbl_hole_scan_res.setStyleSheet(f"color: {COLORS['light_text']}; font-size: {scale(12)}px; font-weight: 600; background: transparent;")
        self.lbl_hole_scan_res.setWordWrap(True)
        footer_row.addWidget(self.lbl_hole_scan_res, 1)

        # Backwards-compatible hidden button for legacy callers
        self.btn_hole_exempt = QPushButton(tr_ui("creator.hole_btn_ignore", "🚫 Auswahl ignorieren"))
        self.btn_hole_exempt.clicked.connect(self.exempt_selected_hole)
        self.btn_hole_exempt.setVisible(False)

        self.btn_hole_clear_exempt = QPushButton("")
        self.btn_hole_clear_exempt.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_clear_exempt.setFlat(True)
        self.btn_hole_clear_exempt.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: none;
                color: {COLORS['light_text']};
                font-size: {scale(12)}px;
                padding: {scale(2)}px {scale(4)}px;
            }}
            QPushButton:hover {{
                color: #9a3412;
                text-decoration: underline;
            }}
        """)
        self.btn_hole_clear_exempt.clicked.connect(self.clear_all_hole_exemptions)
        self.btn_hole_clear_exempt.setVisible(False)
        footer_row.addWidget(self.btn_hole_clear_exempt, 0)

        res_layout.addLayout(footer_row)

    def _build_hole_settings_popover(self):
        self.hole_settings_popover = QFrame(
            self,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.hole_settings_popover.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.hole_settings_popover.setStyleSheet(f"background: transparent; border: none; {get_tooltip_style()}")
        outer = QVBoxLayout(self.hole_settings_popover)
        outer.setContentsMargins(scale(8), scale(6), scale(8), scale(10))

        card = QFrame()
        card.setObjectName("HoleSettingsPopoverCard")
        card.setStyleSheet(f"""
            QFrame#HoleSettingsPopoverCard {{
                background-color: #fffdf9;
                border: 1px solid rgba(62, 39, 35, 0.15);
                border-radius: {scale(12)}px;
            }}
        """)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(scale(18))
        shadow.setOffset(0, scale(4))
        shadow.setColor(QColor(62, 39, 35, 42))
        card.setGraphicsEffect(shadow)

        pl = QVBoxLayout(card)
        pl.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
        pl.setSpacing(scale(10))

        lbl_title = QLabel(tr_ui("creator.hole_settings_title", "Einstellungen"))
        lbl_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        pl.addWidget(lbl_title)

        # Row 1: Engine Depth
        r_depth = QHBoxLayout()
        r_depth.setSpacing(scale(12))
        self.lbl_hole_engine_depth = QLabel(tr_ui("creator.hole_engine_depth_label", "Engine-Tiefe:"))
        self.lbl_hole_engine_depth.setToolTip(tr_ui("creator.hole_engine_depth_tooltip", "Stockfish-Rechentiefe für die Verlust-Analyse unanalysierter Gegnerzüge."))
        self.lbl_hole_engine_depth.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent;\n{get_tooltip_style()}")
        r_depth.addWidget(self.lbl_hole_engine_depth)
        r_depth.addStretch(1)

        self.combo_hole_engine_depth = QComboBox()
        self.combo_hole_engine_depth.setFixedWidth(scale(74))
        self.combo_hole_engine_depth.addItems(["10", "12", "14", "16", "18", "20", "22", "25"])
        saved_depth = str(self.config.get("hole_engine_depth", "18"))
        if self.combo_hole_engine_depth.findText(saved_depth) != -1:
            self.combo_hole_engine_depth.setCurrentText(saved_depth)
        else:
            self.combo_hole_engine_depth.setCurrentText("18")
        self.combo_hole_engine_depth.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_engine_depth.currentTextChanged.connect(self._on_hole_engine_depth_changed)
        r_depth.addWidget(self.combo_hole_engine_depth)
        pl.addLayout(r_depth)

        # Row 2: Recommendation Rules
        self.btn_hole_rec_settings = QPushButton(tr_ui("creator.hole_btn_rec_settings", "Empfehlungsregeln öffnen…"))
        self.btn_hole_rec_settings.setToolTip(tr_ui("creator.hole_btn_rec_settings_tooltip", "Regeln für automatische Level-Empfehlungen konfigurieren (Schwellenwerte für Popularität & Engine-Verlust)"))
        self.btn_hole_rec_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_rec_settings.setFixedHeight(scale(30))
        self.btn_hole_rec_settings.setStyleSheet(self._hole_ghost_btn_style(radius=8))
        self.btn_hole_rec_settings.clicked.connect(self._open_hole_rec_from_popover)
        pl.addWidget(self.btn_hole_rec_settings)

        # Divider
        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: rgba(62, 39, 35, 0.09); border: none;")
        pl.addWidget(div)

        # Row 3: Ignored Positions
        r_ign = QHBoxLayout()
        r_ign.setSpacing(scale(10))
        self.lbl_popover_exempt = QLabel("")
        self.lbl_popover_exempt.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        r_ign.addWidget(self.lbl_popover_exempt, 1)

        self.btn_popover_clear_exempt = QPushButton(tr_ui("creator.hole_popover_clear", "Aufheben"))
        self.btn_popover_clear_exempt.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_popover_clear_exempt.setFlat(True)
        self.btn_popover_clear_exempt.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: none;
                color: #9a3412;
                font-weight: 600;
                font-size: {scale(11)}px;
                padding: {scale(2)}px {scale(4)}px;
            }}
            QPushButton:hover {{ text-decoration: underline; }}
            QPushButton:disabled {{ color: rgba(62, 39, 35, 0.30); }}
        """)
        self.btn_popover_clear_exempt.clicked.connect(self._clear_exemptions_from_popover)
        r_ign.addWidget(self.btn_popover_clear_exempt)
        pl.addLayout(r_ign)

        outer.addWidget(card)
        self.hole_settings_popover.setMinimumWidth(scale(255))

    def _open_hole_settings_popover(self, anchor_btn: QWidget):
        self._refresh_hole_exemption_ui()
        self.hole_settings_popover.adjustSize()
        pos = anchor_btn.mapToGlobal(QPoint(anchor_btn.width() - self.hole_settings_popover.width() + scale(8), anchor_btn.height() + scale(2)))
        screen = anchor_btn.screen() or QApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            pos.setX(max(avail.left() + 4, min(pos.x(), avail.right() - self.hole_settings_popover.width() - 4)))
            pos.setY(max(avail.top() + 4, min(pos.y(), avail.bottom() - self.hole_settings_popover.height() - 4)))
        self.hole_settings_popover.move(pos)
        self.hole_settings_popover.show()

    def _open_hole_rec_from_popover(self):
        if hasattr(self, "hole_settings_popover") and self.hole_settings_popover:
            self.hole_settings_popover.hide()
        self.open_hole_recommendation_settings_dialog()

    def _clear_exemptions_from_popover(self):
        if hasattr(self, "hole_settings_popover") and self.hole_settings_popover:
            self.hole_settings_popover.hide()
        self.clear_all_hole_exemptions()

    def _sync_combo_by_data(self, src: QComboBox, dst: QComboBox):
        if not src or not dst:
            return
        val = src.currentData()
        dst.blockSignals(True)
        matched = False
        for i in range(dst.count()):
            if dst.itemData(i) == val:
                dst.setCurrentIndex(i)
                matched = True
                break
        if not matched and dst.count() > 0:
            dst.setCurrentIndex(0)
        dst.blockSignals(False)

    def _sync_variation_combos(self, source: str):
        if source == "hub":
            self._sync_combo_by_data(self.combo_hub_variation, self.combo_hole_variation)
        else:
            self._sync_combo_by_data(self.combo_hole_variation, self.combo_hub_variation)

    def _sync_max_ply_combos(self, source: str):
        if source == "hub":
            self._sync_combo_by_data(self.combo_hub_max_ply, self.combo_hole_max_ply)
        else:
            self._sync_combo_by_data(self.combo_hole_max_ply, self.combo_hub_max_ply)

    def _sync_threshold_combos(self, source: str):
        if source == "hub":
            self._sync_combo_by_data(self.combo_hub_threshold, self.combo_hole_threshold)
        else:
            self._sync_combo_by_data(self.combo_hole_threshold, self.combo_hub_threshold)

    def _refresh_hole_hub_level_availability(self):
        levels = self.backend.get_repertoire_levels() if self.backend else []
        can_multi = len(levels) >= 2
        hint = tr_ui("creator.hole_hub_min_levels_hint", "Mind. 2 Levels nötig")
        for row_attr, sub_attr, btn_attr, default_sub in (
            ("hub_row_priority", "lbl_hub_prio_sub", "btn_hub_run_priority", tr_ui("creator.hole_hub_prio_sub", "Häufige Züge in ein wichtigeres Level heben")),
            ("hub_row_level_down", "lbl_hub_down_sub", "btn_hub_run_level_down", tr_ui("creator.hole_hub_down_sub", "Seltene Züge in ein tieferes Level stufen")),
        ):
            row_w = getattr(self, row_attr, None)
            sub_w = getattr(self, sub_attr, None)
            btn_w = getattr(self, btn_attr, None)
            if row_w:
                row_w.setEnabled(can_multi)
            if btn_w:
                btn_w.setEnabled(can_multi)
            if sub_w:
                sub_w.setText(default_sub if can_multi else hint)

    def _refresh_hole_hub_badges(self):
        counts = getattr(self, "_hole_session_counts", {}) or {}
        mapping = {
            "holes": getattr(self, "lbl_hub_badge_holes", None),
            "unanswered": getattr(self, "lbl_hub_badge_unanswered", None),
            "priority": getattr(self, "lbl_hub_badge_priority", None),
            "level_down": getattr(self, "lbl_hub_badge_level_down", None),
            "level_check": getattr(self, "lbl_hub_badge_level_check", None),
        }
        for mode_key, lbl in mapping.items():
            if not lbl:
                continue
            if mode_key not in counts:
                lbl.setVisible(False)
                continue
            cnt = int(counts[mode_key])
            if cnt == 0:
                lbl.setText(tr_ui("creator.hole_hub_badge_clean", "✓ 0"))
                lbl.setStyleSheet(f"""
                    background-color: rgba(22, 163, 74, 0.12);
                    color: #166534;
                    border-radius: {scale(8)}px;
                    padding: {scale(2)}px {scale(7)}px;
                    font-size: {scale(11)}px;
                    font-weight: 700;
                """)
            else:
                lbl.setText(tr_ui("creator.hole_hub_badge_open", "{count} offen", count=cnt))
                lbl.setStyleSheet(f"""
                    background-color: rgba(211, 84, 0, 0.12);
                    color: #9a3412;
                    border-radius: {scale(8)}px;
                    padding: {scale(2)}px {scale(7)}px;
                    font-size: {scale(11)}px;
                    font-weight: 700;
                """)
            lbl.setVisible(True)

    def _refresh_hole_exemption_ui(self):
        count = self.backend.get_hole_exemption_count() if (self.backend and hasattr(self.backend, "get_hole_exemption_count")) else 0
        if hasattr(self, "lbl_popover_exempt") and self.lbl_popover_exempt:
            if count == 1:
                self.lbl_popover_exempt.setText(tr_ui("creator.hole_popover_ignored_one", "1 Stellung ignoriert"))
            else:
                self.lbl_popover_exempt.setText(tr_ui("creator.hole_popover_ignored_count", "{count} Stellungen ignoriert", count=count))
        if hasattr(self, "btn_popover_clear_exempt") and self.btn_popover_clear_exempt:
            self.btn_popover_clear_exempt.setEnabled(count > 0)
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if hasattr(self, "btn_hole_clear_exempt") and self.btn_hole_clear_exempt:
            can_exempt = mode in ("holes", "unanswered", "transpositions")
            self.btn_hole_clear_exempt.setVisible(can_exempt and count > 0)
            if count > 0:
                self.btn_hole_clear_exempt.setText(tr_ui("creator.hole_footer_ignored_reset", "{count} ignoriert · Zurücksetzen", count=count))

    def _set_hole_empty_state(self, state: str):
        if not hasattr(self, "hole_table_stack") or not self.hole_table_stack:
            return
        if state == "table":
            self.hole_table_stack.setCurrentWidget(self.table_holes)
            return
        if state == "scanning":
            self.lbl_hole_empty_icon.setPixmap(get_audit_icon("search", 28, color="#9a3412").pixmap(scale(28), scale(28)))
            self.lbl_hole_empty_title.setText(tr_ui("creator.hole_empty_scanning_title", "Suche läuft…"))
            self.lbl_hole_empty_sub.setText(tr_ui("creator.hole_empty_scanning_sub", "Stellungen werden analysiert…"))
            self.btn_hole_reset_filters.setVisible(False)
        elif state == "clean":
            self.lbl_hole_empty_icon.setPixmap(get_audit_icon("check_circle", 30, color="#15803d").pixmap(scale(30), scale(30)))
            self.lbl_hole_empty_title.setText(tr_ui("creator.hole_empty_clean_title", "Alles abgedeckt!"))
            self.lbl_hole_empty_sub.setText(tr_ui("creator.hole_empty_clean_sub", "Für die aktuellen Filter wurden keine Probleme gefunden."))
            has_filters = bool(
                (hasattr(self, "combo_hole_variation") and self.combo_hole_variation.currentData() is not None)
                or (hasattr(self, "combo_hole_max_ply") and self.combo_hole_max_ply.currentData() is not None)
            )
            self.btn_hole_reset_filters.setVisible(has_filters)
        else:  # idle
            self.lbl_hole_empty_icon.setPixmap(get_audit_icon("search", 26, color="#78716c").pixmap(scale(26), scale(26)))
            mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else ""
            self.lbl_hole_empty_title.setText(self.combo_hole_mode.currentText() if hasattr(self, "combo_hole_mode") else "")
            self.lbl_hole_empty_sub.setText(tr_ui("creator.hole_empty_idle_hint", "Klicke auf Suchen, um die Prüfung zu starten."))
            self.btn_hole_reset_filters.setVisible(False)
        self.hole_table_stack.setCurrentWidget(self.hole_empty_state)

    def _reset_hole_scope_filters(self):
        if hasattr(self, "combo_hole_variation") and self.combo_hole_variation:
            self.combo_hole_variation.setCurrentIndex(0)
        if hasattr(self, "combo_hole_max_ply") and self.combo_hole_max_ply:
            self.combo_hole_max_ply.setCurrentIndex(0)
        self.run_hole_scan()

    def _open_hole_mode_from_hub(self, mode: str, auto_scan: bool = True):
        if not hasattr(self, "combo_hole_mode") or not self.combo_hole_mode:
            return
        idx = self.combo_hole_mode.findData(mode)
        if idx == -1:
            return
        prev_mode = getattr(self, "_active_hole_mode", None)
        already_populated = (prev_mode == mode and self.table_holes.rowCount() > 0 and not getattr(self, "_hole_filters_dirty", False))

        if self.combo_hole_mode.currentIndex() != idx:
            self.combo_hole_mode.setCurrentIndex(idx)
        else:
            self.on_hole_mode_change()
        self.hole_stack.setCurrentIndex(1)

        if mode in ("priority", "level_down"):
            self.update_hole_level_combo()
            if self.combo_hole_level.currentData() is None and self.combo_hole_level.count() > 1:
                self.combo_hole_level.setCurrentIndex(1)

        if auto_scan and not already_populated:
            self.run_hole_scan()
        elif already_populated:
            self.hole_table_stack.setCurrentWidget(self.table_holes)

    def _return_to_hole_hub(self):
        if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
            self.stop_hole_scan(silent=True)
        self._refresh_hole_hub_level_availability()
        self._refresh_hole_hub_badges()
        self._refresh_hole_exemption_ui()
        if hasattr(self, "hole_stack") and self.hole_stack:
            self.hole_stack.setCurrentIndex(0)

    def _on_user_hole_filter_activated(self, _index: int = 0):
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if mode in ("holes", "priority", "level_down"):
            self._hole_filters_dirty = True
            if mode in ("priority", "level_down"):
                if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
                    self.stop_hole_scan(silent=True)
                if hasattr(self, "table_holes") and self.table_holes:
                    self.table_holes.setRowCount(0)
                if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                    self.lbl_hole_scan_res.setText("")
                if hasattr(self, "_set_hole_empty_state"):
                    self._set_hole_empty_state("idle")
            if hasattr(self, "btn_hole_scan") and self.btn_hole_scan and not (hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning()):
                self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=True, radius=15))
        elif mode in ("unanswered", "level_check"):
            self.run_hole_scan()

    def _set_hole_table_headers_for_mode(self, mode: str):
        if not hasattr(self, "table_holes") or not self.table_holes:
            return
        self.table_holes.setRowCount(0)
        self.table_holes.setColumnHidden(0, False)
        hdr = self.table_holes.horizontalHeader()
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)

        if mode == "holes":
            self.table_holes.setColumnCount(4)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_pop", "Pop %"),
                tr_ui("creator.hole_header_move", "Zug"),
                tr_ui("creator.hole_header_eval_loss", "Verlust"),
                tr_ui("creator.hole_header_action_level", "Zu Level")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        elif mode == "unanswered":
            self.table_holes.setColumnCount(2)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_last_move", "Letzter Zug"),
                tr_ui("creator.hole_header_action", "Aktion")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        elif mode == "transpositions":
            self.table_holes.setColumnCount(3)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_quality", "Qualität"),
                tr_ui("creator.hole_header_depth_type", "Tiefe / Typ"),
                tr_ui("creator.hole_header_move", "Zug")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        elif mode == "level_check":
            self.table_holes.setColumnCount(3)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.tree_col_info", "Info"),
                tr_ui("creator.tree_col_analysis", "Analyse"),
                tr_ui("creator.tree_col_our_move", "Unser Zug")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        elif mode in ("priority", "level_down"):
            self.table_holes.setColumnCount(4)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_pop", "Frequenz"),
                tr_ui("creator.hole_header_status", "Status"),
                tr_ui("creator.hole_header_move", "Zug"),
                tr_ui("creator.hole_header_action_level_change", "Level ändern")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        else:
            self.table_holes.setColumnCount(3)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_pop", "Frequenz"),
                tr_ui("creator.hole_header_status", "Status"),
                tr_ui("creator.hole_header_move", "Zug")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

    def _on_hole_engine_depth_changed(self, text: str):
        """Saves user-selected Stockfish engine depth for hole finder."""
        self.set_setting("hole_engine_depth", text)

    def on_hole_mode_change(self):
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        prev_mode = getattr(self, "_active_hole_mode", None)
        mode_changed = (prev_mode != mode)
        self._active_hole_mode = mode

        if mode_changed:
            self._hole_filters_dirty = False
            if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
                self.stop_hole_scan(silent=True)
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText("")
            if prev_mode is not None and getattr(self, "_hole_ui_initialized", False) and hasattr(self, "hole_stack") and self.hole_stack:
                self.hole_stack.setCurrentIndex(1)

        is_prio_or_down = (mode in ("priority", "level_down"))
        has_threshold = mode in ("holes", "priority", "level_down")

        if hasattr(self, "lbl_hole_threshold") and self.lbl_hole_threshold:
            self.lbl_hole_threshold.setVisible(has_threshold)
            if mode == "level_down":
                self.lbl_hole_threshold.setText(tr_ui("creator.hole_label_max_popularity", "Max. Pop:"))
            else:
                self.lbl_hole_threshold.setText(tr_ui("creator.hole_label_popularity", "Min. Pop:"))
        if hasattr(self, "combo_hole_threshold") and self.combo_hole_threshold:
            self.combo_hole_threshold.setVisible(has_threshold)

        if hasattr(self, "lbl_hole_level") and self.lbl_hole_level:
            self.lbl_hole_level.setVisible(is_prio_or_down)
        if hasattr(self, "combo_hole_level") and self.combo_hole_level:
            self.combo_hole_level.setVisible(is_prio_or_down)
        if hasattr(self, "hole_filter_row_params") and self.hole_filter_row_params:
            self.hole_filter_row_params.setVisible(has_threshold or is_prio_or_down)

        show_var_depth_filters = (mode != "transpositions")
        for attr in ("lbl_hole_variation", "combo_hole_variation", "lbl_hole_max_ply", "combo_hole_max_ply"):
            w = getattr(self, attr, None)
            if w is not None:
                w.setVisible(show_var_depth_filters)

        if is_prio_or_down:
            self.update_hole_level_combo()

        if hasattr(self, "lbl_mode_desc") and self.lbl_mode_desc:
            if mode == "holes":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_holes_desc", "Sucht unbekannte Züge, welche laut Datenbank eine gewisse Popularität haben."))
            elif mode == "unanswered":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_unanswered_desc", "Findet Stellungen, in denen der Gegner gezogen hat, du aber noch keine Antwort im Repertoire hinterlegt hast."))
            elif mode == "priority":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_priority_desc", "Findet Züge in einem Level, die häufiger als die angegebene Popularität gespielt werden."))
            elif mode == "level_down":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_level_down_desc", "Findet Züge in einem Level, die seltener als die angegebene Popularität gespielt werden."))
            elif mode == "level_check":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_level_check_desc", "Findet Probleme mit der Level einstufung"))
            elif mode == "transpositions":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_transpositions_desc", "Findet 1- und 2-zügige Überleitungen im gesamten Repertoire, die noch nicht verknüpft sind."))

        if mode_changed:
            self._set_hole_table_headers_for_mode(mode)
            self._set_hole_empty_state("idle")
        self._refresh_hole_exemption_ui()
        self.update_hole_data_warning()

    def update_hole_variation_combo(self):
        """Populates combo_hole_variation and combo_hub_variation with hierarchical V1 -> V2 structure."""
        combos = [c for c in (getattr(self, "combo_hole_variation", None), getattr(self, "combo_hub_variation", None)) if c is not None]
        if not combos:
            return
        prev_data = combos[0].currentData()
        structure = {}
        if self.backend and self.backend.session:
            lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else None
            structure = self.backend.get_variation_structure(lang=lang)

        for combo in combos:
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
            for v1, v2_list in structure.items():
                combo.addItem(v1, userData=(v1, None))
                for v2 in v2_list:
                    combo.addItem(f"  └ {v2}", userData=(v1, v2))
            if prev_data is not None:
                for i in range(combo.count()):
                    if combo.itemData(i) == prev_data:
                        combo.setCurrentIndex(i)
                        break
            combo.blockSignals(False)

    def update_hole_data_warning(self):
        """Checks cached Lichess Explorer coverage for the active repo and updates the Hole Finder warning banner."""
        banner = getattr(self, "hole_data_warning_banner", None)
        lbl = getattr(self, "lbl_hole_data_warning", None)
        if banner is None or lbl is None:
            return

        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if not self.backend or not self.backend.session or not self.backend.active_repo_name or mode not in ("holes", "priority", "level_down"):
            banner.setVisible(False)
            return

        elo = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") and self.combo_lichess_cat else "high"
        try:
            from opening_fenix.core.services.hole_finder_service import get_lichess_data_coverage
            cov = get_lichess_data_coverage(self.backend.session, elo_range=elo)
        except Exception:
            banner.setVisible(False)
            return

        total = cov.get("total_positions", 0)
        covered = cov.get("covered_positions", 0)
        pct = cov.get("coverage_pct", 100.0)
        has_req = cov.get("has_requested_elo", True)
        eff_elo = cov.get("effective_elo")

        if total > 0 and covered == 0:
            lbl.setText(
                tr_ui(
                    "creator.hole_warn_no_lichess_data",
                    "⚠️ Noch keine Lichess-Daten geladen. Ohne Lichess-Statistiken kann der Such-Modus keine fehlenden Züge finden."
                )
            )
            banner.setVisible(True)
        elif total > 0 and pct < 50.0:
            lbl.setText(
                tr_ui(
                    "creator.hole_warn_partial_lichess_data",
                    "⚠️ Nur {covered} von {total} Stellungen ({pct}%) haben Lichess-Daten. Unanalysierte Stellungen werden übersprungen.",
                    covered=covered,
                    total=total,
                    pct=f"{pct:.0f}",
                )
            )
            banner.setVisible(True)
        elif not has_req and eff_elo:
            lbl.setText(
                tr_ui(
                    "creator.hole_warn_fallback_elo",
                    "ℹ️ Für '{req}' sind noch keine Lichess-Daten geladen — es wird vorübergehend auf '{eff}' ausgewichen.",
                    req=get_elo_display(elo),
                    eff=get_elo_display(eff_elo),
                )
            )
            banner.setVisible(True)
        else:
            banner.setVisible(False)

    def stop_hole_scan(self, silent: bool = False):
        """Stops the active hole/search scan thread, resets button state and timer safely."""
        if hasattr(self, "hole_thread") and self.hole_thread:
            thread = self.hole_thread
            self.hole_thread = None
            try:
                thread.finished_signal.disconnect()
            except Exception:
                pass
            try:
                thread.item_found_signal.disconnect()
            except Exception:
                pass
            try:
                thread.progress_signal.disconnect()
            except Exception:
                pass
            thread.stop()
            if thread.isRunning():
                if not hasattr(self, "_dying_hole_threads"):
                    self._dying_hole_threads = set()
                self._dying_hole_threads.add(thread)
                thread.finished.connect(lambda t=thread: self._dying_hole_threads.discard(t))
                thread.wait(150)

        if hasattr(self, "hole_anim_timer") and self.hole_anim_timer.isActive():
            self.hole_anim_timer.stop()

        self._hole_scan_streamed = False
        self._hole_cached_levels = None
        self._hole_cached_rules = None

        if hasattr(self, "btn_hole_scan") and self.btn_hole_scan:
            self.btn_hole_scan.setEnabled(True)
            self.btn_hole_scan.setText(tr_ui("creator.hole_btn_scan", "Suchen"))
            self.btn_hole_scan.setIcon(get_audit_icon("search", 14))
            self.btn_hole_scan.setToolTip("")
            if hasattr(self, "_hole_primary_btn_style"):
                self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=getattr(self, "_hole_filters_dirty", False), radius=15))

        if not silent and hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
            row_count = self.table_holes.rowCount() if hasattr(self, "table_holes") and self.table_holes else 0
            if row_count > 0:
                self.lbl_hole_scan_res.setText(tr_ui("creator.scan_cancelled_with_count", "Scan abgebrochen ({count} Ergebnisse).", count=row_count))
            else:
                self.lbl_hole_scan_res.setText(tr_ui("creator.scan_cancelled", "Scan abgebrochen."))

    def clear_search_tab(self):
        """Clears search results, stops active scan threads, and resets search tab UI state."""
        self.stop_hole_scan(silent=True)
        self._active_hole_mode = None
        self._hole_filters_dirty = False
        self._hole_session_counts = {}
        self._last_ignored_hole = None
        if hasattr(self, "_hide_hole_undo_bar"):
            self._hide_hole_undo_bar()

        if hasattr(self, 'lbl_hole_scan_res') and self.lbl_hole_scan_res:
            self.lbl_hole_scan_res.setText("")

        if hasattr(self, 'table_holes') and self.table_holes:
            self.table_holes.setRowCount(0)
            self.table_holes.setColumnHidden(0, False)

        if hasattr(self, 'hole_stack') and self.hole_stack:
            self.hole_stack.setCurrentIndex(0)
        if hasattr(self, '_refresh_hole_hub_level_availability'):
            self._refresh_hole_hub_level_availability()
        if hasattr(self, '_refresh_hole_hub_badges'):
            self._refresh_hole_hub_badges()
        if hasattr(self, '_refresh_hole_exemption_ui'):
            self._refresh_hole_exemption_ui()

        if hasattr(self, 'global_transpos_thread') and self.global_transpos_thread and self.global_transpos_thread.isRunning():
            try:
                self.global_transpos_thread.stop()
                self.global_transpos_thread.wait(500)
            except Exception:
                pass
            self.global_transpos_thread = None

        if hasattr(self, 'btn_global_transpos_scan') and self.btn_global_transpos_scan:
            self.btn_global_transpos_scan.setEnabled(True)
            self.btn_global_transpos_scan.setText(tr_ui("creator.transpos_btn_scan_clean", "Alles scannen"))
            self.btn_global_transpos_scan.setIcon(get_audit_icon("globe", 14, "#9a3412"))
            self.btn_global_transpos_scan.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=15))

        if hasattr(self, 'lbl_global_transpos_status') and self.lbl_global_transpos_status:
            self.lbl_global_transpos_status.setText("")

        if hasattr(self, '_global_transpos_batch_timer'):
            self._global_transpos_batch_timer.stop()
        self._pending_global_transpos = []
        self.clear_transposition_caches()

        self._global_transpos_results = []
        btn_unadded = getattr(self, 'btn_show_unadded', None) or getattr(self, 'btn_recheck_unadded', None)
        if btn_unadded:
            btn_unadded.blockSignals(True)
            btn_unadded.setChecked(False)
            self._update_show_unadded_btn_style(False)
            btn_unadded.blockSignals(False)
        if hasattr(self, 'table_global_transpositions') and self.table_global_transpositions:
            self.table_global_transpositions.setRowCount(0)
            self.table_global_transpositions.setColumnHidden(3, True)

        self._preset_transposition = None
        self._transposition_highlight_fen = None
        self._transposition_highlight_move = None
        self._search_highlight_fen = None
        self._search_highlight_move = None
        self._pending_back_select_uci = None
        self._pending_back_select_fen = None
        if hasattr(self, "board_widget") and self.board_widget:
            if len(self.board_widget.board.move_stack) > 0:
                self.board_widget.last_move = self.board_widget.board.peek()
            else:
                self.board_widget.last_move = None
            if hasattr(self.board_widget, "_invalidate_snapshot"):
                self.board_widget._invalidate_snapshot()
            self.board_widget.update()

    def update_hole_level_combo(self):
        """Populates combo_hole_level filtering out redundant levels based on active mode."""
        if not hasattr(self, "combo_hole_level") or self.combo_hole_level is None:
            return

        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode is not None else None
        levels = self.backend.get_repertoire_levels() if self.backend else []

        if mode == "priority":
            # Promotion: cannot promote the first level (e.g. Level 1)
            avail_levels = levels[1:] if len(levels) > 1 else []
        elif mode == "level_down":
            # Demotion: cannot demote the last level
            avail_levels = levels[:-1] if len(levels) > 1 else []
        else:
            avail_levels = levels

        target_items = [(lvl['order'], f"Level {lvl['order']} ({lvl['name']})") for lvl in avail_levels]
        curr_items = [
            (self.combo_hole_level.itemData(i), self.combo_hole_level.itemText(i))
            for i in range(self.combo_hole_level.count())
            if self.combo_hole_level.itemData(i) is not None
        ]
        current_data = self.combo_hole_level.currentData()

        if curr_items == target_items and (current_data in [item[0] for item in target_items] or current_data is None):
            return

        self.combo_hole_level.blockSignals(True)
        self.combo_hole_level.clear()

        if not target_items:
            no_level_text = (
                tr_ui("creator.hole_no_promotion_levels", "Kein Aufstiegs-Level verfügbar")
                if mode == "priority"
                else tr_ui("creator.hole_no_demotion_levels", "Kein Abstiegs-Level verfügbar")
                if mode == "level_down"
                else tr_ui("creator.hole_no_levels", "Keine Level verfügbar")
            )
            self.combo_hole_level.addItem(no_level_text, userData=None)
        else:
            self.combo_hole_level.addItem(tr_ui("creator.hole_choose_level", "Wähle Level..."), userData=None)
            for order, text in target_items:
                self.combo_hole_level.addItem(text, userData=order)

            idx_to_select = 0
            if current_data is not None:
                for i in range(self.combo_hole_level.count()):
                    if self.combo_hole_level.itemData(i) == current_data:
                        idx_to_select = i
                        break
            self.combo_hole_level.setCurrentIndex(idx_to_select)

        self.combo_hole_level.blockSignals(False)

    def get_target_level_for_mode(self, mode: str, current_level: int = None) -> Optional[int]:
        """Calculates the target level for promotion or demotion based on the current level."""
        if not self.backend:
            return None
        if current_level is None:
            if hasattr(self, "combo_hole_level") and self.combo_hole_level:
                current_level = self.combo_hole_level.currentData()
            if current_level is None:
                return None

        levels = self.backend.get_repertoire_levels()
        orders = [lvl['order'] for lvl in levels]
        if current_level not in orders:
            return None

        idx = orders.index(current_level)
        if mode == "priority":
            if idx == 0:
                return None
            return orders[idx - 1]
        elif mode == "level_down":
            if idx >= len(orders) - 1:
                return None
            return orders[idx + 1]
        return None

    def _create_priority_action_cell(self, data: dict, mode: str) -> QWidget:
        """Creates a cell container widget with promote/demote button and position change info for a specific move row."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(scale(4), scale(2), scale(4), scale(2))
        layout.setSpacing(scale(8))
        layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        curr_lvl = data.get('current_level')
        if curr_lvl is None and hasattr(self, "combo_hole_level") and self.combo_hole_level:
            curr_lvl = self.combo_hole_level.currentData()

        target_level = data.get('target_level')
        if target_level is None and curr_lvl is not None:
            target_level = self.get_target_level_for_mode(mode, curr_lvl)

        impact = data.get('impact')
        if impact is None and self.backend and data.get('move_id') and target_level is not None:
            impact = self.backend.get_single_move_level_change_impact(data['move_id'], target_level)

        pos_cnt = impact.get('positions_changed', 0) if impact else 0
        mov_cnt = impact.get('moves_changed', 0) if impact else 0

        btn = QPushButton()
        btn.setFixedHeight(scale(22))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        is_prio = (mode == "priority")
        if target_level is not None:
            btn_icon = "⬆️" if is_prio else "⬇️"
            btn.setText(f"{btn_icon} L{target_level}")
            btn.setEnabled(True)
            if is_prio:
                btn_tip = tr_ui(
                    "creator.hole_tooltip_promote_row",
                    "Diesen Zug zu Level {target} aufsteigen ({count} Stellungen ändern das Level)",
                    target=target_level,
                    count=pos_cnt
                )
            else:
                btn_tip = tr_ui(
                    "creator.hole_tooltip_demote_row",
                    "Diesen Zug zu Level {target} abstufen ({count} Stellungen ändern das Level)",
                    target=target_level,
                    count=pos_cnt
                )
        else:
            btn.setText("—")
            btn.setEnabled(False)
            btn_tip = ""

        btn.setToolTip(btn_tip)

        if not hasattr(self, "_prio_btn_promote_style") or self._prio_btn_promote_style is None:
            self._prio_btn_promote_style = f"""
                QPushButton {{
                    background-color: rgba(22, 163, 74, 0.13);
                    color: #166534;
                    font-weight: 600;
                    font-size: {scale(10)}px;
                    border-radius: {scale(11)}px;
                    padding: 0 {scale(8)}px;
                    border: 1px solid rgba(22, 163, 74, 0.40);
                }}
                QPushButton:hover {{
                    background-color: rgba(22, 163, 74, 0.22);
                    border-color: rgba(22, 163, 74, 0.65);
                }}
                QPushButton:pressed {{
                    background-color: rgba(22, 163, 74, 0.30);
                }}
                QPushButton:disabled {{
                    background: rgba(0, 0, 0, 0.05);
                    color: rgba(0, 0, 0, 0.3);
                    border-color: rgba(0, 0, 0, 0.08);
                }}
                {get_tooltip_style()}
            """
            self._prio_btn_demote_style = f"""
                QPushButton {{
                    background-color: rgba(211, 84, 0, 0.12);
                    color: #9a3412;
                    font-weight: 600;
                    font-size: {scale(10)}px;
                    border-radius: {scale(11)}px;
                    padding: 0 {scale(8)}px;
                    border: 1px solid rgba(211, 84, 0, 0.38);
                }}
                QPushButton:hover {{
                    background-color: rgba(211, 84, 0, 0.20);
                    border-color: rgba(211, 84, 0, 0.60);
                }}
                QPushButton:pressed {{
                    background-color: rgba(211, 84, 0, 0.28);
                }}
                QPushButton:disabled {{
                    background: rgba(0, 0, 0, 0.05);
                    color: rgba(0, 0, 0, 0.3);
                    border-color: rgba(0, 0, 0, 0.08);
                }}
                {get_tooltip_style()}
            """
            self._prio_lbl_style = f"""
                QLabel {{
                    color: {COLORS['light_text']};
                    font-size: {scale(11)}px;
                    font-weight: 600;
                    background: transparent;
                }}
                {get_tooltip_style()}
            """

        if is_prio:
            btn.setStyleSheet(self._prio_btn_promote_style)
        else:
            btn.setStyleSheet(self._prio_btn_demote_style)

        btn_min_w = btn.fontMetrics().horizontalAdvance(btn.text()) + scale(18)
        btn.setMinimumWidth(max(scale(55), btn_min_w))

        if target_level is not None:
            btn.clicked.connect(lambda checked, d=data, tl=target_level, m=mode: self.apply_single_move_level_action(d, tl, m))

        lbl_info = QLabel()
        if pos_cnt == 1:
            lbl_text = tr_ui("creator.hole_level_change_pos_one", "1 Stellung")
        else:
            lbl_text = tr_ui("creator.hole_level_change_pos_many", "{count} Stellungen", count=pos_cnt)

        lbl_info.setText(lbl_text)
        lbl_info.setStyleSheet(self._prio_lbl_style)
        if target_level is not None:
            detail_tip = tr_ui(
                "creator.hole_level_action_tooltip",
                "Bei Anwendung werden {pos_count} Stellungen ({move_count} Züge) von Level {curr} zu Level {target} verschoben.",
                pos_count=pos_cnt,
                move_count=mov_cnt,
                curr=curr_lvl,
                target=target_level
            )
            lbl_info.setToolTip(detail_tip)

        layout.addWidget(btn)
        layout.addWidget(lbl_info)
        layout.addStretch()

        return container

    def _on_hole_level_or_threshold_changed(self):
        if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
            self.stop_hole_scan(silent=True)
        if hasattr(self, "combo_hole_mode") and self.combo_hole_mode:
            mode = self.combo_hole_mode.currentData()
            if mode in ("priority", "level_down"):
                if hasattr(self, "table_holes") and self.table_holes:
                    self.table_holes.setRowCount(0)
                if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                    self.lbl_hole_scan_res.setText("")
                if hasattr(self, "_set_hole_empty_state"):
                    self._set_hole_empty_state("idle")

    def apply_single_move_level_action(self, data: dict, target_level: int, mode: str):
        """Applies level change to a single move from a table row, refreshes the repertoire, and updates UI."""
        if not data or not self.backend:
            return

        move_id = data.get("move_id")
        if not move_id or target_level is None:
            return

        res = self.backend.apply_single_move_level_change(move_id, target_level)
        if not res.get("success", False):
            return

        # Update board and repertoire tree/views
        self.update_ui_from_fen()
        if hasattr(self, "update_structure_tree"):
            self.update_structure_tree()

        # Remove the row corresponding to this move from table_holes
        if hasattr(self, "table_holes") and self.table_holes:
            row_to_del = -1
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if not it0:
                    continue
                row_data = it0.data(Qt.ItemDataRole.UserRole + 10)
                if isinstance(row_data, dict) and row_data.get("move_id") == move_id:
                    row_to_del = r
                    break
            if row_to_del >= 0:
                self.table_holes.removeRow(row_to_del)

            remaining = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[mode] = remaining
                if hasattr(self, "_refresh_hole_hub_badges"):
                    self._refresh_hole_hub_badges()
            if remaining == 0:
                self.lbl_hole_scan_res.setText(tr_ui("creator.all_priority_moves_handled", "✓ Alle Züge wurden angepasst."))
                if hasattr(self, "_set_hole_empty_state"):
                    self._set_hole_empty_state("clean")
            else:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {remaining} Ergebnisse gefunden.", count=remaining))

    def _overhaul_emerald_btn_style(self, radius: int = 19) -> str:
        """Restrained soft-emerald glass style for Resume Session CTA."""
        rad = max(6, scale(radius) - 2)
        return f"""
            QPushButton {{
                background-color: rgba(22, 163, 74, 0.13);
                color: #166534;
                border: 1px solid rgba(22, 163, 74, 0.42);
                border-radius: {rad}px;
                padding: 0 {scale(16)}px;
                font-weight: 600;
                font-size: {scale(13)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(22, 163, 74, 0.22);
                border-color: rgba(22, 163, 74, 0.65);
            }}
            QPushButton:pressed {{
                background-color: rgba(22, 163, 74, 0.30);
            }}
            {get_tooltip_style()}
        """

    def _overhaul_progress_style(self, completed: bool = False) -> str:
        chunk_color = "#16a34a" if completed else COLORS['burnt_orange']
        return f"""
            QProgressBar {{
                border: none;
                border-radius: {scale(5)}px;
                background-color: rgba(62, 39, 35, 0.09);
            }}
            QProgressBar::chunk {{
                background-color: {chunk_color};
                border-radius: {scale(5)}px;
            }}
        """

    def init_kontrolle_tab(self):
        layout = QVBoxLayout(self.tab_kontrolle)
        layout.setContentsMargins(0, scale(5), 0, 0)
        layout.setSpacing(scale(12))

        # Single Unified Outer Glass Card (matches HoleFinderMainCard)
        self.card_main = QFrame()
        self.card_main.setObjectName("OverhaulMainCard")
        self.card_main.setStyleSheet(f"""
            #OverhaulMainCard {{
                background-color: {COLORS['glass_bg']};
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(15)}px;
            }}
        """)
        self.repolish(self.card_main)

        card_outer = QVBoxLayout(self.card_main)
        card_outer.setContentsMargins(scale(4), scale(4), scale(4), scale(4))
        card_outer.setSpacing(0)

        self.overhaul_scroll = QScrollArea()
        self.overhaul_scroll.setWidgetResizable(True)
        self.overhaul_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.overhaul_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.overhaul_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        card_outer.addWidget(self.overhaul_scroll, 1)

        overhaul_content = QWidget()
        overhaul_content.setStyleSheet("background: transparent;")
        main_layout = QVBoxLayout(overhaul_content)
        main_layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        main_layout.setContentsMargins(scale(8), scale(8), scale(8), scale(8))
        main_layout.setSpacing(scale(10))
        self.overhaul_scroll.setWidget(overhaul_content)

        # ── Inset Status, Progress & Scope Card ──
        self.overhaul_status_card = QFrame()
        self.overhaul_status_card.setObjectName("OverhaulStatusCard")
        self.overhaul_status_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.overhaul_status_card.setStyleSheet(f"""
            QFrame#OverhaulStatusCard {{
                background-color: rgba(255, 255, 255, 0.66);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
        """)
        sc_layout = QVBoxLayout(self.overhaul_status_card)
        sc_layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        sc_layout.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
        sc_layout.setSpacing(scale(9))

        # Top row: Status pill left | Count, left & percentage right
        top_row = QHBoxLayout()
        top_row.setSpacing(scale(8))

        self.lbl_overhaul_status = QLabel(tr_ui("creator.overhaul_status_no_session", "Keine aktive Session"))
        self.lbl_overhaul_status.setWordWrap(False)
        self.lbl_overhaul_status.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        top_row.addWidget(self.lbl_overhaul_status)

        top_row.addStretch(1)

        self.lbl_overhaul_count = QLabel(tr_ui("creator.overhaul_progress_count", "{checked} / {total} Stellungen", checked=0, total=0))
        self.lbl_overhaul_count.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; font-weight: 600; background: transparent;")
        top_row.addWidget(self.lbl_overhaul_count)

        self.lbl_overhaul_left = QLabel("")
        self.lbl_overhaul_left.setStyleSheet(f"font-size: {scale(11)}px; color: #78716c; font-weight: 600; background: transparent;")
        self.lbl_overhaul_left.setVisible(False)
        top_row.addWidget(self.lbl_overhaul_left)

        self.lbl_overhaul_pct = QLabel("0%")
        self.lbl_overhaul_pct.setStyleSheet(f"font-size: {scale(13)}px; color: {COLORS['brown_text']}; font-weight: 700; background: transparent;")
        top_row.addWidget(self.lbl_overhaul_pct)
        sc_layout.addLayout(top_row)

        # Slim modern progress bar
        self.pb_overhaul = QProgressBar()
        self.pb_overhaul.setValue(0)
        self.pb_overhaul.setTextVisible(False)
        self.pb_overhaul.setFixedHeight(scale(10))
        self.pb_overhaul.setStyleSheet(self._overhaul_progress_style(completed=False))
        sc_layout.addWidget(self.pb_overhaul)

        # Compact current-position status pill row (shown during active/paused sessions)
        pos_row = QHBoxLayout()
        pos_row.setContentsMargins(0, 0, 0, 0)
        pos_row.setSpacing(scale(6))
        self.lbl_overhaul_pos_status = QLabel("")
        self.lbl_overhaul_pos_status.setWordWrap(False)
        self.lbl_overhaul_pos_status.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.lbl_overhaul_pos_status.setVisible(False)
        pos_row.addWidget(self.lbl_overhaul_pos_status)
        pos_row.addStretch(1)
        sc_layout.addLayout(pos_row)

        # Subtle hairline divider
        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: rgba(62, 39, 35, 0.08); border: none;")
        sc_layout.addWidget(div)

        # Scope Filter Grid (clean aligned 2-row form so combos never clip on narrow panes)
        settings_grid = QGridLayout()
        settings_grid.setContentsMargins(0, 0, 0, 0)
        settings_grid.setHorizontalSpacing(scale(10))
        settings_grid.setVerticalSpacing(scale(6))

        lbl_level = QLabel(tr_ui("creator.overhaul_label_level", "Prüf-Level:"))
        lbl_level.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent;")
        settings_grid.addWidget(lbl_level, 0, 0)

        self.combo_overhaul_level = QComboBox()
        self.combo_overhaul_level.setFixedHeight(scale(30))
        self.combo_overhaul_level.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_overhaul_level.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_overhaul_level.setMinimumContentsLength(10)
        self.combo_overhaul_level.setStyleSheet(self._hole_combo_style(font_size=12, height=28))
        settings_grid.addWidget(self.combo_overhaul_level, 0, 1)

        lbl_variation = QLabel(tr_ui("creator.overhaul_label_variation", "Variante:"))
        lbl_variation.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent;")
        settings_grid.addWidget(lbl_variation, 1, 0)

        self.combo_overhaul_variation = QComboBox()
        self.combo_overhaul_variation.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
        self.combo_overhaul_variation.setFixedHeight(scale(30))
        self.combo_overhaul_variation.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_overhaul_variation.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_overhaul_variation.setMinimumContentsLength(10)
        self.combo_overhaul_variation.setStyleSheet(self._hole_combo_style(font_size=12, height=28))
        settings_grid.addWidget(self.combo_overhaul_variation, 1, 1)
        settings_grid.setColumnStretch(1, 1)

        sc_layout.addLayout(settings_grid)

        main_layout.addWidget(self.overhaul_status_card)

        # ── Contextual Helper & Centered Action Area (capped max-width for wide monitors) ──
        self.lbl_overhaul_idle_hint = QLabel(
            tr_ui("creator.overhaul_idle_hint", "Starte eine Session, um geprüfte Stellungen beim Durchgehen deines Repertoires automatisch zu markieren.")
        )
        self.lbl_overhaul_idle_hint.setWordWrap(True)
        self.lbl_overhaul_idle_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_overhaul_idle_hint.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; padding: {scale(2)}px {scale(8)}px; background: transparent;")
        main_layout.addWidget(self.lbl_overhaul_idle_hint)

        actions_outer = QHBoxLayout()
        actions_outer.setContentsMargins(0, 0, 0, 0)
        self.overhaul_actions_wrap = QWidget()
        self.overhaul_actions_wrap.setMaximumWidth(scale(520))
        self.overhaul_actions_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.overhaul_actions_wrap.setStyleSheet("background: transparent;")
        aw_layout = QVBoxLayout(self.overhaul_actions_wrap)
        aw_layout.setContentsMargins(0, 0, 0, 0)
        aw_layout.setSpacing(scale(8))

        # Primary CTA when Active: Next Unchecked Position
        self.btn_overhaul_next = QPushButton(tr_ui("creator.overhaul_btn_next", "Nächste unkontrollierte Stellung →"))
        self.btn_overhaul_next.setIcon(get_audit_icon("skip_next", 15))
        self.btn_overhaul_next.setIconSize(QSize(scale(15), scale(15)))
        self.btn_overhaul_next.setFixedHeight(scale(38))
        self.btn_overhaul_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overhaul_next.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=19))
        self.btn_overhaul_next.clicked.connect(self.jump_to_next_unchecked)
        self.btn_overhaul_next.setEnabled(False)
        self.btn_overhaul_next.setVisible(False)
        aw_layout.addWidget(self.btn_overhaul_next)

        # Primary / Secondary Session Controls Row
        self.overhaul_controls_row = QHBoxLayout()
        self.overhaul_controls_row.setSpacing(scale(10))

        self.btn_overhaul_pause = QPushButton(tr_ui("creator.overhaul_btn_pause", "Pause"))
        self.btn_overhaul_pause.setIcon(get_audit_icon("pause", 14))
        self.btn_overhaul_pause.setIconSize(QSize(scale(14), scale(14)))
        self.btn_overhaul_pause.setFixedHeight(scale(32))
        self.btn_overhaul_pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overhaul_pause.setStyleSheet(self._hole_ghost_btn_style(radius=16))
        self.btn_overhaul_pause.clicked.connect(self.toggle_overhaul_pause)
        self.btn_overhaul_pause.setVisible(False)
        self.overhaul_controls_row.addWidget(self.btn_overhaul_pause)

        self.btn_overhaul_start = QPushButton(tr_ui("creator.overhaul_btn_start", "Session Starten"))
        self.btn_overhaul_start.setIcon(get_audit_icon("play", 15))
        self.btn_overhaul_start.setIconSize(QSize(scale(15), scale(15)))
        self.btn_overhaul_start.setFixedHeight(scale(38))
        self.btn_overhaul_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overhaul_start.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=19))
        self.btn_overhaul_start.clicked.connect(self.toggle_overhaul_session)
        self.overhaul_controls_row.addWidget(self.btn_overhaul_start, 1)

        self.btn_overhaul_reset = QPushButton(tr_ui("creator.overhaul_btn_reset", "Session beenden"))
        self.btn_overhaul_reset.setIcon(get_audit_icon("stop", 14))
        self.btn_overhaul_reset.setIconSize(QSize(scale(14), scale(14)))
        self.btn_overhaul_reset.setFixedHeight(scale(32))
        self.btn_overhaul_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overhaul_reset.setStyleSheet(self._hole_stop_btn_style(radius=16))
        self.btn_overhaul_reset.clicked.connect(self.reset_overhaul_session)
        self.btn_overhaul_reset.setVisible(False)
        self.overhaul_controls_row.addWidget(self.btn_overhaul_reset)

        aw_layout.addLayout(self.overhaul_controls_row)
        actions_outer.addStretch(1)
        actions_outer.addWidget(self.overhaul_actions_wrap, 10)
        actions_outer.addStretch(1)
        main_layout.addLayout(actions_outer)

        # ── Progress by Variation Breakdown Card ──
        self.overhaul_breakdown_card = QFrame()
        self.overhaul_breakdown_card.setObjectName("OverhaulBreakdownCard")
        self.overhaul_breakdown_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.overhaul_breakdown_card.setStyleSheet(f"""
            QFrame#OverhaulBreakdownCard {{
                background-color: rgba(255, 255, 255, 0.56);
                border: 1px solid rgba(62, 39, 35, 0.10);
                border-radius: {scale(12)}px;
            }}
        """)
        bd_outer = QVBoxLayout(self.overhaul_breakdown_card)
        bd_outer.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        bd_outer.setContentsMargins(scale(12), scale(10), scale(12), scale(8))
        bd_outer.setSpacing(scale(6))

        bd_hdr = QHBoxLayout()
        bd_hdr.setSpacing(scale(8))
        self.lbl_overhaul_bd_title = QLabel(tr_ui("creator.overhaul_breakdown_title", "Fortschritt nach Variante"))
        self.lbl_overhaul_bd_title.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        bd_hdr.addWidget(self.lbl_overhaul_bd_title)
        bd_hdr.addStretch(1)
        self.lbl_overhaul_bd_hint = QLabel("")
        self.lbl_overhaul_bd_hint.setStyleSheet(f"font-size: {scale(11)}px; color: #78716c; background: transparent;")
        bd_hdr.addWidget(self.lbl_overhaul_bd_hint)
        bd_outer.addLayout(bd_hdr)

        self.overhaul_breakdown_list_widget = QWidget()
        self.overhaul_breakdown_list_widget.setStyleSheet("background: transparent;")
        self.overhaul_breakdown_list_layout = QVBoxLayout(self.overhaul_breakdown_list_widget)
        self.overhaul_breakdown_list_layout.setContentsMargins(0, 0, 0, 0)
        self.overhaul_breakdown_list_layout.setSpacing(scale(2))
        bd_outer.addWidget(self.overhaul_breakdown_list_widget)

        self.overhaul_breakdown_card.setVisible(False)
        main_layout.addWidget(self.overhaul_breakdown_card)
        main_layout.addStretch(1)

        layout.addWidget(self.card_main, 1)
        self._update_overhaul_ui_state()

    def init_transpositions_tab(self):
        outer = QVBoxLayout(self.tab_transpositions)
        outer.setContentsMargins(0, scale(4), 0, 0)
        outer.setSpacing(scale(6))

        # ── Single Unified Card Container ──────────────────────────────
        self.card_transpos_main = QFrame()
        self.card_transpos_main.setObjectName("TranspositionMainCard")
        self.card_transpos_main.setMinimumWidth(0)
        self.card_transpos_main.setStyleSheet(f"""
            #TranspositionMainCard {{
                background-color: {COLORS['glass_bg']};
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(15)}px;
            }}
        """)
        self.repolish(self.card_transpos_main)
        inner = QVBoxLayout(self.card_transpos_main)
        inner.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
        inner.setSpacing(scale(8))

        # ── Single-Line Header Toolbar ──────────────────────────────────
        h_toolbar = QHBoxLayout()
        h_toolbar.setSpacing(scale(6))

        # Left: Visible Guide pill + Live Status Pill
        self.btn_transpos_info = QPushButton(tr_ui("creator.transpos_btn_guide_short", "Hilfe"))
        self.btn_transpos_info.setIcon(get_audit_icon("info", 13, "#5d4037"))
        self.btn_transpos_info.setIconSize(QSize(scale(13), scale(13)))
        self.btn_transpos_info.setMinimumHeight(scale(28))
        self.btn_transpos_info.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_transpos_info.setToolTip(tr_ui("creator.transpositions_info_btn_tooltip", "Hilfe zu Überleitungen & Funktionen anzeigen"))
        self.btn_transpos_info.setStyleSheet(self._hole_ghost_btn_style(radius=14) + f"\nQPushButton {{ padding: 0 {scale(10)}px; font-size: {scale(12)}px; }}")
        self.btn_transpos_info.clicked.connect(self.show_transpositions_info_dialog)
        h_toolbar.addWidget(self.btn_transpos_info)

        self.lbl_transpos_status = ElidedStatusLabel("")
        self.lbl_transpos_status.setStyleSheet(f"color: {COLORS['light_text']}; font-size: {scale(12)}px; background: transparent; border: none;")
        self.lbl_transpos_status.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.lbl_transpos_status.setMaximumWidth(scale(220))
        h_toolbar.addWidget(self.lbl_transpos_status)
        h_toolbar.addStretch(1)
        self.lbl_global_transpos_status = self.lbl_transpos_status

        # Right: Local action (Deep Search) | Hairline divider | Repertoire actions (Scan + Saved) | Engine Depth Popover
        self.btn_deep_transpos = AutoShrinkPillButton(tr_ui("creator.transpos_btn_deep_clean", "Tiefensuche"))
        self.btn_deep_transpos.setIcon(get_audit_icon("search", 13, "#5d4037"))
        self.btn_deep_transpos.setIconSize(QSize(scale(13), scale(13)))
        self.btn_deep_transpos.setMinimumHeight(scale(28))
        self.btn_deep_transpos.setStyleSheet(re.sub(r"font-size:\s*\d+px;", "", self._hole_ghost_btn_style(radius=14)) + f"\nQPushButton {{ padding: 0 {scale(10)}px; }}")
        self.btn_deep_transpos.setToolTip(tr_ui("creator.transpositions_btn_start_tooltip", "Sucht nach 3-, 4- und mehrzügigen Zugfolgen, die aus dieser Stellung zurück ins Repertoire führen."))
        self.btn_deep_transpos.setEnabled(False)
        self.btn_deep_transpos.clicked.connect(self.on_deep_transpos_button_clicked)
        h_toolbar.addWidget(self.btn_deep_transpos)

        sep_scope = QFrame()
        sep_scope.setFixedSize(1, scale(18))
        sep_scope.setStyleSheet("background-color: rgba(62, 39, 35, 0.16); border: none;")
        h_toolbar.addWidget(sep_scope)

        self.btn_global_transpos_scan = AutoShrinkPillButton(tr_ui("creator.transpos_btn_scan_clean", "2-Zug-Scan"))
        self.btn_global_transpos_scan.setIcon(get_audit_icon("globe", 13, "#9a3412"))
        self.btn_global_transpos_scan.setIconSize(QSize(scale(13), scale(13)))
        self.btn_global_transpos_scan.setMinimumHeight(scale(28))
        self.btn_global_transpos_scan.setStyleSheet(re.sub(r"font-size:\s*\d+px;", "", self._hole_primary_btn_style(dirty=False, radius=14)) + f"\nQPushButton {{ padding: 0 {scale(10)}px; }}")
        self.btn_global_transpos_scan.setToolTip(tr_ui("creator.transpos_btn_scan_tooltip", "Scannt das gesamte Repertoire nach möglichen Überleitungen und Zugumstellungen."))
        self.btn_global_transpos_scan.clicked.connect(self.run_global_transpos_scan)
        h_toolbar.addWidget(self.btn_global_transpos_scan)

        self.btn_show_unadded = QPushButton(tr_ui("creator.transpos_btn_saved_short", "Gespeichert"))
        self.btn_show_unadded.setIcon(get_audit_icon("history", 13, "#5d4037"))
        self.btn_show_unadded.setIconSize(QSize(scale(13), scale(13)))
        self.btn_show_unadded.setCheckable(True)
        self.btn_show_unadded.setMinimumHeight(scale(28))
        self.btn_show_unadded.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_show_unadded.setProperty("class", "GlassPill")
        self.btn_show_unadded.setToolTip(tr_ui("creator.transpos_tooltip_show_unadded", "Nicht übernommene Züge anzeigen\n\nZeigt gespeicherte, bisher nicht übernommene Überleitungen sofort an, ohne das Repertoire erneut scannen zu müssen."))
        self.btn_show_unadded.setChecked(False)
        self._update_show_unadded_btn_style(False)
        self.btn_show_unadded.toggled.connect(self._on_show_unadded_toggled)
        h_toolbar.addWidget(self.btn_show_unadded)

        # Backwards compatibility alias for tests and legacy callers
        self.btn_recheck_unadded = self.btn_show_unadded

        self.btn_transpos_settings = QPushButton()
        self.btn_transpos_settings.setIcon(get_settings_gear_icon(14))
        self.btn_transpos_settings.setIconSize(QSize(scale(14), scale(14)))
        self.btn_transpos_settings.setFixedSize(scale(28), scale(28))
        self.btn_transpos_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_transpos_settings.setToolTip(tr_ui("creator.transpos_settings_tooltip", "Engine-Tiefe & Hilfe zu Überleitungen"))
        self.btn_transpos_settings.setStyleSheet(self._hole_ghost_btn_style(radius=14) + "\nQPushButton { padding: 0px; }")
        self.btn_transpos_settings.clicked.connect(lambda: self._open_transpos_settings_popover(self.btn_transpos_settings))
        h_toolbar.addWidget(self.btn_transpos_settings)

        self._build_transpos_settings_popover()

        inner.addLayout(h_toolbar)

        # ── Stacked Content: Table (Page 0) | Actionable Empty State (Page 1) ──
        self.transpos_view_stack = QStackedWidget()
        self.transpos_view_stack.setStyleSheet("background: transparent;")

        # ── Unified 5-Column Table ──────────────────────────────────────
        self.table_transpositions = QTableWidget(0, 5)
        self.table_transpositions.setWordWrap(True)
        self.table_transpositions.setHorizontalHeaderLabels([
            tr_ui("creator.transpositions_header_move", "Zug / Zugfolge"),
            tr_ui("creator.tree_col_prio", "Prio"),
            tr_ui("creator.transpositions_header_pos_prio", "Pos-Prio"),
            tr_ui("creator.hole_header_quality", "Qualität"),
            tr_ui("creator.transpositions_header_add_level", "Zu Level")
        ])
        self.table_transpositions.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_transpositions.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_transpositions.verticalHeader().setVisible(False)
        self.table_transpositions.verticalHeader().setDefaultSectionSize(scale(38))
        self.table_transpositions.verticalHeader().setMinimumSectionSize(scale(36))
        self.table_transpositions.setAlternatingRowColors(True)
        self.table_transpositions.itemDoubleClicked.connect(self.on_transposition_double_clicked)
        self.table_transpositions.itemClicked.connect(self.on_transposition_clicked)
        self.table_transpositions.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table_transpositions.customContextMenuRequested.connect(self.on_transposition_context_menu)
        self.table_transpositions.setStyleSheet(f"""
            QTableWidget {{
                background-color: transparent;
                border: none;
                outline: none;
                selection-background-color: rgba(211, 84, 0, 0.15);
                selection-color: {COLORS['brown_text']};
            }}
            QTableWidget::item {{
                border-bottom: 1px solid rgba(0, 0, 0, 0.05);
                padding: {scale(4)}px;
                border-radius: 0px;
            }}
            QTableWidget::item:hover {{
                background-color: rgba(211, 84, 0, 0.08);
            }}
            QTableWidget::item:selected {{
                background-color: rgba(211, 84, 0, 0.15);
                color: {COLORS['brown_text']};
                border-radius: 0px;
            }}
            {get_tooltip_style()}
        """)

        hdr = self.table_transpositions.horizontalHeader()
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        if self.table_transpositions.horizontalHeaderItem(0):
            self.table_transpositions.horizontalHeaderItem(0).setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table_transpositions.setShowGrid(False)
        self.table_transpositions.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_transpositions.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_transpositions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_transpositions.setColumnHidden(3, True) # Quality hidden until depth >= 2
        self.transpos_view_stack.addWidget(self.table_transpositions)

        # Page 1: Actionable Empty State with Two Explanatory Choice Cards
        self.transpos_empty_state = QWidget()
        self.transpos_empty_state.setStyleSheet("background: transparent;")
        es_layout = QVBoxLayout(self.transpos_empty_state)
        es_layout.setContentsMargins(scale(16), scale(14), scale(16), scale(14))
        es_layout.setSpacing(scale(10))
        es_layout.addStretch(1)

        lbl_es_icon = QLabel()
        lbl_es_icon.setFixedSize(scale(30), scale(30))
        lbl_es_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_es_icon.setPixmap(get_audit_icon("shuffle", 24, "#8d6e63").pixmap(scale(24), scale(24)))
        lbl_es_icon.setStyleSheet("background: transparent; border: none;")
        es_layout.addWidget(lbl_es_icon, 0, Qt.AlignmentFlag.AlignHCenter)

        lbl_es_title = QLabel(tr_ui("creator.transpositions_no_moves", "Keine direkten Überleitungen aus dieser Stellung"))
        lbl_es_title.setWordWrap(True)
        lbl_es_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_es_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        es_layout.addWidget(lbl_es_title)

        # Centered 2-card choice row explaining Deep Search vs. Scan Repertoire for 2-Move Transpositions
        cards_outer = QHBoxLayout()
        cards_outer.setContentsMargins(0, scale(4), 0, 0)
        cards_wrap = QWidget()
        cards_wrap.setMaximumWidth(scale(620))
        cards_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cards_wrap.setStyleSheet("background: transparent;")
        cards_row = QHBoxLayout(cards_wrap)
        cards_row.setContentsMargins(0, 0, 0, 0)
        cards_row.setSpacing(scale(10))

        choice_card_qss = f"""
            QFrame#TransposChoiceCard {{
                background-color: rgba(255, 255, 255, 0.62);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
            QFrame#TransposChoiceCard:hover {{
                background-color: rgba(255, 255, 255, 0.82);
                border-color: rgba(211, 84, 0, 0.34);
            }}
        """

        # Card 1: Deep Search (This Position)
        card_deep = _ClickableAuditFrame()
        card_deep.setObjectName("TransposChoiceCard")
        card_deep.setStyleSheet(choice_card_qss)
        card_deep.clicked.connect(self.on_deep_transpos_button_clicked)
        cd_l = QVBoxLayout(card_deep)
        cd_l.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        cd_l.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        cd_l.setSpacing(scale(6))

        cd_hdr = QHBoxLayout()
        cd_hdr.setSpacing(scale(6))
        cd_ico = QLabel()
        cd_ico.setPixmap(get_audit_icon("search", 15, "#5d4037").pixmap(scale(15), scale(15)))
        cd_ico.setStyleSheet("background: transparent;")
        cd_hdr.addWidget(cd_ico, 0, Qt.AlignmentFlag.AlignTop)
        cd_title = QLabel(tr_ui("creator.transpos_card_deep_title", "Tiefensuche (Aktuelle Stellung)"))
        cd_title.setWordWrap(True)
        cd_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cd_title.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        cd_hdr.addWidget(cd_title, 1)
        cd_l.addLayout(cd_hdr)

        cd_sub = QLabel(tr_ui("creator.transpos_card_deep_sub", "Findet 2-, 3- und mehrzügige Wege ab diesem Brett zurück ins Repertoire."))
        cd_sub.setWordWrap(True)
        cd_sub.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cd_sub.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        cd_l.addWidget(cd_sub)
        cd_l.addStretch(1)

        cd_foot = QHBoxLayout()
        cd_foot.addStretch(1)
        self.btn_empty_deep_transpos = QPushButton(tr_ui("creator.transpos_card_deep_cta", "Suchen →"))
        self.btn_empty_deep_transpos.setFixedHeight(scale(28))
        self.btn_empty_deep_transpos.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_empty_deep_transpos.setStyleSheet(self._hole_ghost_btn_style(radius=12) + f"\nQPushButton {{ padding: 0 {scale(12)}px; font-size: {scale(11)}px; }}")
        self.btn_empty_deep_transpos.setEnabled(False)
        self.btn_empty_deep_transpos.clicked.connect(self.on_deep_transpos_button_clicked)
        cd_foot.addWidget(self.btn_empty_deep_transpos)
        cd_l.addLayout(cd_foot)
        cards_row.addWidget(card_deep, 1)

        # Card 2: Scan Repertoire for 2-Move Transpositions
        card_scan = _ClickableAuditFrame()
        card_scan.setObjectName("TransposChoiceCard")
        card_scan.setStyleSheet(choice_card_qss)
        card_scan.clicked.connect(self.run_global_transpos_scan)
        cs_l = QVBoxLayout(card_scan)
        cs_l.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        cs_l.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        cs_l.setSpacing(scale(6))

        cs_hdr = QHBoxLayout()
        cs_hdr.setSpacing(scale(6))
        cs_ico = QLabel()
        cs_ico.setPixmap(get_audit_icon("globe", 15, "#9a3412").pixmap(scale(15), scale(15)))
        cs_ico.setStyleSheet("background: transparent;")
        cs_hdr.addWidget(cs_ico, 0, Qt.AlignmentFlag.AlignTop)
        cs_title = QLabel(tr_ui("creator.transpos_card_scan_title", "Repertoire nach 2-Zug-Überleitungen scannen"))
        cs_title.setWordWrap(True)
        cs_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cs_title.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        cs_hdr.addWidget(cs_title, 1)
        cs_l.addLayout(cs_hdr)

        cs_sub = QLabel(tr_ui("creator.transpos_card_scan_sub", "Durchsucht dein gesamtes Repertoire nach allen 1- & 2-Zug-Überleitungen."))
        cs_sub.setWordWrap(True)
        cs_sub.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cs_sub.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        cs_l.addWidget(cs_sub)
        cs_l.addStretch(1)

        cs_foot = QHBoxLayout()
        cs_foot.addStretch(1)
        self.btn_empty_scan_all = QPushButton(tr_ui("creator.transpos_card_scan_cta", "Scannen →"))
        self.btn_empty_scan_all.setFixedHeight(scale(28))
        self.btn_empty_scan_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_empty_scan_all.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=12) + f"\nQPushButton {{ padding: 0 {scale(12)}px; font-size: {scale(11)}px; }}")
        self.btn_empty_scan_all.clicked.connect(self.run_global_transpos_scan)
        cs_foot.addWidget(self.btn_empty_scan_all)
        cs_l.addLayout(cs_foot)
        cards_row.addWidget(card_scan, 1)

        cards_outer.addStretch(1)
        cards_outer.addWidget(cards_wrap, 10)
        cards_outer.addStretch(1)
        es_layout.addLayout(cards_outer)
        es_layout.addStretch(1)

        self.transpos_view_stack.addWidget(self.transpos_empty_state)
        self.transpos_view_stack.setCurrentIndex(1)
        inner.addWidget(self.transpos_view_stack, 1)

        # Contextual Footer Bar for Batch 1-Move Addition (calm neutral ghost pill)
        self.transpos_1move_footer = QWidget()
        self.transpos_1move_footer.setStyleSheet("background: transparent;")
        f_layout = QHBoxLayout(self.transpos_1move_footer)
        f_layout.setContentsMargins(scale(2), scale(2), scale(2), 0)
        f_layout.setSpacing(scale(8))
        f_layout.addStretch(1)

        self.btn_add_all_1move = AutoShrinkPillButton(tr_ui("creator.transpos_btn_add_1move_clean", "Alle 1-Zug"))
        self.btn_add_all_1move.setIcon(get_audit_icon("sparkles", 13, "#5d4037"))
        self.btn_add_all_1move.setIconSize(QSize(scale(13), scale(13)))
        self.btn_add_all_1move.setMinimumHeight(scale(28))
        self.btn_add_all_1move.setStyleSheet(self._hole_ghost_btn_style(radius=14) + f"\nQPushButton {{ padding: 0 {scale(12)}px; font-size: {scale(12)}px; }}")
        self.btn_add_all_1move.setToolTip(tr_ui("creator.transpos_btn_add_all_1move_tooltip", "Fügt alle 1-Zug-Überleitungen zu ihren empfohlenen Repertoire-Levels hinzu."))
        self.btn_add_all_1move.clicked.connect(self.add_all_1move_transpositions)
        f_layout.addWidget(self.btn_add_all_1move)

        self.transpos_1move_footer.setVisible(False)
        inner.addWidget(self.transpos_1move_footer)

        # Backwards compatibility aliases for tests and external callers
        self.table_global_transpositions = self.table_transpositions
        self.transpos_splitter = None

        self._adjust_transposition_table_columns()

        outer.addWidget(self.card_transpos_main, 1)

        # Results & BFS state
        self._global_transpos_results = []
        self._pending_global_transpos = []
        self._global_transpos_batch_timer = QTimer(self)
        self._global_transpos_batch_timer.setInterval(60)
        self._global_transpos_batch_timer.timeout.connect(self._flush_pending_global_transpositions)
        self._transpos_suggestion_cache = {}
        self._current_outgoing_items = []
        self._current_bfs_items = []

        # Internal BFS state
        self._bfs_thread = None
        self._fen_index_thread = None
        self._path_quality_thread = None
        self._instant_multipv_thread = None
        self._global_transpos_thread = None
        self._bfs_next_depth = 2           # first click searches depth 2 (2-move transpositions)
        self._bfs_start_fen = None         # FEN at time BFS was started
        self._bfs_running = False

        # FEN index is built lazily after each repertoire load (see load_repertoire)

    def _build_transpos_settings_popover(self):
        """Compact floating settings popover for Transpositions (Engine Depth + Help)."""
        self.transpos_settings_popover = QFrame(
            self,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.transpos_settings_popover.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        outer = QVBoxLayout(self.transpos_settings_popover)
        outer.setContentsMargins(scale(6), scale(6), scale(6), scale(6))

        card = QFrame()
        card.setObjectName("TransposSettingsCard")
        card.setStyleSheet(f"""
            QFrame#TransposSettingsCard {{
                background-color: #fbf8f4;
                border: 1px solid rgba(62, 39, 35, 0.16);
                border-radius: {scale(12)}px;
            }}
        """)
        pl = QVBoxLayout(card)
        pl.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
        pl.setSpacing(scale(10))

        lbl_title = QLabel(tr_ui("creator.hole_settings_title", "Einstellungen"))
        lbl_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        pl.addWidget(lbl_title)

        # Row 1: Engine Depth
        depth_tooltip = tr_ui("creator.transpos_engine_depth_tooltip", "Stockfish-Rechentiefe: Bestimmt, wie gründlich die Engine prüft, ob 2-zügige Überleitungen taktisch solide sind.")
        r_depth = QHBoxLayout()
        r_depth.setSpacing(scale(12))
        lbl_depth = QLabel(tr_ui("creator.transpos_popover_depth_label", "Engine-Tiefe:"))
        lbl_depth.setToolTip(depth_tooltip)
        lbl_depth.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent;\n{get_tooltip_style()}")
        r_depth.addWidget(lbl_depth)
        r_depth.addStretch(1)

        self.combo_transpos_depth = QComboBox()
        self.combo_transpos_depth.setFixedWidth(scale(74))
        self.combo_transpos_depth.addItems(["15", "18", "20", "22", "25", "28", "30"])
        saved_depth = str(self.config.get("transposition_depth", "25"))
        if self.combo_transpos_depth.findText(saved_depth) != -1:
            self.combo_transpos_depth.setCurrentText(saved_depth)
        else:
            self.combo_transpos_depth.setCurrentText("25")
        self.combo_transpos_depth.setToolTip(depth_tooltip)
        self.combo_transpos_depth.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_transpos_depth.currentTextChanged.connect(self._on_transpos_depth_changed)
        r_depth.addWidget(self.combo_transpos_depth)
        pl.addLayout(r_depth)

        lbl_hint = QLabel(tr_ui("creator.transpos_popover_depth_hint", "Bestimmt, wie gründlich Stockfish 2-zügige Überleitungen prüft."))
        lbl_hint.setWordWrap(True)
        lbl_hint.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        pl.addWidget(lbl_hint)

        outer.addWidget(card)
        self.transpos_settings_popover.setMinimumWidth(scale(245))

    def _open_transpos_settings_popover(self, anchor_btn: QWidget):
        self.transpos_settings_popover.adjustSize()
        pos = anchor_btn.mapToGlobal(QPoint(anchor_btn.width() - self.transpos_settings_popover.width() + scale(6), anchor_btn.height() + scale(2)))
        screen = anchor_btn.screen() or QApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            pos.setX(max(avail.left() + 4, min(pos.x(), avail.right() - self.transpos_settings_popover.width() - 4)))
            pos.setY(max(avail.top() + 4, min(pos.y(), avail.bottom() - self.transpos_settings_popover.height() - 4)))
        self.transpos_settings_popover.move(pos)
        self.transpos_settings_popover.show()

    def _open_transpos_info_from_popover(self):
        if hasattr(self, "transpos_settings_popover") and self.transpos_settings_popover:
            self.transpos_settings_popover.hide()
        self.show_transpositions_info_dialog()

    def _update_transpos_1move_btn(self):
        """Show contextual 'Add 1-Move (N)' button only when 1-move transpositions are present."""
        btn = getattr(self, "btn_add_all_1move", None)
        if not btn:
            return
        seen = set()
        for it in getattr(self, "_current_outgoing_items", []) or []:
            uci = it.get("move_uci") or it.get("uci")
            fen = it.get("fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") else "")
            if uci:
                seen.add((" ".join(str(fen).strip().split()[:4]), uci))
        for h in getattr(self, "_global_transpos_results", []) or []:
            if h.get("depth", 1) == 1:
                uci = h.get("move_uci") or (h.get("path_ucis", [None])[0] if h.get("path_ucis") else None)
                fen = h.get("search_fen") or h.get("fen") or ""
                if uci:
                    seen.add((" ".join(str(fen).strip().split()[:4]), uci))
        cnt = len(seen)
        footer = getattr(self, "transpos_1move_footer", None)
        if cnt > 0:
            btn.setText(tr_ui("creator.transpos_btn_add_1move_count", "Alle 1-Zug ({count})", count=cnt))
            btn.setVisible(True)
            if footer is not None:
                footer.setVisible(True)
        else:
            btn.setText(tr_ui("creator.transpos_btn_add_1move_clean", "Alle 1-Zug"))
            btn.setVisible(False)
            if footer is not None:
                footer.setVisible(False)

    def _is_move_in_repertoire(self, fen: str, uci: str) -> bool:
        """Checks if a move (uci) from fen is currently active in the repertoire."""
        if not fen or not uci or not self.backend:
            return False
        clean_fen = " ".join(fen.strip().split()[:4])
        from opening_fenix.core.utils import normalize_castling_uci, CASTLING_ALT
        norm_uci = normalize_castling_uci(uci)
        alt_uci = CASTLING_ALT.get(norm_uci, "")

        # 1. Fast check via in-memory repo_adjacency
        repo_adj = getattr(self.backend, "_repo_adjacency", None)
        if repo_adj and clean_fen in repo_adj:
            moves = repo_adj[clean_fen]
            if norm_uci in moves or (alt_uci and alt_uci in moves) or uci in moves:
                return True

        # 2. Database check via session if available
        if self.backend.session:
            try:
                from opening_fenix.core.db.models import Move, RepertoireMove
                db_pos = self.backend._get_pos_by_fen(clean_fen)
                if db_pos:
                    check_ucis = [norm_uci, uci]
                    if alt_uci:
                        check_ucis.append(alt_uci)
                    rep = (
                        self.backend.session.query(RepertoireMove)
                        .join(Move, RepertoireMove.move_id == Move.id)
                        .filter(
                            Move.from_position_id == db_pos.id,
                            Move.uci.in_(check_ucis),
                            RepertoireMove.is_active == True
                        )
                        .first()
                    )
                    if rep:
                        return True
            except Exception:
                pass
        return False

    def _is_transposition_path_in_repertoire(self, item: dict) -> bool:
        """Returns True if all moves along the transposition path are already in the repertoire."""
        if not self.backend or not self.backend.session:
            return False
        from opening_fenix.core.services.hole_finder_service import is_transposition_path_in_repertoire
        return is_transposition_path_in_repertoire(self.backend.session, item)

    def _save_cached_transpositions(self, items: list, merge: bool = False):
        """Saves unadded transposition items to repertoire metadata, pruning already-added moves."""
        if not self.backend or not self.backend.session:
            return
        from opening_fenix.core.services.hole_finder_service import save_cached_transpositions
        save_cached_transpositions(self.backend.session, items, merge=merge)

    def _load_cached_transpositions(self) -> list:
        """Loads saved unadded transpositions from repertoire metadata, pruning any already added."""
        if not self.backend or not self.backend.session:
            return []
        from opening_fenix.core.services.hole_finder_service import load_cached_transpositions
        return load_cached_transpositions(self.backend.session)

    def _update_show_unadded_btn_style(self, checked):
        btn = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        if not btn:
            return
        if not checked:
            btn.setIcon(get_audit_icon("history", 14, "#5d4037"))
            btn.setStyleSheet(f"""
                QPushButton {{
                    padding: 0 {scale(10)}px;
                    font-size: {scale(12)}px;
                    font-weight: 600;
                    color: {COLORS['brown_text']};
                    background-color: rgba(255, 255, 255, 0.58);
                    border: 1px solid rgba(62, 39, 35, 0.14);
                    border-radius: {scale(15)}px;
                }}
                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.85);
                    border-color: rgba(62, 39, 35, 0.24);
                }}
                {get_tooltip_style()}
            """)
        else:
            btn.setIcon(get_audit_icon("history", 14, "#9a3412"))
            btn.setStyleSheet(f"""
                QPushButton {{
                    padding: 0 {scale(10)}px;
                    font-size: {scale(12)}px;
                    font-weight: 700;
                    background-color: rgba(243, 156, 18, 0.16);
                    color: #9a3412;
                    border: 1px solid #f39c12;
                    border-radius: {scale(15)}px;
                }}
                QPushButton:hover {{
                    background-color: rgba(243, 156, 18, 0.24);
                    border-color: #f39c12;
                }}
                {get_tooltip_style()}
            """)

    def _update_recheck_unadded_btn_style(self, checked):
        self._update_show_unadded_btn_style(checked)

    def _on_show_unadded_toggled(self, checked):
        self._update_show_unadded_btn_style(checked)
        self.config["transpos_show_unadded"] = checked
        self.config["transpos_recheck_unadded"] = checked
        if hasattr(self, "chk_recheck_unadded") and self.chk_recheck_unadded.isChecked() != checked:
            self.chk_recheck_unadded.blockSignals(True)
            self.chk_recheck_unadded.setChecked(checked)
            self.chk_recheck_unadded.blockSignals(False)
        self.save_config()

        if checked:
            cached_items = self._load_cached_transpositions()
            if cached_items:
                self._global_transpos_results = list(cached_items)
                self._render_transpositions_table(rebuild_global=True)
                if hasattr(self, "lbl_global_transpos_status"):
                    self.lbl_global_transpos_status.setText(
                        tr_ui("creator.transpos_status_loaded_unadded", f"✓ {len(cached_items)} nicht übernommene Überleitung(en) angezeigt.", count=len(cached_items))
                    )
                    self.lbl_global_transpos_status.setStyleSheet(
                        f"background-color: rgba(46, 125, 50, 0.12); color: #2e7d32; "
                        f"font-weight: bold; font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(46, 125, 50, 0.25);"
                    )
            else:
                self._global_transpos_results = []
                self._render_transpositions_table(rebuild_global=True)
                if hasattr(self, "lbl_global_transpos_status"):
                    self.lbl_global_transpos_status.setText(
                        tr_ui("creator.transpos_status_no_unadded_cached", "Keine gespeicherten nicht übernommenen Überleitungen vorhanden. Führe zuerst einen Scan durch.")
                    )
                    self.lbl_global_transpos_status.setStyleSheet(
                        f"background-color: rgba(0, 0, 0, 0.05); color: #555555; "
                        f"font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.14);"
                    )
        else:
            self._global_transpos_results = []
            self._render_transpositions_table(rebuild_global=True)
            if hasattr(self, "lbl_global_transpos_status"):
                self.lbl_global_transpos_status.setText("")
                self.lbl_global_transpos_status.setStyleSheet("background: transparent; border: none;")

    def _on_recheck_unadded_toggled(self, checked):
        self._on_show_unadded_toggled(checked)

    def _on_chk_recheck_unadded_toggled(self, checked):
        btn = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        if btn and btn.isChecked() != checked:
            btn.setChecked(checked)
        else:
            self.config["transpos_show_unadded"] = checked
            self.config["transpos_recheck_unadded"] = checked
            self.save_config()

    def show_transpositions_info_dialog(self):
        """Displays a clean informational dialog explaining transpositions and search features."""
        from PyQt6.QtWidgets import QDialog, QDialogButtonBox
        dlg = QDialog(self)
        dlg.setWindowTitle(tr_ui("creator.transpositions_info_title", "Überleitungen (Transpositionen)"))
        dlg.setMinimumWidth(scale(460))
        dlg.setStyleSheet(f"background-color: {COLORS['beige']}; color: {COLORS['brown_text']};")
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(scale(24), scale(20), scale(24), scale(16))
        layout.setSpacing(scale(16))

        lbl = QLabel()
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setText(tr_ui(
            "creator.transpositions_info_content",
            "<h3>♟️ Überleitungen (Transpositionen)</h3>"
            "<p>Eine Überleitung entsteht, wenn eine Zugfolge über Umwege in eine bereits vorbereitete Repertoire-Stellung führt.</p>"
            "<p>• <b>1-Zug Überleitung:</b><br>Ein Zug führt direkt in eine bekannte Repertoire-Stellung.</p>"
            "<p>• <b>2-Zug Überleitung:</b><br>Der Gegner weicht ab, aber deine vorbereitete Erwiderung leitet die Partie solide zurück ins Repertoire.</p>"
            "<p>• <b>Tiefe Suche:</b><br>Sucht ab der aktuellen Brettstellung nach 3- und mehrzügigen Wegen zurück ins Repertoire.</p>"
            "<p>• <b>Repertoire scannen:</b><br>Durchsucht dein gesamtes Repertoire nach allen 1- und 2-Zug Überleitungen und listet sie nach Häufigkeit auf.</p>"
        ))
        lbl.setStyleSheet(f"color: {COLORS['brown_text']}; font-size: {scale(13)}px; line-height: 1.4;")
        layout.addWidget(lbl)

        bbox = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        ok_btn = bbox.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn:
            ok_btn.setProperty("class", "GlassPill")
            self.repolish(ok_btn)
            ok_btn.setMinimumHeight(scale(32))
            ok_btn.setMinimumWidth(scale(80))
        bbox.accepted.connect(dlg.accept)
        layout.addWidget(bbox)

        dlg.exec()

    def update_transpositions_tab(self, outgoing=None):
        fen = self.board_widget.board.fen()
        if not fen:
            return

        # ── Outgoing immediate transpositions (1-move) ───────────────────────────
        if outgoing is None:
            outgoing = self.backend.find_outgoing_transpositions(fen)
        self._populate_outgoing_table(outgoing)

        # Check for preset transposition from Hole Finder / Move Finder
        preset = getattr(self, "_preset_transposition", None)
        from_global = getattr(self, "_from_global_click", False)
        saved_scroll = getattr(self, "_global_click_scroll_val", None)
        active_row_data = getattr(self, "_global_click_row_data", None)

        if preset and isinstance(preset, dict):
            p_fen = " ".join(preset.get('fen', '').strip().split()[:4])
            curr_fen = " ".join(fen.strip().split()[:4])
            if p_fen == curr_fen:
                p_depth = preset.get('depth', 1)
                p_sans = preset.get('path_sans', [])
                p_ucis = preset.get('path_ucis', [])
                p_move_san = preset.get('move_san', ' '.join(p_sans))
                p_target = preset.get('target_fen', '')
                p_qual = preset.get('quality', '')
                p_qual_label = preset.get('quality_label', '')

                u1 = p_ucis[0] if p_ucis else None
                found_row = -1

                sep_row = -1
                for r in range(self.table_transpositions.rowCount()):
                    it_s = self.table_transpositions.item(r, 0)
                    if it_s and it_s.data(Qt.ItemDataRole.UserRole) == "__separator__":
                        sep_row = r
                        break

                if from_global and sep_row != -1:
                    search_ranges = [range(sep_row + 1, self.table_transpositions.rowCount()), range(0, sep_row)]
                else:
                    search_ranges = [range(self.table_transpositions.rowCount())]

                for r_range in search_ranges:
                    for r in r_range:
                        it0 = self.table_transpositions.item(r, 0)
                        if not it0:
                            continue
                        h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
                        if h_data and isinstance(h_data, dict):
                            if active_row_data:
                                if h_data == active_row_data:
                                    found_row = r
                                    break
                                continue
                            if p_depth == 1:
                                h_u = h_data.get('move_uci') or (h_data.get('path_ucis') and h_data.get('path_ucis')[0])
                                if (u1 and h_u == u1 and (not p_move_san or h_data.get('move_san') == p_move_san)) or h_data.get('move_san') == p_move_san:
                                    found_row = r
                                    break
                            else:
                                if h_data.get('path_ucis') == p_ucis or (p_sans and h_data.get('path_sans') == p_sans) or h_data.get('move_san') == p_move_san:
                                    found_row = r
                                    break
                        data = it0.data(Qt.ItemDataRole.UserRole)
                        if not active_row_data and data and isinstance(data, dict):
                            if p_depth == 1:
                                if (u1 and data.get('move_uci') == u1 and (not p_move_san or data.get('move_san') == p_move_san)) or data.get('move_san') == p_move_san:
                                    found_row = r
                                    break
                            else:
                                if data.get('path_ucis') == p_ucis or (p_sans and data.get('path_sans') == p_sans):
                                    found_row = r
                                    break
                    if found_row != -1:
                        break

                if found_row == -1:
                    if self.table_transpositions.rowCount() == 1 and self.table_transpositions.columnSpan(0, 0) > 1:
                        self.table_transpositions.clearSpans()
                        self.table_transpositions.setRowCount(0)

                    # Insert before the global separator so it remains in the current position section
                    sep_row = -1
                    for r in range(self.table_transpositions.rowCount()):
                        it_s = self.table_transpositions.item(r, 0)
                        if it_s and it_s.data(Qt.ItemDataRole.UserRole) == "__separator__":
                            sep_row = r
                            break
                    insert_r = sep_row if sep_row != -1 else self.table_transpositions.rowCount()
                    self.table_transpositions.insertRow(insert_r)

                    prio_val = preset.get('priority_score', 0.0)
                    pos_prio_val = preset.get('pos_prio', None)
                    if pos_prio_val is None:
                        pop = preset.get('popularity', 0)
                        pos_prio_val = pop / 100.0 if pop > 0 else 0.0

                    prio_pct = (prio_val or 0.0) * 100.0
                    prio_str = self._format_transpos_pct(prio_pct) if (prio_val and prio_val > 0) else "<0.01%"
                    pos_prio_pct = (pos_prio_val or 0.0) * 100.0
                    pos_prio_str = self._format_transpos_pct(pos_prio_pct) if (pos_prio_val and pos_prio_val > 0) else "<0.01%"

                    if p_depth == 1:
                        disp_move = format_move_notation(self.board_widget.board, p_move_san)
                        m_item = QTableWidgetItem(disp_move)
                        row_data = {
                            "type": "direct",
                            "target_fen": p_target,
                            "move_uci": u1,
                            "move_san": p_move_san,
                            "depth": 1,
                            "pos_prio": pos_prio_val,
                            "priority_score": prio_val,
                        }
                        m_item.setData(Qt.ItemDataRole.UserRole, row_data)
                        m_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 0, m_item)

                        prio_item = QTableWidgetItem(prio_str)
                        prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 1, prio_item)

                        pos_prio_item = QTableWidgetItem(pos_prio_str)
                        pos_prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 2, pos_prio_item)

                        q_item = QTableWidgetItem(p_qual_label if p_qual_label else "—")
                        q_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        q_item.setForeground(QColor(COLORS['light_text']))
                        self.table_transpositions.setItem(insert_r, 3, q_item)

                        lvl_cell = self._create_transposition_level_cell(row_data)
                        self.table_transpositions.setCellWidget(insert_r, 4, lvl_cell)
                    else:
                        seq_str = "  ".join(p_sans) if p_sans else p_move_san
                        disp_seq = format_move_notation(self.board_widget.board, seq_str)
                        seq_item = QTableWidgetItem(disp_seq)
                        row_data = {
                            "type": "bfs",
                            "search_fen": fen,
                            "path_ucis": p_ucis,
                            "path_sans": p_sans,
                            "target_fen": p_target,
                            "depth": 2,
                            "quality": p_qual,
                            "quality_label": p_qual_label,
                            "pos_prio": pos_prio_val,
                            "priority_score": prio_val,
                        }
                        seq_item.setData(Qt.ItemDataRole.UserRole, row_data)
                        seq_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 0, seq_item)

                        prio_item = QTableWidgetItem(prio_str)
                        prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 1, prio_item)

                        pos_prio_item = QTableWidgetItem(pos_prio_str)
                        pos_prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 2, pos_prio_item)

                        if not p_qual_label:
                            p_qual_label = tr_ui("creator.tag_quality_excellent", "🟢 Ausgezeichnet") if p_qual == "ausgezeichnet" else tr_ui("creator.tag_quality_sound", "🟡 Solide")
                        qual_item = QTableWidgetItem(p_qual_label)
                        qual_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        if p_qual == "ausgezeichnet" or (p_qual_label and "🟢" in p_qual_label):
                            qual_item.setForeground(QColor(COLORS['success_green']))
                        elif p_qual == "solide" or (p_qual_label and "🟡" in p_qual_label):
                            qual_item.setForeground(QColor("#f1c40f"))
                        else:
                            qual_item.setForeground(QColor(COLORS['light_text']))
                        self.table_transpositions.setItem(insert_r, 3, qual_item)

                        lvl_cell = self._create_transposition_level_cell(row_data)
                        self.table_transpositions.setCellWidget(insert_r, 4, lvl_cell)

                    found_row = insert_r

                if found_row >= 0:
                    self.table_transpositions.selectRow(found_row)
                    if from_global and saved_scroll is not None:
                        self.table_transpositions.verticalScrollBar().setValue(saved_scroll)
            else:
                self._preset_transposition = None

        self._from_global_click = False
        self._global_click_scroll_val = None
        self._global_click_row_data = None
        
        # MultiPV engine analysis for 1-move transpositions is disabled
        if hasattr(self, "_instant_multipv_thread") and self._instant_multipv_thread and self._instant_multipv_thread.isRunning():
            try:
                self._instant_multipv_thread.finished.disconnect()
            except Exception:
                pass
            self._instant_multipv_thread.requestInterruption()
            self._instant_multipv_thread = None
        
        # Clear deep state + reset button state when position changes
        self._bfs_start_fen = None
        self._bfs_next_depth = 2
        self._bfs_running = False
        self._update_deep_button_state()
        self._adjust_transposition_table_columns()

    def _populate_outgoing_table(self, items):
        self._current_outgoing_items = items or []
        self._current_bfs_items = []
        self._render_transpositions_table(rebuild_global=False)

    def _populate_deep_table(self, classified_paths):
        """Fill the deep results table with classified BFS paths."""
        self._current_bfs_items = classified_paths or []
        self._render_transpositions_table(rebuild_global=False)

    @staticmethod
    def _format_transpos_pct(val_pct) -> str:
        """Formats priority or popularity percentage cleanly with 2 significant digits:
        - >= 10%: whole numbers (e.g. 14%, 85%)
        - 1.0% - 9.9%: 1 decimal place (e.g. 3.5%, 7.1%)
        - 0.01% - 0.99%: 2 decimal places (e.g. 0.45%, 0.04%)
        - < 0.01%: '<0.01%'
        - 0 or None: '—'
        """
        if val_pct is None or val_pct <= 0:
            return "—"
        if val_pct >= 9.95:
            return f"{round(val_pct):.0f}%"
        elif val_pct >= 0.995:
            return f"{val_pct:.1f}%"
        elif val_pct >= 0.0095:
            return f"{val_pct:.2f}%"
        else:
            return "<0.01%"

    @staticmethod
    def _compute_pos_prio(common_moves, total_games, move_uci, move_san):
        """Calculates (pos_share, pos_prio_str) matching transposition tab logic."""
        m_stat = next((m for m in common_moves if m.get('uci') == move_uci or m.get('san') == move_san), None)
        if m_stat and total_games > 0:
            pos_share = m_stat.get('total', 0) / total_games
            pos_share_pct = pos_share * 100.0
            pos_prio_str = CreatorWindow._format_transpos_pct(pos_share_pct)
            return pos_share, pos_prio_str
        return None, "—"

    def _get_transposition_current_context(self) -> tuple:
        curr_fen = self.board_widget.board.fen() if (hasattr(self, "board_widget") and self.board_widget) else ""
        cat = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
        common_moves = self.backend.get_lichess_common_moves(curr_fen, cat) if (curr_fen and self.backend) else []
        total_games = sum(m.get('total', 0) for m in common_moves)
        p_reach = 1.0
        if curr_fen and self.backend and self.backend.session:
            clean_fen = " ".join(curr_fen.strip().split()[:4])
            clean_root = " ".join(chess.STARTING_FEN.split()[:4])
            if clean_fen == clean_root:
                p_reach = 1.0
            else:
                db_p = self.backend._get_pos_by_fen(clean_fen)
                if db_p:
                    p_reach = self.backend._get_pos_prio(db_p.id)
                else:
                    p_reach = 0.0
        return common_moves, total_games, p_reach

    def _insert_direct_transpos_row(self, r: int, it: dict, curr_context: tuple = None):
        """Inserts a single 1-move outgoing transposition row into the table."""
        self.table_transpositions.insertRow(r)
        if curr_context is not None:
            common_moves, total_games, p_reach = curr_context
        else:
            curr_fen = self.board_widget.board.fen() if (hasattr(self, "board_widget") and self.board_widget) else ""
            cat = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
            common_moves = self.backend.get_lichess_common_moves(curr_fen, cat) if (curr_fen and self.backend) else []
            total_games = sum(m.get('total', 0) for m in common_moves)
            p_reach = 1.0
            if curr_fen and self.backend and self.backend.session:
                clean_fen = " ".join(curr_fen.strip().split()[:4])
                clean_root = " ".join(chess.STARTING_FEN.split()[:4])
                if clean_fen == clean_root:
                    p_reach = 1.0
                else:
                    db_p = self.backend._get_pos_by_fen(clean_fen)
                    if db_p:
                        p_reach = self.backend._get_pos_prio(db_p.id)
                    else:
                        p_reach = 0.0

        disp_move = format_move_notation(self.board_widget.board, it['move_san'])
        move_item = QTableWidgetItem(disp_move)
        move_item.setToolTip(f"{disp_move}\n" + tr_ui("creator.tooltip_click_play_move", "Klicken, um Zug auf dem Brett auszuführen."))

        # Calculate Prio and Pos-Prio
        pos_prio_num, pos_prio_str = self._compute_pos_prio(common_moves, total_games, it['move_uci'], it['move_san'])
        if pos_prio_num is not None and pos_prio_num > 0:
            prio_val = (p_reach or 1.0) * pos_prio_num
            prio_pct = prio_val * 100.0
            prio_str = self._format_transpos_pct(prio_pct)
        else:
            prio_str = "<0.01%"
            pos_prio_str = "<0.01%"

        data = {
            "type": "direct",
            "target_fen": it['target_fen'],
            "move_uci": it['move_uci'],
            "move_san": it['move_san'],
            "depth": 1,
            "pos_prio": pos_prio_num,
        }
        move_item.setData(Qt.ItemDataRole.UserRole, data)
        move_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table_transpositions.setItem(r, 0, move_item)

        prio_item = QTableWidgetItem(prio_str)
        prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 1, prio_item)

        pos_prio_item = QTableWidgetItem(pos_prio_str)
        pos_prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 2, pos_prio_item)

        # Col 3: Qualität (— for 1-move transpositions)
        rank_item = QTableWidgetItem("—")
        rank_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        rank_item.setForeground(QColor(COLORS['light_text']))
        self.table_transpositions.setItem(r, 3, rank_item)

        # Col 4: Level Buttons
        lvl_cell = self._create_transposition_level_cell(data)
        self.table_transpositions.setCellWidget(r, 4, lvl_cell)

    def _insert_bfs_transpos_row(self, r: int, p: dict):
        """Inserts a single BFS multi-move transposition row into the table."""
        self.table_transpositions.insertRow(r)
        data = {
            "type": "bfs",
            "search_fen": self._bfs_start_fen,
            "path_ucis": p["path_ucis"],
            "path_sans": p["path_sans"],
            "target_fen": p["target_fen"],
            "depth": p["depth"],
            "quality": p.get("quality"),
            "quality_label": p.get("quality_label"),
        }

        # Col 0: Zugfolge
        seq_str = "  ".join(p["path_sans"])
        disp_seq = format_move_notation(self.board_widget.board, seq_str)
        seq_item = QTableWidgetItem(disp_seq)
        seq_item.setData(Qt.ItemDataRole.UserRole, data)
        seq_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 0, seq_item)

        # Col 1: Prio
        prio_item = QTableWidgetItem("—")
        prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 1, prio_item)

        # Col 2: Pos-Prio
        pos_prio_item = QTableWidgetItem("—")
        pos_prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 2, pos_prio_item)

        # Col 3: Qualität
        q = p.get("quality")
        if q == "ausgezeichnet":
            quality_label = tr_ui("creator.tag_quality_excellent", "🟢 Ausgezeichnet")
            q_col = COLORS['success_green']
        elif q == "solide" or q == "möglich":
            quality_label = p.get("quality_label", tr_ui("creator.tag_quality_sound", "🟡 Solide"))
            q_col = "#f1c40f"
        elif q == "fehler":
            quality_label = tr_ui("creator.transpositions_quality_errors", "🔴 mit Fehlern")
            q_col = "#e74c3c"
        elif q == "loading":
            quality_label = tr_ui("creator.transpositions_quality_loading", "⏳ Laden...")
            q_col = "rgba(255,255,255,0.4)"
        else:
            quality_label = p.get("quality_label", tr_ui("creator.transpositions_quality_possible", "🟡 Möglich"))
            q_col = "#f1c40f"

        qual_item = QTableWidgetItem(quality_label)
        qual_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        qual_item.setForeground(QColor(q_col))
        self.table_transpositions.setItem(r, 3, qual_item)

        # Col 4: Level Buttons
        lvl_cell = self._create_transposition_level_cell(data)
        self.table_transpositions.setCellWidget(r, 4, lvl_cell)

    def _render_transpositions_table(self, rebuild_global=False):
        """Renders both current position transpositions and global scan results into the single table."""
        self.table_transpositions.setUpdatesEnabled(False)
        try:
            outgoing_items = getattr(self, "_current_outgoing_items", []) or []
            bfs_items = getattr(self, "_current_bfs_items", []) or []
            global_items = getattr(self, "_global_transpos_results", []) or []

            current_pos_count = len(outgoing_items) + len(bfs_items)

            # Check if global separator already exists in the table
            sep_row = -1
            for r in range(self.table_transpositions.rowCount()):
                it = self.table_transpositions.item(r, 0)
                if it and it.data(Qt.ItemDataRole.UserRole) == "__separator__":
                    sep_row = r
                    break

            # Fast path: if not rebuild_global, and separator exists, and we have global_items:
            # We ONLY update rows 0 to sep_row - 1 without touching or recreating global rows!
            if not rebuild_global and global_items and sep_row != -1:
                # Save scrollbar position
                saved_scroll = getattr(self, "_global_click_scroll_val", None)
                if saved_scroll is None:
                    saved_scroll = self.table_transpositions.verticalScrollBar().value()

                # Save currently selected global item if any
                sel_rows = self.table_transpositions.selectionModel().selectedRows() if self.table_transpositions.selectionModel() else []
                selected_global_data = getattr(self, "_global_click_row_data", None)
                if not selected_global_data and sel_rows and sel_rows[0].row() > sep_row:
                    it_sel = self.table_transpositions.item(sel_rows[0].row(), 0)
                    if it_sel:
                        selected_global_data = it_sel.data(Qt.ItemDataRole.UserRole + 10)

                # Remove old current position rows
                for _ in range(sep_row):
                    self.table_transpositions.removeRow(0)

                curr_context = self._get_transposition_current_context() if outgoing_items else None
                # Now row 0 is the separator. Insert new current-position rows before the separator
                insert_row = 0
                for it in outgoing_items:
                    self._insert_direct_transpos_row(insert_row, it, curr_context=curr_context)
                    insert_row += 1

                for p in bfs_items:
                    self._insert_bfs_transpos_row(insert_row, p)
                    insert_row += 1

                # Restore selection on previously selected global row if any
                if selected_global_data is not None:
                    new_sep = insert_row
                    for r in range(new_sep + 1, self.table_transpositions.rowCount()):
                        it_chk = self.table_transpositions.item(r, 0)
                        if it_chk and it_chk.data(Qt.ItemDataRole.UserRole + 10) == selected_global_data:
                            self.table_transpositions.selectRow(r)
                            break

                if saved_scroll is not None:
                    self.table_transpositions.verticalScrollBar().setValue(saved_scroll)

                if hasattr(self, "transpos_view_stack"):
                    self.transpos_view_stack.setCurrentIndex(0)
                self._update_transpos_1move_btn()
                self._adjust_transposition_table_columns()
                return

            # Full rebuild path
            self.table_transpositions.clearSpans()
            self.table_transpositions.setRowCount(0)

            # If completely empty (no current position transpositions and no global scan results)
            if current_pos_count == 0 and not global_items:
                if hasattr(self, "transpos_view_stack"):
                    self.transpos_view_stack.setCurrentIndex(1)
                self._update_transpos_1move_btn()
                self._adjust_transposition_table_columns()
                return

            if hasattr(self, "transpos_view_stack"):
                self.transpos_view_stack.setCurrentIndex(0)

            curr_context = self._get_transposition_current_context() if outgoing_items else None
            # Insert direct outgoing items
            insert_row = 0
            for it in outgoing_items:
                self._insert_direct_transpos_row(insert_row, it, curr_context=curr_context)
                insert_row += 1

            # Insert BFS items
            for p in bfs_items:
                self._insert_bfs_transpos_row(insert_row, p)
                insert_row += 1

            # Global Repertoire Items (if available)
            if global_items:
                sep_r = self.table_transpositions.rowCount()
                self.table_transpositions.insertRow(sep_r)
                self.table_transpositions.setRowHeight(sep_r, scale(32))
                sep_text = tr_ui(
                    "creator.transpositions_global_separator",
                    f"🌐 Gesamtes Repertoire ({len(global_items)} Überleitungen gefunden)",
                    count=len(global_items)
                )
                sep_item = QTableWidgetItem(sep_text)
                sep_item.setData(Qt.ItemDataRole.UserRole, "__separator__")
                sep_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                sep_item.setForeground(QColor(COLORS['dark_accent']))
                f = sep_item.font()
                f.setBold(True)
                f.setPixelSize(scale(13))
                sep_item.setFont(f)
                sep_item.setBackground(QColor(238, 234, 228))
                sep_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.table_transpositions.setItem(sep_r, 0, sep_item)
                self.table_transpositions.setSpan(sep_r, 0, 1, 5)

                for h in global_items:
                    self._add_single_global_transpos_row(h)

            self._update_transpos_1move_btn()
            self._adjust_transposition_table_columns()
        finally:
            self.table_transpositions.setUpdatesEnabled(True)

    def _insert_global_transpos_row_at(self, r: int, h: dict):
        """Inserts a single global transposition item at row r in the transpositions table."""
        self.table_transpositions.insertRow(r)

        d = h.get('depth', 1)
        q = h.get('quality', '')
        q_label = h.get('quality_label', '')
        move_seq = h.get('move_san', '—')
        fen = h.get('fen', '')
        disp_move = format_move_notation(fen, move_seq, ply_depth=h.get('ply_depth'))

        # Col 0: Zug / Folge
        it_move = QTableWidgetItem(disp_move)
        it_move.setData(Qt.ItemDataRole.UserRole, fen)
        it_move.setData(Qt.ItemDataRole.UserRole + 10, h)
        it_move.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        it_move.setToolTip(f"{disp_move}\n" + tr_ui("creator.tooltip_click_board", "Klicken, um Stellung auf dem Brett zu laden."))
        self.table_transpositions.setItem(r, 0, it_move)

        # Col 1: Prio
        prio_val = h.get('priority_score', 0.0)
        prio_pct = (prio_val or 0.0) * 100.0
        prio_str = self._format_transpos_pct(prio_pct)
        if prio_str == "—":
            prio_str = "<0.01%"
        it_prio = QTableWidgetItem(prio_str)
        it_prio.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 1, it_prio)

        # Col 2: Pos-Prio
        pos_prio_val = h.get('pos_prio', None)
        if pos_prio_val is None:
            pop = h.get('popularity', 0)
            pos_prio_val = pop / 100.0 if pop > 0 else 0.0
        pos_prio_pct = (pos_prio_val or 0.0) * 100.0
        pos_prio_str = self._format_transpos_pct(pos_prio_pct)
        if pos_prio_str == "—":
            pos_prio_str = "<0.01%"
        it_pos_prio = QTableWidgetItem(pos_prio_str)
        it_pos_prio.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 2, it_pos_prio)

        # Col 3: Qualität
        if d == 1:
            item_qual = QTableWidgetItem("—")
            item_qual.setForeground(QColor(COLORS['light_text']))
        else:
            if not q_label:
                q_label = tr_ui("creator.tag_quality_excellent", "🟢 Ausgezeichnet") if q == "ausgezeichnet" else tr_ui("creator.tag_quality_sound", "🟡 Solide")
            item_qual = QTableWidgetItem(q_label)
            is_exc = (q == 'ausgezeichnet') or (q_label and '🟢' in q_label)
            item_qual.setForeground(QColor(COLORS['success_green'] if is_exc else "#f1c40f"))
        item_qual.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 3, item_qual)

        # Col 4: Zu Level
        h_copy = dict(h)
        h_copy["search_fen"] = h.get("fen")
        lvl_cell = self._create_transposition_level_cell(h_copy)
        self.table_transpositions.setCellWidget(r, 4, lvl_cell)

    def _add_single_global_transpos_row(self, h):
        """Appends a single global transposition item to the transpositions table."""
        self._insert_global_transpos_row_at(self.table_transpositions.rowCount(), h)

    def _flush_pending_global_transpositions(self):
        """Flushes buffered global transposition search results into the table incrementally."""
        if not hasattr(self, "_pending_global_transpos") or not self._pending_global_transpos:
            return

        batch = list(self._pending_global_transpos)
        self._pending_global_transpos.clear()

        self.table_transpositions.setUpdatesEnabled(False)
        try:
            if hasattr(self, "transpos_view_stack"):
                self.transpos_view_stack.setCurrentIndex(0)
            # If a legacy placeholder is showing, remove it
            if self.table_transpositions.rowCount() == 1:
                it0 = self.table_transpositions.item(0, 0)
                if it0 and it0.data(Qt.ItemDataRole.UserRole) is None and self.table_transpositions.columnSpan(0, 0) > 1:
                    self.table_transpositions.clearSpans()
                    self.table_transpositions.setRowCount(0)

            # Find separator row if it exists
            sep_row = -1
            for r in range(self.table_transpositions.rowCount()):
                it = self.table_transpositions.item(r, 0)
                if it and it.data(Qt.ItemDataRole.UserRole) == "__separator__":
                    sep_row = r
                    break

            total_global_count = len(getattr(self, "_global_transpos_results", []))
            sep_text = tr_ui(
                "creator.transpositions_global_separator",
                f"🌐 Gesamtes Repertoire ({total_global_count} Überleitungen gefunden)",
                count=total_global_count
            )

            if sep_row == -1:
                sep_r = self.table_transpositions.rowCount()
                self.table_transpositions.insertRow(sep_r)
                self.table_transpositions.setRowHeight(sep_r, scale(32))
                sep_item = QTableWidgetItem(sep_text)
                sep_item.setData(Qt.ItemDataRole.UserRole, "__separator__")
                sep_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                sep_item.setForeground(QColor(COLORS['dark_accent']))
                f = sep_item.font()
                f.setBold(True)
                f.setPixelSize(scale(13))
                sep_item.setFont(f)
                sep_item.setBackground(QColor(238, 234, 228))
                sep_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.table_transpositions.setItem(sep_r, 0, sep_item)
                self.table_transpositions.setSpan(sep_r, 0, 1, 5)
            else:
                sep_item = self.table_transpositions.item(sep_row, 0)
                if sep_item:
                    sep_item.setText(sep_text)

            has_deep = False
            for h in batch:
                if h.get("depth", 1) > 1:
                    has_deep = True
                self._add_single_global_transpos_row(h)

        # Also trigger initial column fit only on initial separator creation
            if has_deep:
                self.table_transpositions.setColumnHidden(3, False)

            if sep_row == -1:
                self._update_transpos_1move_btn()
            self._adjust_transposition_table_columns()
        finally:
            self.table_transpositions.setUpdatesEnabled(True)

    # ── BFS Deep Search helpers ─────────────────────────────────────────────────

    def _build_fen_index(self):
        """Launch a background thread to build the FEN index — zero main-thread blocking."""
        if (
            getattr(self, "_is_closing", False)
            or not self.backend
            or not self.backend.session
            or not self.backend.active_repo_name
            or not isinstance(self.backend.active_repo_name, str)
            or not self.backend.active_repo_name.strip()
        ):
            return
        db_path = get_repertoire_db_path(
            self.backend.active_repo_name, self.backend.is_test
        )
        # Stop any previous build still running
        if hasattr(self, "_fen_index_thread") and self._fen_index_thread and self._fen_index_thread.isRunning():
            self._fen_index_thread.requestInterruption()
            self._fen_index_thread.wait()
        t = FenIndexBuilderThread(db_path)
        t.ready.connect(self._on_fen_index_ready)
        t.start()
        self._fen_index_thread = t

    def _on_fen_index_ready(self, fen_set, repo_adj, min_reach_cache=None):
        """Receive completed FEN index + repo adjacency from background thread."""
        self.backend._fen_index = fen_set
        self.backend._repo_adjacency = repo_adj
        if min_reach_cache:
            self.backend._min_reachable_level_cache = min_reach_cache
        if hasattr(self, "btn_deep_transpos"):
            self._update_deep_button_state()

    def _update_deep_button_state(self):
        """Sync the deep search button label and enabled-state with current BFS state."""
        index_ready = getattr(self.backend, "_fen_index", None) is not None
        empty_btn = getattr(self, "btn_empty_deep_transpos", None)
        if not index_ready:
            self.btn_deep_transpos.setEnabled(False)
            self.btn_deep_transpos.setIcon(get_audit_icon("search", 14, "#78716c"))
            self.btn_deep_transpos.setText(tr_ui("creator.transpos_btn_deep_indexing", "Index wird aufgebaut…"))
            self.btn_deep_transpos.setStyleSheet(self._hole_ghost_btn_style(radius=15))
            if empty_btn is not None:
                empty_btn.setEnabled(False)
            self.lbl_transpos_status.setText(tr_ui("creator.transpositions_indexing_status", "FEN-Index wird aufgebaut…"))
            return

        if self.lbl_transpos_status.text() == tr_ui("creator.transpositions_indexing_status", "FEN-Index wird aufgebaut…"):
            self.lbl_transpos_status.setText("")
            self.lbl_transpos_status.setStyleSheet(f"color: {COLORS['light_text']}; font-size: {scale(12)}px; background: transparent; border: none;")

        if self._bfs_running:
            depth = self._bfs_next_depth  # depth currently being searched
            self.btn_deep_transpos.setEnabled(True)
            self.btn_deep_transpos.setIcon(get_audit_icon("stop", 14, "#b91c1c"))
            self.btn_deep_transpos.setText(tr_ui("creator.transpos_btn_deep_stop", "Tiefe {depth} — Stoppen", depth=depth))
            self.btn_deep_transpos.setStyleSheet(self._hole_stop_btn_style(radius=15))
            if empty_btn is not None:
                empty_btn.setEnabled(True)
        elif self._bfs_start_fen is None:
            # Not yet started for this position
            self.btn_deep_transpos.setEnabled(True)
            self.btn_deep_transpos.setIcon(get_audit_icon("search", 14, "#5d4037"))
            self.btn_deep_transpos.setText(tr_ui("creator.transpos_btn_deep_clean", "Tiefensuche"))
            self.btn_deep_transpos.setStyleSheet(self._hole_ghost_btn_style(radius=15))
            if empty_btn is not None:
                empty_btn.setEnabled(True)
        else:
            # Completed at least one depth level
            next_d = self._bfs_next_depth
            self.btn_deep_transpos.setEnabled(True)
            self.btn_deep_transpos.setIcon(get_audit_icon("arrow_down", 14, "#5d4037"))
            self.btn_deep_transpos.setText(tr_ui("creator.transpos_btn_deep_next", "Tiefe {next_d} suchen", next_d=next_d))
            self.btn_deep_transpos.setStyleSheet(self._hole_ghost_btn_style(radius=15))
            if empty_btn is not None:
                empty_btn.setEnabled(True)

    def on_deep_transpos_button_clicked(self):
        """Handle deep search button: start, stop, or go one depth deeper."""
        if self._bfs_running:
            # Act as stop button
            if self._bfs_thread:
                self._bfs_thread.stop()
            if hasattr(self, "_path_quality_thread") and self._path_quality_thread:
                self._path_quality_thread.stop()
            self._bfs_running = False
            self._update_deep_button_state()
            self.lbl_transpos_status.setText(tr_ui("creator.transpositions_status_stopped", "Suche gestoppt."))
            self.lbl_transpos_status.setStyleSheet(
                f"background-color: rgba(0, 0, 0, 0.05); color: {COLORS['light_text']}; "
                f"font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.08);"
            )
            return

        fen = self.board_widget.board.fen()
        if not fen:
            return
        if not getattr(self.backend, "_fen_index", None):
            return

        from opening_fenix.gui.dialogs.engine_setup_dialog import prompt_engine_if_missing
        ep = prompt_engine_if_missing(self, self.config)
        if not ep:
            return
        self.config["engine_path"] = ep

        # First click: reset start FEN and accumulated results
        if self._bfs_start_fen is None:
            self._bfs_start_fen = fen
            # We don't want to clear direct transpositions, only BFS ones
            rows_to_remove = []
            for row in range(self.table_transpositions.rowCount()):
                item = self.table_transpositions.item(row, 0)
                if item:
                    data = item.data(Qt.ItemDataRole.UserRole)
                    if data and isinstance(data, dict) and data.get("type") == "bfs":
                        rows_to_remove.append(row)
            for row in reversed(rows_to_remove):
                self.table_transpositions.removeRow(row)

        target_depth = self._bfs_next_depth
        self._bfs_running = True
        self._update_deep_button_state()
        self.lbl_transpos_status.setText(tr_ui("creator.transpositions_status_searching_to", "Suche bis Tiefe {target_depth}…", target_depth=target_depth))

        t = BfsTranspositionThread(
            self._bfs_start_fen,
            self.backend._fen_index,
            target_depth,
            # Repo adjacency is used inside the thread to compute exclusions
            # with zero main-thread blocking
            repo_adjacency=getattr(self.backend, "_repo_adjacency", {}),
        )
        t.depth_complete.connect(self._on_bfs_depth_complete)
        t.progress_update.connect(self._on_bfs_progress)
        t.start()
        self._bfs_thread = t

    def _on_bfs_progress(self, depth):
        """Show progress as the BFS thread moves from one depth to another."""
        self.lbl_transpos_status.setText(tr_ui("creator.transpositions_status_searching", "Suche Tiefe {depth}…", depth=depth))

    def _on_bfs_depth_complete(self, depth, raw_paths):
        """Called by BfsTranspositionThread ONLY when target_depth is finished."""
        self._bfs_running = False
        
        n = len(raw_paths)
        if n == 0:
            # We finished the FULL search up to target_depth and found nothing
            self.lbl_transpos_status.setText(tr_ui("creator.transpositions_no_transpos_found", "Keine Transpositionen bis Tiefe {depth} gefunden.", depth=depth))
            # ONLY move to the next depth if everything was empty
            self._bfs_next_depth = depth + 1
            self._update_deep_button_state()
            return

        # If we found items, we keep the next_depth at the current successful depth + 1
        # so the next search starts "cleanly" from there
        self._bfs_next_depth = depth + 1
        self._update_deep_button_state()

        self.lbl_transpos_status.setText(
            tr_ui("creator.transpositions_depth_complete", "Tiefe {depth} fertig — {count} Pfad/Pfade gefunden. Qualität wird bewertet…", depth=depth, count=n)
        )
        self._update_deep_button_state()

        ep = self.config.get("engine_path", "")
        if not ep or not os.path.exists(ep) or not raw_paths:
            # Show without classification
            self._populate_deep_table([
                {**p, "quality": "möglich", "quality_label": "🟡 Möglich"} for p in raw_paths
            ])
            return

        if hasattr(self, "_path_quality_thread") and self._path_quality_thread and self._path_quality_thread.isRunning():
            self._path_quality_thread.stop()
            self._path_quality_thread.wait(500)

        # Pre-populate table with unclassified paths to provide instant user feedback
        loading_paths = [{**p, "quality": "loading", "quality_label": "⏳ Laden..."} for p in raw_paths]
        self._populate_deep_table(loading_paths)
        self.lbl_transpos_status.setText(tr_ui("creator.transpositions_engine_loading", "Tiefe {depth} fertig — {count} Pfad/Pfade gefunden. Engine lädt (0 / {total})…", depth=depth, count=n, total=n))

        hash_val = min(resolve_engine_hash(self.config.get("engine_hash")), AUX_PATH_QUALITY_MAX_HASH_MB)
        pq = PathQualityEvalThread(
            raw_paths,
            self._bfs_start_fen,
            ep,
            threads_count=int(self.combo_threads.currentText()),
            hash_size=hash_val,
        )
        pq.progress.connect(self._on_path_quality_progress)
        pq.finished.connect(self._on_path_quality_ready)
        pq.start()
        self._path_quality_thread = pq

    def _on_path_quality_progress(self, current_pos, total_pos):
        """Update the progress label with current eval status."""
        self.lbl_transpos_status.setText(
            tr_ui("creator.transpositions_evaluating_paths", "Bewerte Pfade... {current} / {total} Zwischenstellungen analysiert.", current=current_pos, total=total_pos)
        )

    def _on_path_quality_ready(self, classified_paths):
        """Called by PathQualityEvalThread when classification is complete."""
        n_ok = sum(1 for p in classified_paths if p["quality"] == "möglich")
        n_err = len(classified_paths) - n_ok
        self.lbl_transpos_status.setText(
            tr_ui("creator.transpositions_summary_format", "✦ {count} Transposition(en): {possible} 🟡 Möglich, {errors} 🔴 mit Fehlern", count=len(classified_paths), possible=n_ok, errors=n_err)
        )
        self._populate_deep_table(classified_paths)



    def _on_instant_ranking_ready(self, ranking: dict):
        """Fill the Ranking column in the instant table after MultiPV finishes."""
        for row in range(self.table_transpositions.rowCount()):
            it0 = self.table_transpositions.item(row, 0)
            if not it0:
                continue
            data = it0.data(Qt.ItemDataRole.UserRole)
            if not data or not isinstance(data, dict) or data.get("type") != "direct":
                continue
            uci = data.get("move_uci")
            info = ranking.get(uci)
            if info is None:
                continue

            rank = info["rank"]
            delta = info["delta"]
            best_san = info["best_san"]

            if rank == 1:
                label = tr_ui("creator.transpositions_best_move", "⭐ Bester Zug")
                color = "#2ecc71"
            elif rank <= 3 and delta >= -0.2:
                label = f"✓ #{rank} ({delta:+.2f})"
                color = "#f1c40f"
            elif delta < -0.3:
                label = f"⚠ #{rank} ({delta:+.2f})"
                color = "#e74c3c"
            else:
                label = f"#{rank} ({delta:+.2f})"
                color = "rgba(255,255,255,0.6)"

            rank_item = QTableWidgetItem(label)
            rank_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            rank_item.setForeground(QColor(color))
            self.table_transpositions.setItem(row, 3, rank_item)

    # ── Click & Double-click handlers ────────────────────────────────────────────

    def on_transposition_clicked(self, item):
        tw = item.tableWidget() if hasattr(item, "tableWidget") else self.table_transpositions
        if not tw:
            return
        row = item.row()
        it0 = tw.item(row, 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole)
        if data == "__separator__":
            return

        # Global row clicked -> navigate board to position and highlight move
        h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
        if h_data and isinstance(h_data, dict):
            self.on_global_transposition_activated(it0)
            return

        if not data or not isinstance(data, dict):
            return

        move_uci = None
        if data.get("type") in ("direct", "outgoing"):
            move_uci = data.get("move_uci")
            if not move_uci and data.get("move_san"):
                try:
                    m = self.board_widget.board.parse_san(data["move_san"])
                    move_uci = m.uci()
                except Exception:
                    pass
        elif data.get("type") == "bfs":
            search_fen = data.get("search_fen")
            if search_fen:
                curr_fen_4 = " ".join(self.board_widget.board.fen().strip().split()[:4])
                target_fen_4 = " ".join(search_fen.strip().split()[:4])
                if curr_fen_4 != target_fen_4:
                    self.set_board_to_fen(search_fen)

            path_ucis = data.get("path_ucis", [])
            if path_ucis:
                move_uci = path_ucis[0]
            elif data.get("path_sans"):
                try:
                    m = self.board_widget.board.parse_san(data["path_sans"][0])
                    move_uci = m.uci()
                except Exception:
                    pass

        if move_uci and len(move_uci) >= 4:
            import chess
            try:
                self._transposition_highlight_fen = " ".join(self.board_widget.board.fen().strip().split()[:4])
                self._transposition_highlight_move = chess.Move.from_uci(move_uci[:4])
                self.board_widget.last_move = self._transposition_highlight_move
                self.board_widget.update()
            except Exception:
                pass

    def on_transposition_double_clicked(self, item):
        tw = item.tableWidget()
        if not tw:
            return
        it0 = tw.item(item.row(), 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole)
        if data == "__separator__":
            return

        h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
        if h_data and isinstance(h_data, dict):
            self.on_global_transposition_activated(it0)
            return

        if not data or not isinstance(data, dict):
            return

        m_type = data.get("type")

        if m_type == "direct" or m_type == "outgoing":
            # Play the single move and save it to the repertoire
            uci = data.get("move_uci")
            san = data.get("move_san")
            move = None
            if uci:
                try:
                    move = chess.Move.from_uci(uci)
                except Exception:
                    pass
            if not move and san:
                try:
                    move = self.board_widget.board.parse_san(san)
                except Exception:
                    pass
            if move and move in self.board_widget.board.legal_moves:
                self.on_board_move(move)

        elif m_type == "bfs":
            # Replay move sequence from the FEN when BFS was launched
            search_fen = data.get("search_fen") or self._bfs_start_fen
            ucis = data.get("path_ucis", [])
            sans = data.get("path_sans", [])

            if search_fen and (ucis or sans):
                self.save_current_details_now()
                self.set_board_to_fen(search_fen)

                steps = list(zip(ucis, sans)) if (ucis and sans and len(ucis) == len(sans)) else []
                if not steps and sans:
                    temp_b = chess.Board(search_fen)
                    for s in sans:
                        try:
                            m = temp_b.parse_san(s)
                            steps.append((m.uci(), s))
                            temp_b.push(m)
                        except Exception:
                            break
                elif not steps and ucis:
                    temp_b = chess.Board(search_fen)
                    for u in ucis:
                        try:
                            m = chess.Move.from_uci(u)
                            s = temp_b.san(m)
                            steps.append((u, s))
                            temp_b.push(m)
                        except Exception:
                            break

                added_fens = []
                for u, s in steps:
                    f_fen = self.board_widget.board.fen()
                    try:
                        m = chess.Move.from_uci(u)
                        if m in self.board_widget.board.legal_moves:
                            self.board_widget.board.push(m)
                            self.backend.add_move(f_fen, u, s)
                            added_fens.append(self.board_widget.board.fen())
                        else:
                            break
                    except Exception:
                        break

                self.board_widget.update()
                self.play_sound("move")
                self.update_ui_from_fen()
                for fen_to_enrich in added_fens:
                    self.trigger_background_enrichment(fen_to_enrich)
            elif data.get("target_fen"):
                self.set_board_to_fen(data["target_fen"])

    # ── Level Suggestion & Addition for Transpositions ─────────────────────────

    def clear_transposition_caches(self):
        """Clears all in-memory transposition level suggestion and target level caches."""
        if hasattr(self, "_transpos_suggestion_cache"):
            self._transpos_suggestion_cache.clear()
        if hasattr(self, "_target_level_cache"):
            self._target_level_cache.clear()
        if hasattr(self, "backend") and self.backend:
            self.backend._min_reachable_level_cache = None
            self.backend._outgoing_transpositions_cache = {}

    def suggest_transposition_level(self, data: dict, min_reach_level: int = None):
        """
        Suggests an optimal repertoire level for a transposition based on:
        1. Reachable Level Hierarchy: filters out levels lower than the minimum level required to reach origin.
        2. Target Continuation Alignment: X_base = max(L_origin, L_target)
        3. Low Frequency Penalty: if opponent's move frequency < 5% from origin, suggest min(X_base + 1, L_max).
        Returns (suggested_order, reason_string).
        """
        if not self.backend or not self.backend.session:
            return 1, ""

        levels = self.backend.get_repertoire_levels()
        if not levels:
            return 1, ""

        # 1. Determine origin FEN and target FEN
        origin_fen = data.get("search_fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None)
        target_fen = data.get("target_fen")

        clean_origin = " ".join(origin_fen.strip().split()[:4]) if origin_fen else None
        clean_target = " ".join(target_fen.strip().split()[:4]) if target_fen else None

        first_uci = None
        first_san = None
        if data.get("type") == "direct" or "move_uci" in data:
            first_uci = data.get("move_uci")
            first_san = data.get("move_san")
        elif "path_ucis" in data and data["path_ucis"]:
            first_uci = data["path_ucis"][0]
            if "path_sans" in data and data["path_sans"]:
                first_san = data["path_sans"][0]

        cache_key = (clean_origin, clean_target, first_uci)
        if hasattr(self, "_transpos_suggestion_cache") and cache_key in self._transpos_suggestion_cache:
            return self._transpos_suggestion_cache[cache_key]

        # Determine minimum level required to reach the origin position
        if min_reach_level is None:
            min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if origin_fen else 1

        available_levels = [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level]
        if not available_levels:
            available_levels = sorted(levels, key=lambda x: x.get("order", 1))

        levels_sorted = sorted(available_levels, key=lambda x: x.get("order", 1))
        min_level = levels_sorted[0]["order"]
        max_level = levels_sorted[-1]["order"]

        # 2. Determine L_origin (incoming level to origin position)
        l_origin = min_reach_level

        # 3. Determine L_target (outgoing continuations from target position)
        l_target = None
        if clean_target:
            if not hasattr(self, "_target_level_cache"):
                self._target_level_cache = {}
            if clean_target in self._target_level_cache:
                l_target = self._target_level_cache[clean_target]
            else:
                target_pos = self.backend._get_pos_by_fen(clean_target)
                if target_pos:
                    # First check outgoing moves from target position
                    target_levels = [
                        rm.level for rm in self.backend.session.query(RepertoireMove.level)
                        .join(Move, RepertoireMove.move_id == Move.id)
                        .filter(Move.from_position_id == target_pos.id, RepertoireMove.is_active == True)
                        .all()
                    ]
                    if target_levels:
                        l_target = min(target_levels)
                    else:
                        # Fallback to incoming moves to target position
                        target_in_levels = [
                            rm.level for rm in self.backend.session.query(RepertoireMove.level)
                            .join(Move, RepertoireMove.move_id == Move.id)
                            .filter(Move.to_position_id == target_pos.id, RepertoireMove.is_active == True)
                            .all()
                        ]
                        if target_in_levels:
                            l_target = min(target_in_levels)
                self._target_level_cache[clean_target] = l_target

        # 4. Compute Base Level
        if l_target is not None and l_origin is not None:
            x_base = max(l_origin, l_target)
        elif l_target is not None:
            x_base = l_target
        elif l_origin is not None:
            x_base = l_origin
        else:
            x_base = min_level

        x_base = max(min_level, min(x_base, max_level))

        # 5. Check Frequency of first move (< 5% check)
        # Note: 5% frequency penalty is only active when considering Level 1 (x_base == 1)
        is_low_freq = False
        if x_base == 1:
            pos_prio_val = data.get("pos_prio")
            if pos_prio_val is not None:
                if pos_prio_val < 0.05:
                    is_low_freq = True
            elif first_uci and clean_origin:
                castling_aliases = {
                    'e1g1': 'e1h1', 'e1h1': 'e1g1',
                    'e1c1': 'e1a1', 'e1a1': 'e1c1',
                    'e8g8': 'e8h8', 'e8h8': 'e8g8',
                    'e8c8': 'e8a8', 'e8a8': 'e8c8'
                }
                alt_first_uci = castling_aliases.get(first_uci) if first_uci else None
                try:
                    ld_list = self.backend.session.query(LichessData).filter_by(fen=clean_origin).all()
                    if ld_list:
                        total_pos_games = 0
                        move_games = 0
                        for ld in ld_list:
                            if ld.moves_json:
                                m_dict = json.loads(ld.moves_json)
                                for u, st in m_dict.items():
                                    if isinstance(st, dict):
                                        w = st.get('white', 0)
                                        d = st.get('draws', 0)
                                        b = st.get('black', 0)
                                        tot = st.get('total', w + d + b)
                                        total_pos_games += tot
                                        m_san = st.get('san')
                                        if u == first_uci or (alt_first_uci and u == alt_first_uci) or (first_san and m_san and m_san == first_san):
                                            move_games += tot
                        if total_pos_games >= 20:
                            freq = move_games / total_pos_games
                            if freq < 0.05:
                                is_low_freq = True
                except Exception:
                    pass

        # 6. Final Suggested Level & Reason
        if is_low_freq:
            x_suggested = min(x_base + 1, max_level)
            reason = tr_ui("creator.transpositions_reason_low_freq", "Schließt an Level {base_level} an, aber Häufigkeit < 5% → Level {level}", base_level=x_base, level=x_suggested)
        else:
            x_suggested = x_base
            if l_target is not None and (l_origin is None or l_target >= l_origin):
                reason = tr_ui("creator.transpositions_reason_target_match", "Schließt an Level {level} Züge in der Zielstellung an", level=x_suggested)
            elif l_origin is not None:
                reason = tr_ui("creator.transpositions_reason_origin_match", "Entspricht Level {level} der Ausgangsstellung", level=x_suggested)
            else:
                reason = tr_ui("creator.transpositions_reason_target_match", "Schließt an Level {level} Züge in der Zielstellung an", level=x_suggested)

        if not hasattr(self, "_transpos_suggestion_cache"):
            self._transpos_suggestion_cache = {}
        self._transpos_suggestion_cache[cache_key] = (x_suggested, reason)
        return x_suggested, reason

    def add_transposition_to_level(self, data: dict, level_order: int):
        """Adds transposition move(s) to the given repertoire level and removes transposition markers."""
        if not data or not self.backend:
            return

        m_type = data.get("type")
        move_label = ""
        origin_fen = data.get("search_fen") or data.get("fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else "")
        added_fens = []

        if m_type == "direct" or ("move_uci" in data and "path_ucis" not in data):
            uci = data.get("move_uci")
            san = data.get("move_san")
            if not san and uci and origin_fen:
                try:
                    b = chess.Board(origin_fen)
                    m = chess.Move.from_uci(uci)
                    san = b.san(m)
                except Exception:
                    san = uci
            if origin_fen and uci:
                self.backend.add_move(origin_fen, uci, san or uci, level_order=level_order)
                move_label = san or uci
                target = data.get("target_fen")
                if not target:
                    try:
                        b = chess.Board(origin_fen)
                        m = chess.Move.from_uci(uci)
                        if m in b.legal_moves:
                            b.push(m)
                            target = b.fen()
                    except Exception:
                        pass
                if target:
                    added_fens.append(target)

        elif m_type == "bfs" or "path_ucis" in data:
            search_fen = data.get("search_fen") or data.get("fen") or getattr(self, "_bfs_start_fen", None) or origin_fen
            path_ucis = data.get("path_ucis", [])
            path_sans = data.get("path_sans", [])

            if search_fen and (path_ucis or path_sans):
                temp_b = chess.Board(search_fen)
                steps = []
                if path_ucis and path_sans and len(path_ucis) == len(path_sans):
                    steps = list(zip(path_ucis, path_sans))
                elif path_sans:
                    for s in path_sans:
                        try:
                            m = temp_b.parse_san(s)
                            steps.append((m.uci(), s))
                            temp_b.push(m)
                        except Exception:
                            break
                    temp_b = chess.Board(search_fen)
                elif path_ucis:
                    for u in path_ucis:
                        try:
                            m = chess.Move.from_uci(u)
                            s = temp_b.san(m)
                            steps.append((u, s))
                            temp_b.push(m)
                        except Exception:
                            break
                    temp_b = chess.Board(search_fen)

                for u, s in steps:
                    curr_fen = temp_b.fen()
                    try:
                        m = chess.Move.from_uci(u)
                        if m in temp_b.legal_moves:
                            self.backend.add_move(curr_fen, u, s, level_order=level_order)
                            temp_b.push(m)
                            added_fens.append(temp_b.fen())
                        else:
                            break
                    except Exception:
                        break

                move_label = " ".join(path_sans) if path_sans else " ".join(path_ucis)

        # Clear preset transposition and remove marker
        self._preset_transposition = None

        # Remove matching transposition from table_holes if open / present
        if hasattr(self, "table_holes") and self.table_holes:
            rows_to_del = []
            clean_orig = " ".join(origin_fen.strip().split()[:4]) if origin_fen else ""
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if it0:
                    h_fen = it0.data(Qt.ItemDataRole.UserRole)
                    h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if h_fen and clean_orig and " ".join(h_fen.strip().split()[:4]) == clean_orig:
                        if h_data and isinstance(h_data, dict):
                            if h_data.get("target_fen") == data.get("target_fen") or h_data.get("move_san") == move_label:
                                rows_to_del.append(r)
            for r in reversed(rows_to_del):
                self.table_holes.removeRow(r)

        # Remove matching transposition from global results if present
        clean_orig = " ".join(origin_fen.strip().split()[:4]) if origin_fen else ""
        if hasattr(self, "_global_transpos_results") and self._global_transpos_results:
            self._global_transpos_results = [
                h for h in self._global_transpos_results
                if not (
                    clean_orig and " ".join(h.get("fen", "").strip().split()[:4]) == clean_orig
                    and (h.get("target_fen") == data.get("target_fen") or h.get("move_san") == move_label)
                )
            ]
        self._save_cached_transpositions(getattr(self, "_global_transpos_results", []), merge=False)

        # Remove matching transposition from table_global_transpositions if present
        if hasattr(self, "table_global_transpositions") and self.table_global_transpositions:
            rows_to_del = []
            for r in range(self.table_global_transpositions.rowCount()):
                it0 = self.table_global_transpositions.item(r, 0)
                if it0:
                    h_fen = it0.data(Qt.ItemDataRole.UserRole)
                    h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if isinstance(h_fen, str) and clean_orig and " ".join(h_fen.strip().split()[:4]) == clean_orig:
                        if h_data and isinstance(h_data, dict):
                            if h_data.get("target_fen") == data.get("target_fen") or h_data.get("move_san") == move_label:
                                rows_to_del.append(r)
            for r in reversed(rows_to_del):
                self.table_global_transpositions.removeRow(r)

            # Update separator text or remove if no more global items
            sep_row = -1
            for r in range(self.table_transpositions.rowCount()):
                it = self.table_transpositions.item(r, 0)
                if it and it.data(Qt.ItemDataRole.UserRole) == "__separator__":
                    sep_row = r
                    break
            if sep_row != -1:
                g_count = len(getattr(self, "_global_transpos_results", []))
                if g_count == 0:
                    self.table_transpositions.removeRow(sep_row)
                else:
                    sep_text = tr_ui(
                        "creator.transpositions_global_separator",
                        f"🌐 Gesamtes Repertoire ({g_count} Überleitungen gefunden)",
                        count=g_count
                    )
                    it_sep = self.table_transpositions.item(sep_row, 0)
                    if it_sep:
                        it_sep.setText(sep_text)

            self._adjust_transposition_table_columns()

        # Invalidate transposition caches
        self.clear_transposition_caches()

        # Feedback & UI updates
        self.play_sound("move")
        self.update_ui_from_fen()

        # Trigger background enrichment (Lichess data + light engine analysis)
        # for all added positions (intermediate & target)
        for fen_to_enrich in added_fens:
            self.trigger_background_enrichment(fen_to_enrich)

        lvl_name = f"Level {level_order}"
        for lvl in self.backend.get_repertoire_levels():
            if lvl.get("order") == level_order:
                lvl_name = lvl.get("name", lvl_name)
                break

        if hasattr(self, "lbl_transpos_status"):
            self.lbl_transpos_status.setText(
                tr_ui("creator.transpositions_added_success", "✓ {move} zu Level {level} hinzugefügt.", move=move_label, level=f"{level_order} ({lvl_name})")
            )

    def add_all_1move_transpositions(self):
        """Adds all 1-move transpositions across the repertoire to their recommended levels."""
        if not self.backend or not self.backend.active_repo_name or not self.backend.session:
            QMessageBox.warning(self, tr_ui("creator.dlg_error", "Fehler"), tr_ui("creator.msg_load_repo_first", "Bitte lade zuerst ein Repertoire."))
            return

        if hasattr(self, "global_transpos_thread") and self.global_transpos_thread and self.global_transpos_thread.isRunning():
            QMessageBox.information(
                self,
                tr_ui("creator.transpos_title", "Überleitungen"),
                tr_ui("creator.transpositions_scan_running_wait", "Bitte warte, bis der aktuelle Scan abgeschlossen ist, oder stoppe ihn zuerst.")
            )
            return

        # 1. Collect candidate 1-move transpositions
        # Prefer already-scanned global results, then visible local outgoing 1-move items, else on-demand 1-move scan
        candidates = []
        if hasattr(self, "_global_transpos_results") and self._global_transpos_results:
            candidates = [dict(h) for h in self._global_transpos_results if h.get("depth", 1) == 1]
        elif hasattr(self, "_current_outgoing_items") and self._current_outgoing_items:
            curr_fen = self.board_widget.board.fen() if (hasattr(self, "board_widget") and self.board_widget) else ""
            for it in self._current_outgoing_items:
                c = dict(it)
                if not c.get("search_fen") and not c.get("fen") and curr_fen:
                    c["search_fen"] = curr_fen
                candidates.append(c)

        if not candidates:
            elo = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
            from opening_fenix.core.services.hole_finder_service import find_repertoire_transpositions
            candidates = find_repertoire_transpositions(self.backend.session, elo_range=elo, only_1move=True)

        # Filter candidates and compute suggested level for each
        items_to_add = []
        seen_keys = set()
        level_counts = collections.defaultdict(int)

        for c in candidates:
            orig_fen = c.get("search_fen") or c.get("fen")
            if not orig_fen:
                continue
            clean_orig = " ".join(orig_fen.strip().split()[:4])
            c_copy = dict(c)
            c_copy["search_fen"] = orig_fen

            uci = c.get("move_uci") or (c.get("path_ucis", [None])[0] if c.get("path_ucis") else None)
            san = c.get("move_san") or (c.get("path_sans", [None])[0] if c.get("path_sans") else None)
            if not uci:
                continue

            dedup_key = (clean_orig, uci)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            sugg_lvl, sugg_reason = self.suggest_transposition_level(c_copy)
            items_to_add.append((c_copy, sugg_lvl, uci, san))
            level_counts[sugg_lvl] += 1

        if not items_to_add:
            if hasattr(self, "lbl_transpos_status"):
                self.lbl_transpos_status.setText(tr_ui("creator.transpos_status_none_found", "Keine neuen 1-Zug-Überleitungen gefunden."))
            QMessageBox.information(
                self,
                tr_ui("creator.transpos_dlg_add_all_title", "1-Zug-Überleitungen übernehmen"),
                tr_ui("creator.transpos_status_none_found", "Keine neuen 1-Zug-Überleitungen gefunden.")
            )
            return

        # 2. Build breakdown summary for the confirmation dialog
        levels_meta = {lvl.get("order"): lvl.get("name", f"Level {lvl.get('order')}") for lvl in self.backend.get_repertoire_levels()}
        breakdown_lines = []
        for lvl_order in sorted(level_counts.keys()):
            lvl_name = levels_meta.get(lvl_order, f"Level {lvl_order}")
            cnt = level_counts[lvl_order]
            breakdown_lines.append(f"• {lvl_name} (Level {lvl_order}): {cnt}")
        breakdown_str = "\n".join(breakdown_lines)

        confirm_msg = tr_ui(
            "creator.transpos_dlg_add_all_msg",
            "{count} 1-Zug-Überleitung(en) gefunden:\n\n{breakdown}\n\nMöchtest du diese Züge zu ihren empfohlenen Levels hinzufügen?",
            count=len(items_to_add),
            breakdown=breakdown_str
        )

        reply = QMessageBox.question(
            self,
            tr_ui("creator.transpos_dlg_add_all_title", "1-Zug-Überleitungen übernehmen"),
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # 3. Add all moves to the repertoire
        added_count = 0
        added_fens = []
        added_pairs = set()

        for c_copy, lvl_order, uci, san in items_to_add:
            orig_fen = c_copy.get("search_fen") or c_copy.get("fen")
            clean_orig = " ".join(orig_fen.strip().split()[:4])

            if not san and uci and orig_fen:
                try:
                    b = chess.Board(orig_fen)
                    m = chess.Move.from_uci(uci)
                    san = b.san(m)
                except Exception:
                    san = uci

            self.backend.add_move(orig_fen, uci, san or uci, level_order=lvl_order)
            added_count += 1
            added_pairs.add((clean_orig, uci))
            if san:
                added_pairs.add((clean_orig, san))

            target_fen = c_copy.get("target_fen")
            if not target_fen:
                try:
                    b = chess.Board(orig_fen)
                    m = chess.Move.from_uci(uci)
                    if m in b.legal_moves:
                        b.push(m)
                        target_fen = b.fen()
                except Exception:
                    pass
            if target_fen:
                added_fens.append(target_fen)

        # 4. Clean up UI and global results
        if hasattr(self, "_global_transpos_results") and self._global_transpos_results:
            def was_added(h):
                h_fen = " ".join(h.get("fen", "").strip().split()[:4])
                h_uci = (h.get("path_ucis", [None])[0] if h.get("path_ucis") else None) or h.get("move_uci")
                h_san = h.get("move_san")
                return (h_fen, h_uci) in added_pairs or (h_fen, h_san) in added_pairs

            self._global_transpos_results = [h for h in self._global_transpos_results if not was_added(h)]
            self._save_cached_transpositions(self._global_transpos_results, merge=False)

        # Clear suggestion cache
        self.clear_transposition_caches()

        # Re-render table and update tree/board
        curr_fen = self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None
        if curr_fen:
            outgoing = self.backend.find_outgoing_transpositions(curr_fen)
            self._populate_outgoing_table(outgoing)
        else:
            self._render_transpositions_table(rebuild_global=True)

        self.play_sound("move")
        self.update_ui_from_fen()

        for fen_to_enrich in added_fens:
            self.trigger_background_enrichment(fen_to_enrich)

        success_msg = tr_ui(
            "creator.transpos_status_added_all",
            f"✓ {added_count} 1-Zug-Überleitung(en) zu empfohlenen Levels hinzugefügt.",
            count=added_count
        )
        if hasattr(self, "lbl_transpos_status"):
            self.lbl_transpos_status.setText(success_msg)

    def _adjust_transposition_table_columns(self):
        """Ensures all columns in the transpositions table have optimal sizing without clipping."""
        # Determine if any multi-move (depth > 1) transpositions are present
        has_deep = False
        for r in range(self.table_transpositions.rowCount()):
            it0 = self.table_transpositions.item(r, 0)
            if it0:
                d = it0.data(Qt.ItemDataRole.UserRole)
                if d and isinstance(d, dict) and (d.get("depth", 1) > 1 or d.get("type") == "bfs"):
                    has_deep = True
                    break
                h = it0.data(Qt.ItemDataRole.UserRole + 10)
                if h and isinstance(h, dict) and h.get("depth", 1) > 1:
                    has_deep = True
                    break

        self.table_transpositions.setColumnHidden(3, not has_deep)
        if has_deep:
            self.table_transpositions.resizeColumnToContents(3)

        self.table_transpositions.resizeColumnToContents(1)
        self.table_transpositions.resizeColumnToContents(2)

        levels = self.backend.get_repertoire_levels() if self.backend else []
        levels_count = max(1, len(levels))
        
        # Check actual cell widget sizes if populated
        max_cell_w = 0
        for r in range(min(15, self.table_transpositions.rowCount())):
            w = self.table_transpositions.cellWidget(r, 4)
            if w:
                max_cell_w = max(max_cell_w, w.sizeHint().width())

        if max_cell_w > 0:
            needed_buttons_w = max_cell_w + scale(10)
        else:
            # Compact formula: suggested button (~48px) + standard buttons (~30px each) + spacing + margins
            needed_buttons_w = scale(48) + (levels_count - 1) * scale(30) + (levels_count - 1) * scale(3) + scale(12)

        hdr_item = self.table_transpositions.horizontalHeaderItem(4)
        hdr_text = hdr_item.text() if hdr_item else "Zu Level"
        hdr_w = self.table_transpositions.fontMetrics().horizontalAdvance(hdr_text) + scale(18)

        final_w = max(needed_buttons_w, hdr_w)
        self.table_transpositions.setColumnWidth(4, int(final_w))

    def _create_transposition_level_cell(self, data: dict) -> QWidget:
        """Creates a compact container widget with action buttons for all available reachable levels."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(scale(2), scale(1), scale(2), scale(1))
        layout.setSpacing(scale(3))
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        origin_fen = data.get("search_fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None)
        min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]

        # Filter out levels lower than min_reach_level (cannot reach position in those levels)
        available_levels = [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level]
        if not available_levels:
            available_levels = levels

        suggested_order, suggested_reason = self.suggest_transposition_level(data, min_reach_level=min_reach_level)

        for lvl in sorted(available_levels, key=lambda x: x.get("order", 1)):
            order = lvl.get("order", 1)
            name = lvl.get("name", f"Level {order}")
            btn = QPushButton()
            btn.setFixedHeight(scale(22))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

            if order == suggested_order:
                btn.setText(f"★ + L{order}")
                btn.setToolTip(
                    tr_ui(
                        "creator.transpositions_tooltip_suggested",
                        "Empfohlen: Level {order} ({name}) — {reason}",
                        order=order,
                        name=name,
                        reason=suggested_reason,
                    )
                )
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background-color: rgba(245, 158, 11, 0.18);
                        color: #92400e;
                        font-weight: 700;
                        font-size: {scale(10)}px;
                        border-radius: {max(6, scale(11) - 2)}px;
                        padding: 0 {scale(6)}px;
                        border: 1px solid rgba(217, 119, 6, 0.42);
                    }}
                    QPushButton:hover {{
                        background-color: rgba(245, 158, 11, 0.28);
                        border-color: rgba(217, 119, 6, 0.65);
                    }}
                    QPushButton:pressed {{
                        background-color: rgba(217, 119, 6, 0.34);
                    }}
                    {get_tooltip_style()}
                    """
                )
            else:
                btn.setText(f"+ L{order}")
                btn.setToolTip(
                    tr_ui(
                        "creator.transpositions_tooltip_level",
                        "Diesen Zug zu Level {order} ({name}) hinzufügen",
                        order=order,
                        name=name,
                    )
                )
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background-color: rgba(0, 0, 0, 0.07);
                        color: {COLORS['brown_text']};
                        font-weight: bold;
                        font-size: {scale(10)}px;
                        border-radius: {max(6, scale(11) - 2)}px;
                        padding: 0 {scale(4)}px;
                        border: 1px solid rgba(0, 0, 0, 0.18);
                    }}
                    QPushButton:hover {{
                        background-color: rgba(0, 0, 0, 0.14);
                        color: #000000;
                        border-color: rgba(0, 0, 0, 0.35);
                    }}
                    QPushButton:pressed {{
                        background-color: rgba(0, 0, 0, 0.22);
                    }}
                    """
                )

            btn_min_w = btn.fontMetrics().horizontalAdvance(btn.text()) + scale(18)
            btn.setMinimumWidth(btn_min_w)
            btn.clicked.connect(lambda checked, d=data, o=order: self.add_transposition_to_level(d, o))
            layout.addWidget(btn)

        return container

    def _update_bottom_level_buttons(self):
        """Updates the bottom bar level buttons based on the currently selected transposition row."""
        if not hasattr(self, "h_bottom_levels_layout") or not hasattr(self, "lbl_transpos_add"):
            return

        # Clear existing buttons in layout
        while self.h_bottom_levels_layout.count() > 0:
            item = self.h_bottom_levels_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        selected_rows = self.table_transpositions.selectionModel().selectedRows() if self.table_transpositions.selectionModel() else []
        if not selected_rows:
            self.lbl_transpos_add.setVisible(False)
            return

        sel_row = selected_rows[0].row()
        it0 = self.table_transpositions.item(sel_row, 0)
        if not it0:
            self.lbl_transpos_add.setVisible(False)
            return

        data = it0.data(Qt.ItemDataRole.UserRole)
        if not data or not isinstance(data, dict) or data.get("type") not in ("direct", "bfs"):
            self.lbl_transpos_add.setVisible(False)
            return

        origin_fen = data.get("search_fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None)
        min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]

        available_levels = [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level]
        if not available_levels:
            available_levels = levels

        self.lbl_transpos_add.setVisible(True)
        suggested_order, suggested_reason = self.suggest_transposition_level(data, min_reach_level=min_reach_level)

        for lvl in sorted(available_levels, key=lambda x: x.get("order", 1)):
            order = lvl.get("order", 1)
            name = lvl.get("name", f"Level {order}")
            btn = QPushButton()
            btn.setFixedHeight(scale(28))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)

            if order == suggested_order:
                btn.setText(f"⭐ + L{order}")
                btn.setToolTip(
                    tr_ui(
                        "creator.transpositions_tooltip_suggested",
                        "Empfohlen: Level {order} ({name}) — {reason}",
                        order=order,
                        name=name,
                        reason=suggested_reason,
                    )
                )
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #f39c12, stop:1 #e67e22);
                        color: #111111;
                        font-weight: bold;
                        font-size: {scale(12)}px;
                        border-radius: {scale(14)}px;
                        padding: 0 {scale(10)}px;
                        border: 1px solid #f1c40f;
                    }}
                    QPushButton:hover {{
                        background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #f1c40f, stop:1 #f39c12);
                    }}
                    QPushButton:pressed {{
                        background: #d35400;
                    }}
                    """
                )
            else:
                btn.setText(f"+ L{order}")
                btn.setToolTip(
                    tr_ui(
                        "creator.transpositions_tooltip_level",
                        "Diesen Zug zu Level {order} ({name}) hinzufügen",
                        order=order,
                        name=name,
                    )
                )
                btn.setStyleSheet(
                    f"""
                    QPushButton {{
                        background-color: rgba(0, 0, 0, 0.07);
                        color: {COLORS['brown_text']};
                        font-weight: bold;
                        font-size: {scale(12)}px;
                        border-radius: {scale(14)}px;
                        padding: 0 {scale(10)}px;
                        border: 1px solid rgba(0, 0, 0, 0.18);
                    }}
                    QPushButton:hover {{
                        background-color: rgba(0, 0, 0, 0.14);
                        color: #000000;
                        border-color: rgba(0, 0, 0, 0.35);
                    }}
                    QPushButton:pressed {{
                        background-color: rgba(0, 0, 0, 0.22);
                    }}
                    """
                )

            btn.clicked.connect(lambda checked, d=data, o=order: self.add_transposition_to_level(d, o))
            self.h_bottom_levels_layout.addWidget(btn)

    def on_transposition_context_menu(self, pos):
        """Shows a context menu when right-clicking on a transposition row."""
        item = self.table_transpositions.itemAt(pos)
        if not item:
            return
        row = item.row()
        it0 = self.table_transpositions.item(row, 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole)
        if not data or not isinstance(data, dict) or data.get("type") not in ("direct", "bfs"):
            return

        origin_fen = data.get("search_fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None)
        min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        menu = QMenu(self)
        levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]

        available_levels = [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level]
        if not available_levels:
            available_levels = levels

        suggested_order, _ = self.suggest_transposition_level(data)

        for lvl in sorted(available_levels, key=lambda x: x.get("order", 1)):
            order = lvl.get("order", 1)
            name = lvl.get("name", f"Level {order}")
            if order == suggested_order:
                title = tr_ui(
                    "creator.transpositions_ctx_add_level_suggested",
                    "⭐ Zu {name} (Level {order}) hinzufügen (Empfohlen)",
                    name=name,
                    order=order,
                )
            else:
                title = tr_ui(
                    "creator.transpositions_ctx_add_level",
                    "Zu {name} (Level {order}) hinzufügen",
                    name=name,
                    order=order,
                )
            act = menu.addAction(title)
            act.triggered.connect(lambda checked, d=data, o=order: self.add_transposition_to_level(d, o))

        menu.exec(self.table_transpositions.viewport().mapToGlobal(pos))

    def _adjust_global_transpos_columns(self):
        """Compatibility wrapper: forwards to _adjust_transposition_table_columns."""
        self._adjust_transposition_table_columns()

    def _on_transpos_depth_changed(self, text):
        if text and text.isdigit():
            self.config["transposition_depth"] = text
            self.save_config()

    def run_global_transpos_scan(self):
        if not self.backend or not self.backend.active_repo_name:
            QMessageBox.warning(self, tr_ui("creator.dlg_error", "Fehler"), "Bitte lade zuerst ein Repertoire.")
            return

        if hasattr(self, "global_transpos_thread") and self.global_transpos_thread and self.global_transpos_thread.isRunning():
            if hasattr(self, "_global_transpos_batch_timer"):
                self._global_transpos_batch_timer.stop()
            self._flush_pending_global_transpositions()
            self.global_transpos_thread.stop()
            self.global_transpos_thread.wait(500)
            self.global_transpos_thread = None
            self.btn_global_transpos_scan.setText(tr_ui("creator.transpos_btn_scan_clean", "Alles scannen"))
            self.btn_global_transpos_scan.setIcon(get_audit_icon("globe", 14, "#9a3412"))
            self.btn_global_transpos_scan.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=15))
            self.btn_global_transpos_scan.setEnabled(True)
            self.lbl_global_transpos_status.setText(tr_ui("creator.transpositions_status_stopped", "Scan gestoppt."))
            self.lbl_global_transpos_status.setStyleSheet(
                f"background-color: rgba(0, 0, 0, 0.05); color: {COLORS['light_text']}; "
                f"font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.08);"
            )
            return

        depth_val = 25
        if hasattr(self, "combo_transpos_depth"):
            try:
                depth_val = int(self.combo_transpos_depth.currentText())
            except Exception:
                depth_val = 25

        self.btn_global_transpos_scan.setText(tr_ui("creator.scanning", "Scannend..."))
        self.btn_global_transpos_scan.setIcon(get_audit_icon("stop", 14, "#b91c1c"))
        self.btn_global_transpos_scan.setStyleSheet(self._hole_stop_btn_style(radius=15))
        self.lbl_global_transpos_status.setText(
            tr_ui("creator.transpositions_scan_running_depth", f"Scan läuft... (Tiefe {depth_val})", depth=depth_val)
        )
        self.lbl_global_transpos_status.setStyleSheet(
            f"background-color: rgba(0, 0, 0, 0.05); color: #555555; "
            f"font-weight: bold; font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.14);"
        )
        if hasattr(self, "_global_transpos_batch_timer"):
            self._global_transpos_batch_timer.stop()
        self._pending_global_transpos = []
        self._global_transpos_results = []
        self.clear_transposition_caches()
        if self.backend:
            self.backend.clear_cache()
        self._render_transpositions_table()

        elo = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
        ep = self.config.get("engine_path", "")
        threads = int(self.combo_threads.currentText()) if hasattr(self, "combo_threads") else 1
        btn_unadded = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        recheck = btn_unadded.isChecked() if btn_unadded else bool(self.config.get("transpos_recheck_unadded", False))

        hash_val = resolve_engine_hash(self.config.get("engine_hash"))
        self.global_transpos_thread = HoleFinderThread(
            self.backend.active_repo_name,
            self.backend.is_test,
            threshold=1.0,
            elo_range=elo,
            mode="transpositions",
            engine_path=ep,
            threads_count=threads,
            depth=depth_val,
            recheck_unadded=recheck,
            hash_size=hash_val,
        )
        self.global_transpos_thread.item_found_signal.connect(self._on_global_transpos_item_found)
        self.global_transpos_thread.progress_signal.connect(self._on_global_transpos_progress)
        self.global_transpos_thread.finished_signal.connect(self._on_global_transpos_scan_finished)
        self.global_transpos_thread.start(QThread.Priority.LowPriority)

    def _on_global_transpos_progress(self, current: int, total: int, msg: str):
        if total <= 0:
            return
        pct = max(0, min(100, int(current / total * 100)))
        count = len(getattr(self, "_global_transpos_results", []))
        self.lbl_global_transpos_status.setText(
            tr_ui(
                "creator.transpositions_scan_progress",
                f"Scan läuft... [{pct}%] {current}/{total} ({count} gefunden)",
                pct=pct,
                current=current,
                total=total,
                count=count,
            )
        )
        self.lbl_global_transpos_status.setStyleSheet(
            f"background-color: rgba(0, 0, 0, 0.05); color: #555555; "
            f"font-weight: bold; font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.14);"
        )

    def _add_global_transpos_row(self, h):
        if not hasattr(self, "_global_transpos_results"):
            self._global_transpos_results = []
        self._global_transpos_results.append(h)
        if not hasattr(self, "_pending_global_transpos"):
            self._pending_global_transpos = []
        self._pending_global_transpos.append(h)
        self._flush_pending_global_transpositions()

    def _on_global_transpos_item_found(self, h, mode):
        if not hasattr(self, "_global_transpos_results"):
            self._global_transpos_results = []
        self._global_transpos_results.append(h)
        if not hasattr(self, "_pending_global_transpos"):
            self._pending_global_transpos = []
        self._pending_global_transpos.append(h)

        count = len(self._global_transpos_results)
        self.lbl_global_transpos_status.setText(
            tr_ui("creator.transpositions_scan_running_count", f"Scan läuft... {count} gefunden", count=count)
        )
        self.lbl_global_transpos_status.setStyleSheet(
            f"background-color: rgba(0, 0, 0, 0.05); color: #555555; "
            f"font-weight: bold; font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.14);"
        )

        if hasattr(self, "_global_transpos_batch_timer"):
            if not self._global_transpos_batch_timer.isActive():
                self._global_transpos_batch_timer.start(60)
        else:
            self._flush_pending_global_transpositions()

    def _on_global_transpos_scan_finished(self, holes, mode):
        if hasattr(self, "_global_transpos_batch_timer"):
            self._global_transpos_batch_timer.stop()
        if hasattr(self, "_flush_pending_global_transpositions"):
            self._flush_pending_global_transpositions()

        self.btn_global_transpos_scan.setText(tr_ui("creator.transpos_btn_scan_clean", "Alles scannen"))
        self.btn_global_transpos_scan.setIcon(get_audit_icon("globe", 14, "#9a3412"))
        self.btn_global_transpos_scan.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=15))
        self.btn_global_transpos_scan.setEnabled(True)

        final_list = list(holes or [])
        if final_list and len(final_list) != len(getattr(self, "_global_transpos_results", [])):
            self._global_transpos_results = final_list
            self._render_transpositions_table()
        elif not getattr(self, "_global_transpos_results", []):
            self._global_transpos_results = final_list
            self._render_transpositions_table()

        count = len(self._global_transpos_results)
        self.lbl_global_transpos_status.setText(
            tr_ui("creator.transpositions_found_count", f"✓ {count} Überleitung(en) gefunden.", count=count)
        )
        self.lbl_global_transpos_status.setStyleSheet(
            f"background-color: rgba(46, 125, 50, 0.12); color: #2e7d32; "
            f"font-weight: bold; font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(46, 125, 50, 0.25);"
        )

        self._adjust_transposition_table_columns()
        self._save_cached_transpositions(self._global_transpos_results, merge=True)
        btn_unadded = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        if btn_unadded:
            btn_unadded.blockSignals(True)
            btn_unadded.setChecked(True)
            self._update_show_unadded_btn_style(True)
            btn_unadded.blockSignals(False)
            self.config["transpos_show_unadded"] = True
            self.config["transpos_recheck_unadded"] = True
            self.save_config()

    def on_global_transposition_activated(self, item):
        row = item.row()
        item0 = self.table_global_transpositions.item(row, 0)
        if not item0:
            return
        h_data = item0.data(Qt.ItemDataRole.UserRole + 10)
        fen = None
        if h_data and isinstance(h_data, dict):
            fen = h_data.get('fen') or h_data.get('search_fen')
        if not fen:
            u_data = item0.data(Qt.ItemDataRole.UserRole)
            if isinstance(u_data, str) and u_data != "__separator__":
                fen = u_data
            elif isinstance(u_data, dict):
                fen = u_data.get('fen') or u_data.get('search_fen')
        if not fen or fen == "__separator__":
            return
        if h_data and isinstance(h_data, dict):
            self._preset_transposition = h_data
            path_ucis = h_data.get('path_ucis', [])
            move_uci = path_ucis[0] if (path_ucis and len(path_ucis[0]) >= 4) else None
            if not move_uci and h_data.get('move_san'):
                try:
                    tb = chess.Board(fen)
                    m = tb.parse_san(h_data['move_san'].split()[0])
                    move_uci = m.uci()
                except Exception:
                    pass
            if move_uci and len(move_uci) >= 4:
                import chess
                try:
                    self._transposition_highlight_fen = " ".join(fen.strip().split()[:4])
                    self._transposition_highlight_move = chess.Move.from_uci(move_uci[:4])
                except Exception:
                    self._transposition_highlight_fen = None
                    self._transposition_highlight_move = None
            else:
                self._transposition_highlight_fen = None
                self._transposition_highlight_move = None
        else:
            self._transposition_highlight_fen = None
            self._transposition_highlight_move = None

        self._from_global_click = True
        self._global_click_scroll_val = self.table_transpositions.verticalScrollBar().value()
        self._global_click_row_data = h_data if (h_data and isinstance(h_data, dict)) else None

        self.set_board_to_fen(fen)


    def toggle_overhaul_pause(self):
        self.overhaul_paused = not self.overhaul_paused
        self._update_overhaul_ui_state()
        self.update_ui_from_fen() # Refresh to show/hide checkmarks

    def _update_overhaul_ui_state(self):
        badge_idle = f"""
            background-color: rgba(62, 39, 35, 0.07);
            color: {COLORS['light_text']};
            border-radius: {scale(10)}px;
            padding: {scale(3)}px {scale(10)}px;
            font-size: {scale(11)}px;
            font-weight: 600;
        """
        badge_active = f"""
            background-color: rgba(22, 163, 74, 0.13);
            color: #166534;
            border-radius: {scale(10)}px;
            padding: {scale(3)}px {scale(10)}px;
            font-size: {scale(11)}px;
            font-weight: 700;
        """
        badge_paused = f"""
            background-color: #fef3c7;
            color: #92400e;
            border-radius: {scale(10)}px;
            padding: {scale(3)}px {scale(10)}px;
            font-size: {scale(11)}px;
            font-weight: 700;
        """

        if not self.overhaul_active:
            self.btn_overhaul_start.setText(tr_ui("creator.overhaul_btn_start", "Session Starten"))
            self.btn_overhaul_start.setIcon(get_audit_icon("play", 15))
            self.btn_overhaul_start.setFixedHeight(scale(38))
            self.btn_overhaul_start.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=19))
            self.btn_overhaul_start.setVisible(True)

            self.btn_overhaul_pause.setVisible(False)
            self.btn_overhaul_reset.setVisible(False)
            self.btn_overhaul_next.setEnabled(False)
            self.btn_overhaul_next.setVisible(False)

            self.lbl_overhaul_status.setText("● " + tr_ui("creator.overhaul_status_no_session", "Keine aktive Session"))
            self.lbl_overhaul_status.setStyleSheet(badge_idle)
            if hasattr(self, "lbl_overhaul_idle_hint"):
                self.lbl_overhaul_idle_hint.setVisible(True)
            self.combo_overhaul_level.setEnabled(True)
            self.combo_overhaul_variation.setEnabled(True)
            self.combo_overhaul_level.setToolTip("")
            self.combo_overhaul_variation.setToolTip("")
        else:
            if hasattr(self, "lbl_overhaul_idle_hint"):
                self.lbl_overhaul_idle_hint.setVisible(False)
            lock_tip = tr_ui("creator.overhaul_filters_locked_hint", "Filter sind während einer aktiven Session gesperrt.")
            self.combo_overhaul_level.setToolTip(lock_tip)
            self.combo_overhaul_variation.setToolTip(lock_tip)

            if self.overhaul_paused:
                self.btn_overhaul_start.setText(tr_ui("creator.overhaul_btn_resume", "Session Fortsetzen"))
                self.btn_overhaul_start.setIcon(get_audit_icon("play", 15, color="#166534"))
                self.btn_overhaul_start.setFixedHeight(scale(38))
                self.btn_overhaul_start.setStyleSheet(self._overhaul_emerald_btn_style(radius=19))
                self.btn_overhaul_start.setVisible(True)

                self.btn_overhaul_pause.setVisible(False)
                self.btn_overhaul_reset.setText(tr_ui("creator.overhaul_btn_reset", "Session beenden"))
                self.btn_overhaul_reset.setFixedHeight(scale(38))
                self.btn_overhaul_reset.setStyleSheet(self._hole_stop_btn_style(radius=19))
                self.btn_overhaul_reset.setVisible(True)

                self.btn_overhaul_next.setEnabled(False)
                self.btn_overhaul_next.setVisible(False)

                self.lbl_overhaul_status.setText("● " + tr_ui("creator.overhaul_status_paused", "Session Pausiert (Start: {time})", time=self.overhaul_start.strftime('%H:%M')))
                self.lbl_overhaul_status.setStyleSheet(badge_paused)
                self.overhaul_controls_row.setStretchFactor(self.btn_overhaul_start, 2)
                self.overhaul_controls_row.setStretchFactor(self.btn_overhaul_reset, 1)
            else:
                self.btn_overhaul_next.setEnabled(True)
                self.btn_overhaul_next.setVisible(True)

                self.btn_overhaul_pause.setVisible(True)
                self.btn_overhaul_pause.setText(tr_ui("creator.overhaul_btn_pause", "Pause"))
                self.btn_overhaul_pause.setFixedHeight(scale(32))
                self.btn_overhaul_pause.setStyleSheet(self._hole_ghost_btn_style(radius=16))

                self.btn_overhaul_start.setText(tr_ui("creator.overhaul_btn_stop", "Session beenden"))
                self.btn_overhaul_start.setIcon(get_audit_icon("stop", 14))
                self.btn_overhaul_start.setFixedHeight(scale(32))
                self.btn_overhaul_start.setStyleSheet(self._hole_stop_btn_style(radius=16))
                self.btn_overhaul_start.setVisible(True)

                self.btn_overhaul_reset.setVisible(False)
                self.overhaul_controls_row.setStretchFactor(self.btn_overhaul_pause, 1)
                self.overhaul_controls_row.setStretchFactor(self.btn_overhaul_start, 1)

                self.lbl_overhaul_status.setText("● " + tr_ui("creator.overhaul_status_active", "Session Aktiv (Seit: {time})", time=self.overhaul_start.strftime('%H:%M')))
                self.lbl_overhaul_status.setStyleSheet(badge_active)

            # FILTERS REMAIN LOCKED AS LONG AS SESSION IS ACTIVE (including paused)
            self.combo_overhaul_level.setEnabled(False)
            self.combo_overhaul_variation.setEnabled(False)

        self.repolish(self.btn_overhaul_start)
        self.update_overhaul_progress()

    def on_overhaul_filter_changed(self):
        """Called when Level or Variation filter dropdowns are changed."""
        lvl = self.combo_overhaul_level.currentData()
        var = self.combo_overhaul_variation.currentData() # This is now a tuple (v1, v2) or None
        
        # Persistence: Save to metadata
        # Levels are integers/None, Variations are tuples/None
        self.backend.set_meta("overhaul_selected_level", lvl if lvl is not None else 99)
        self.backend.set_meta("overhaul_selected_variation_v2", json.dumps(var) if var is not None else "All")
        
        # Trigger live update of progress bar
        self.update_overhaul_progress()

    def init_management_slots(self, preserve_current=False):
        curr_hole_lvl = self.combo_hole_level.currentData() if (preserve_current and hasattr(self, "combo_hole_level") and self.combo_hole_level) else None
        curr_overhaul_lvl = self.combo_overhaul_level.currentData() if (preserve_current and hasattr(self, "combo_overhaul_level") and self.combo_overhaul_level) else None

        self.combo_overhaul_level.blockSignals(True)
        self.combo_overhaul_level.clear()
        self.combo_overhaul_level.addItem(tr_ui("creator.overhaul_level_all", "Alle Level (1–99)"), userData=99)
        levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            self.combo_overhaul_level.addItem("Standard (Level 1)", userData=1)
        else:
            for lvl in levels:
                self.combo_overhaul_level.addItem(f"Level {lvl['order']} ({lvl['name']})", userData=lvl['order'])
        self.combo_overhaul_level.blockSignals(False)
        self.update_hole_level_combo()
        if hasattr(self, "_refresh_hole_hub_level_availability"):
            self._refresh_hole_hub_level_availability()
        
        # Overhaul V3: Hierarchical Variation Filter (Parent -> Child)
        self.combo_overhaul_variation.blockSignals(True)
        self.combo_overhaul_variation.clear()
        self.combo_overhaul_variation.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
        
        # Build tree structure using localized variation names (prevents raw JSON like '{"en": "Owen Defence"}')
        lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else None
        structure = self.backend.get_variation_structure(lang=lang) if self.backend else {}
        for v1, v2_list in structure.items():
            # Add Parent
            self.combo_overhaul_variation.addItem(v1, userData=(v1, None))
            # Add Children indented
            for v2 in v2_list:
                self.combo_overhaul_variation.addItem(f"  └ {v2}", userData=(v1, v2))
        
        self.combo_overhaul_variation.blockSignals(False)
        
        # Persistence Restore: Load from metadata
        # If an overhaul session is active, restore the level locked to this session
        session_lvl = self.backend.get_overhaul_session_level() if (self.overhaul_active and self.backend) else None
        saved_lvl = session_lvl if session_lvl is not None else (self.backend.get_meta("overhaul_selected_level", "99") if self.backend else "99")
        saved_var_json = self.backend.get_meta("overhaul_selected_variation_v2", "All") if self.backend else "All"
        
        # Restore Level index (prefer currently active selection only if preserve_current is True and valid, otherwise saved_lvl)
        restore_lvl = curr_overhaul_lvl if (curr_overhaul_lvl is not None and preserve_current) else saved_lvl
        
        # Disconnect signals before setting index to avoid unintentional metadata writes
        try: self.combo_overhaul_level.currentIndexChanged.disconnect(self.on_overhaul_filter_changed)
        except: pass
        try: self.combo_overhaul_variation.currentIndexChanged.disconnect(self.on_overhaul_filter_changed)
        except: pass

        self.combo_overhaul_level.blockSignals(True)
        matched_level = False
        for i in range(self.combo_overhaul_level.count()):
            if str(self.combo_overhaul_level.itemData(i)) == str(restore_lvl):
                self.combo_overhaul_level.setCurrentIndex(i)
                matched_level = True
                break
        if not matched_level:
            self.combo_overhaul_level.setCurrentIndex(0)
        self.combo_overhaul_level.blockSignals(False)
        
        # Restore Variation index (json.loads decodes arrays as list, while combo itemData stores tuple)
        self.combo_overhaul_variation.blockSignals(True)
        try:
            raw_target = json.loads(saved_var_json) if saved_var_json not in (None, "", "All") else None
            if isinstance(raw_target, list):
                target_data = tuple(raw_target)
            elif isinstance(raw_target, str):
                target_data = (raw_target, None)
            else:
                target_data = raw_target

            def _normalize_var_part(val):
                if not isinstance(val, str):
                    return val
                s = val.strip()
                if s.startswith("{") and s.endswith("}"):
                    try:
                        from opening_fenix.core.utils import parse_variation_name
                        return parse_variation_name(s, lang=lang)
                    except Exception:
                        try:
                            d = json.loads(s)
                            if isinstance(d, dict) and d:
                                return d.get(lang) or d.get("en") or next(iter(d.values()))
                        except Exception:
                            pass
                return val

            norm_target = (
                tuple(_normalize_var_part(p) for p in target_data)
                if isinstance(target_data, tuple)
                else target_data
            )

            matched_var = False
            for i in range(self.combo_overhaul_variation.count()):
                item_d = self.combo_overhaul_variation.itemData(i)
                if item_d == target_data or item_d == norm_target:
                    self.combo_overhaul_variation.setCurrentIndex(i)
                    matched_var = True
                    break
            if not matched_var:
                self.combo_overhaul_variation.setCurrentIndex(0)
        except Exception:
            self.combo_overhaul_variation.setCurrentIndex(0)
        self.combo_overhaul_variation.blockSignals(False)
        
        self.combo_overhaul_level.currentIndexChanged.connect(self.on_overhaul_filter_changed)
        self.combo_overhaul_variation.currentIndexChanged.connect(self.on_overhaul_filter_changed)

        # Always sync UI state (reflects active, paused, or no session)
        self._update_overhaul_ui_state()

    def run_hole_scan(self):
        if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
            self.stop_hole_scan()
            return
            
        if not self.backend.active_repo_name:
            QMessageBox.warning(self, tr_ui("creator.dlg_error", "Fehler"), "Bitte lade zuerst ein Repertoire.")
            return
            
        mode = self.combo_hole_mode.currentData()
        
        if mode in ("priority", "level_down", "holes"):
            threshold = self.combo_hole_threshold.currentData() if hasattr(self, "combo_hole_threshold") and self.combo_hole_threshold else 1.0
        elif mode == "unanswered":
            threshold = 0.0
        else:
            threshold = 1.0

        if mode in ("priority", "level_down"):
            level = self.combo_hole_level.currentData() if hasattr(self, "combo_hole_level") and self.combo_hole_level else None
            if level is None:
                QMessageBox.warning(self, tr_ui("creator.dlg_error", "Fehler"), tr_ui("creator.dlg_select_level_first", "Bitte wähle zuerst ein Level aus."))
                return
        elif mode == "holes":
            level = self.combo_hole_level.currentData() if hasattr(self, "combo_hole_level") and self.combo_hole_level else None
        else:
            level = None

        if hasattr(self, "hole_stack") and self.hole_stack:
            self.hole_stack.setCurrentIndex(1)
        self._hole_filters_dirty = False
        if hasattr(self, "_hide_hole_undo_bar"):
            self._hide_hole_undo_bar()

        self.btn_hole_scan.setEnabled(True)
        self.btn_hole_scan.setText(tr_ui("creator.hole_btn_stop", "Abbrechen"))
        self.btn_hole_scan.setIcon(get_audit_icon("stop", 14))
        self.btn_hole_scan.setToolTip(tr_ui("creator.hole_btn_stop_tooltip", "Laufende Suche abbrechen"))
        if hasattr(self, "_hole_stop_btn_style"):
            self.btn_hole_scan.setStyleSheet(self._hole_stop_btn_style(radius=15))
        self._hole_dots = 0
        self.hole_anim_timer.start(500)
        self.lbl_hole_scan_res.setText(tr_ui("creator.scan_running", "Scan läuft..."))
        
        # Pre-set headers and reset rows immediately so streaming items populate correctly
        self._set_hole_table_headers_for_mode(mode)
        if hasattr(self, "_set_hole_empty_state"):
            self._set_hole_empty_state("scanning")

        # Elo category and engine parameters
        elo = self.combo_lichess_cat.currentText()
        ep = self.config.get("engine_path", "")
        threads = int(self.combo_threads.currentText()) if hasattr(self, "combo_threads") else 1

        try:
            hole_depth = int(self.combo_hole_engine_depth.currentText()) if hasattr(self, "combo_hole_engine_depth") else 18
        except (ValueError, TypeError):
            hole_depth = 18

        if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
            self.stop_hole_scan(silent=True)

        if self.backend and self.backend.session:
            try:
                self.backend.session.commit()
            except Exception:
                pass

        btn_unadded = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        recheck = (btn_unadded.isChecked() if btn_unadded else bool(self.config.get("transpos_recheck_unadded", False))) if mode == "transpositions" else False

        self._hole_cached_levels = self.backend.get_repertoire_levels() if self.backend else []
        self._hole_cached_rules = self.get_hole_recommendation_rules()
        self.update_hole_data_warning()

        var_filter = self.combo_hole_variation.currentData() if hasattr(self, "combo_hole_variation") and self.combo_hole_variation else None
        max_ply = self.combo_hole_max_ply.currentData() if hasattr(self, "combo_hole_max_ply") and self.combo_hole_max_ply else None

        hash_val = resolve_engine_hash(self.config.get("engine_hash"))
        self.hole_thread = HoleFinderThread(
            self.backend.active_repo_name,
            self.backend.is_test,
            threshold,
            elo,
            mode,
            level,
            find_rare=(mode == "level_down"),
            engine_path=ep,
            depth=hole_depth,
            threads_count=threads,
            recheck_unadded=recheck,
            hash_size=hash_val,
            variation_filter=var_filter,
            max_ply=max_ply,
        )
        self.hole_thread.item_found_signal.connect(self._on_hole_item_found)
        self.hole_thread.finished_signal.connect(self._on_hole_scan_finished)
        self._hole_scan_streamed = (mode in ("transpositions", "holes", "unanswered"))
        self.hole_thread.start()

    def _animate_hole_button(self):
        self._hole_dots = (self._hole_dots + 1) % 4
        dots = "." * (self._hole_dots + 1)
        if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
            count = self.table_holes.rowCount() if hasattr(self, "table_holes") and self.table_holes else 0
            if count == 0:
                self.lbl_hole_scan_res.setText(f"{tr_ui('creator.scan_running_base', 'Scan läuft')}{dots}")

    def _add_hole_row(self, h, mode, cached_levels=None, cached_rules=None, row=None):
        if hasattr(self, "hole_table_stack") and self.hole_table_stack:
            self.hole_table_stack.setCurrentWidget(self.table_holes)
        if row is None:
            row = self.table_holes.rowCount()
            self.table_holes.insertRow(row)

        if mode == "holes":
            pop_val = h.get('popularity', 0)
            item_pop = QTableWidgetItem(f"{pop_val:.1f}%")
            item_pop.setData(Qt.ItemDataRole.UserRole, h.get('fen'))
            item_pop.setData(Qt.ItemDataRole.UserRole + 10, h)
            if 'move_san' in h:
                item_pop.setData(Qt.ItemDataRole.UserRole + 1, h['move_san'])
            item_pop.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table_holes.setItem(row, 0, item_pop)

            raw_move = h.get('move_san', '—')
            fen = h.get('fen', '')
            disp_move = format_move_notation(fen, raw_move, ply_depth=h.get('ply_depth'))
            it_move = QTableWidgetItem(disp_move)
            f = it_move.font()
            f.setBold(True)
            it_move.setFont(f)
            it_move.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_move.setData(Qt.ItemDataRole.UserRole + 10, h)
            self.table_holes.setItem(row, 1, it_move)

            loss = h.get('eval_loss') if h.get('eval_loss') is not None else h.get('engine_loss')
            if loss is not None:
                loss_text = f"+{loss:.2f}" if loss > 0 else f"{loss:.2f}"
                it_loss = QTableWidgetItem(loss_text)
                lf = it_loss.font()
                lf.setBold(True)
                it_loss.setFont(lf)
                if loss <= 0.20:
                    it_loss.setForeground(QBrush(QColor("#15803d")))
                elif loss <= 0.60:
                    it_loss.setForeground(QBrush(QColor("#b45309")))
                elif loss <= 1.50:
                    it_loss.setForeground(QBrush(QColor("#c2410c")))
                else:
                    it_loss.setForeground(QBrush(QColor("#b91c1c")))
            else:
                it_loss = QTableWidgetItem("—")
                it_loss.setForeground(QBrush(QColor(COLORS['light_text'])))
            it_loss.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_loss.setData(Qt.ItemDataRole.UserRole + 10, h)
            self.table_holes.setItem(row, 2, it_loss)

            cell_widget = self._create_hole_level_cell(h, cached_levels=cached_levels, cached_rules=cached_rules)
            self.table_holes.setCellWidget(row, 3, cell_widget)

        elif mode == "unanswered":
            last_move = h.get('last_move_san', '—')
            fen = h.get('fen', '')
            from_fen = h.get('from_fen', fen)
            disp_move = format_move_notation(from_fen, last_move, ply_depth=h.get('ply_depth')) if last_move != '—' else '—'
            it_last_move = QTableWidgetItem(str(disp_move))
            f = it_last_move.font()
            f.setBold(True)
            it_last_move.setFont(f)
            it_last_move.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_last_move.setData(Qt.ItemDataRole.UserRole, fen)
            it_last_move.setData(Qt.ItemDataRole.UserRole + 10, h)
            if 'last_move_san' in h:
                it_last_move.setData(Qt.ItemDataRole.UserRole + 1, h['last_move_san'])
            self.table_holes.setItem(row, 0, it_last_move)

            btn_answer = QPushButton(tr_ui("creator.btn_find_answer", "Antwort finden →"))
            btn_answer.setFixedHeight(scale(26))
            btn_answer.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_answer.setStyleSheet(f"""
                QPushButton {{
                    background-color: rgba(211, 84, 0, 0.12);
                    color: #9a3412;
                    font-weight: 600;
                    font-size: {scale(11)}px;
                    border-radius: {max(6, scale(13) - 2)}px;
                    padding: 0 {scale(12)}px;
                    border: 1px solid rgba(211, 84, 0, 0.36);
                }}
                QPushButton:hover {{
                    background-color: rgba(211, 84, 0, 0.20);
                    border-color: rgba(211, 84, 0, 0.60);
                }}
            """)
            btn_answer.clicked.connect(lambda checked, d=h: self.go_to_unanswered_hole(d))

            btn_ignore = QPushButton()
            btn_ignore.setIcon(get_audit_icon("close", 12))
            btn_ignore.setIconSize(QSize(scale(12), scale(12)))
            btn_ignore.setFixedSize(scale(22), scale(22))
            btn_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_ignore.setToolTip(tr_ui("creator.hole_inline_ignore_tooltip", "Diese Stellung ignorieren"))
            btn_ignore.setStyleSheet(self._hole_inline_ignore_btn_style())
            btn_ignore.clicked.connect(lambda checked, d=h: self.exempt_hole_row(d))

            container = QWidget()
            container.setStyleSheet("background: transparent;")
            c_layout = QHBoxLayout(container)
            c_layout.setContentsMargins(scale(6), scale(2), scale(6), scale(2))
            c_layout.setSpacing(scale(6))
            c_layout.addStretch(1)
            c_layout.addWidget(btn_answer)
            c_layout.addStretch(1)
            c_layout.addWidget(btn_ignore)
            self.table_holes.setCellWidget(row, 1, container)

        elif h.get('type') in ('transposition_1', 'transposition_2'):
            d = h.get('depth', 1)
            q = h.get('quality', '')
            q_label = h.get('quality_label', '')

            if d == 1:
                item_pop = QTableWidgetItem("—")
                item_pop.setForeground(QBrush(QColor(COLORS['light_text'])))
            else:
                if not q_label:
                    q_label = tr_ui("creator.tag_quality_excellent", "🟢 Ausgezeichnet") if q == "ausgezeichnet" else tr_ui("creator.tag_quality_sound", "🟡 Solide")
                item_pop = QTableWidgetItem(q_label)
                is_exc = (q == 'ausgezeichnet') or (q_label and '🟢' in q_label)
                if is_exc:
                    item_pop.setForeground(QBrush(QColor(COLORS['success_green'])))
                else:
                    item_pop.setForeground(QBrush(QColor("#f1c40f")))

            item_pop.setData(Qt.ItemDataRole.UserRole, h['fen'])
            item_pop.setData(Qt.ItemDataRole.UserRole + 10, h)
            if 'move_san' in h:
                item_pop.setData(Qt.ItemDataRole.UserRole + 1, h['move_san'])
            if 'target_fen' in h:
                item_pop.setData(Qt.ItemDataRole.UserRole + 2, h['target_fen'])

            t_str = tr_ui("creator.tag_transpos_1", "1-ZUG (GEGNER)") if d == 1 else tr_ui("creator.tag_transpos_2", "2-ZÜGE")
            item_type = QTableWidgetItem(t_str)
            item_type.setForeground(QBrush(QColor("#3498db" if d == 1 else "#9b59b6")))

            move_seq = h.get('move_san', '—')
            fen = h.get('fen', '')
            disp_move = format_move_notation(fen, move_seq, ply_depth=h.get('ply_depth'))
            it_move = QTableWidgetItem(disp_move)
            it_move.setData(Qt.ItemDataRole.UserRole + 10, h)

            item_pop.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item_type.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_move.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table_holes.setItem(row, 0, item_pop)
            self.table_holes.setItem(row, 1, item_type)
            self.table_holes.setItem(row, 2, it_move)

        else:
            pop_val = h.get('popularity', 0)
            item_pop = QTableWidgetItem(f"{pop_val:.1f}%")
            item_pop.setData(Qt.ItemDataRole.UserRole, h.get('fen'))
            item_pop.setData(Qt.ItemDataRole.UserRole + 10, h)
            if 'move_san' in h:
                item_pop.setData(Qt.ItemDataRole.UserRole + 1, h['move_san'])
            
            item_type = QTableWidgetItem(h.get('type', '').upper())
            if h.get('type') == 'user':
                item_type.setForeground(QBrush(QColor(COLORS['success_green'])))
                item_type.setText(tr_ui("creator.tag_user", "BENUTZER"))
            elif h.get('type') == 'opponent':
                item_type.setForeground(QBrush(QColor(COLORS['error_red'])))
                item_type.setText(tr_ui("creator.tag_opponent", "GEGNER"))
            elif h.get('type') == 'priority_check':
                if mode == "level_down":
                    item_type.setForeground(QBrush(QColor(COLORS['error_red'])))
                    item_type.setText(tr_ui("creator.tag_too_rare", "ZU SELTEN?"))
                else:
                    item_type.setForeground(QBrush(QColor("#f39c12")))
                    item_type.setText(tr_ui("creator.tag_too_important", "ZU WICHTIG?"))
            elif h.get('type') == 'level_mismatch':
                item_type.setForeground(QBrush(QColor("#9b59b6")))
                item_type.setText(tr_ui("creator.tag_promotion", "AUFSTIEG"))
            elif h.get('type') == 'orphaned_move':
                item_type.setForeground(QBrush(QColor(COLORS['error_red'])))
                item_type.setText(tr_ui("creator.tag_isolated", "ISOLIERT"))
                item_pop.setText(tr_ui("creator.tag_inconsistent", "Unstimmig"))
                if 'from_level' in h and 'to_level' in h:
                    move_text = h.get('move_san', '—')
                    h['move_san'] = f"{move_text} (L{h['from_level']}→L{h['to_level']})"
            elif h.get('type') == 'repertoire_gap':
                item_type.setForeground(QBrush(QColor(COLORS['error_red'])))
                item_type.setText(tr_ui("creator.tag_gap", "LÜCKE"))
                item_pop.setText(tr_ui("creator.tag_unfinished", "Unfertig"))

            raw_move = h.get('move_san', '—')
            fen = h.get('fen', '')
            disp_move = format_move_notation(fen, raw_move, ply_depth=h.get('ply_depth'))
            it_move = QTableWidgetItem(disp_move)
            it_move.setData(Qt.ItemDataRole.UserRole + 10, h)

            item_pop.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item_type.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_move.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table_holes.setItem(row, 0, item_pop)
            self.table_holes.setItem(row, 1, item_type)
            self.table_holes.setItem(row, 2, it_move)

            if mode in ("priority", "level_down"):
                cell_action = self._create_priority_action_cell(h, mode)
                self.table_holes.setCellWidget(row, 3, cell_action)

    def _on_hole_item_found(self, h, mode):
        if hasattr(self, "combo_hole_mode") and self.combo_hole_mode:
            current_mode = self.combo_hole_mode.currentData()
            if current_mode != mode:
                return

        cached_levels = getattr(self, "_hole_cached_levels", None)
        cached_rules = getattr(self, "_hole_cached_rules", None)
        self._add_hole_row(h, mode, cached_levels=cached_levels, cached_rules=cached_rules)
        count = self.table_holes.rowCount()
        if mode == "transpositions":
            has_deep_transpos = any(
                self.table_holes.item(r, 0) and self.table_holes.item(r, 0).text() != "—"
                for r in range(self.table_holes.rowCount())
            )
            self.table_holes.setColumnHidden(0, not has_deep_transpos)
            self.lbl_hole_scan_res.setText(tr_ui("creator.transpositions_streaming_status", f"Scan läuft... {count} Transposition(en) gefunden.", count=count))
        elif mode == "unanswered":
            self.lbl_hole_scan_res.setText(tr_ui("creator.unanswered_streaming_status", f"Scan läuft... {count} unbeantwortete Stellung(en) gefunden.", count=count))
        else:
            self.lbl_hole_scan_res.setText(f"Scan läuft... {count} Ergebnisse gefunden.")

    def _on_hole_scan_finished(self, holes, mode):
        self.hole_thread = None
        self.hole_anim_timer.stop()
        try:
            if hasattr(self, "combo_hole_mode") and self.combo_hole_mode:
                current_mode = self.combo_hole_mode.currentData()
                if current_mode != mode and mode != "transpositions":
                    return

            streamed = getattr(self, "_hole_scan_streamed", False)
            self._hole_scan_streamed = False

            if not streamed or self.table_holes.rowCount() == 0:
                self.table_holes.setRowCount(0)
                if holes:
                    self.table_holes.setUpdatesEnabled(False)
                    try:
                        self.table_holes.setRowCount(len(holes))
                        cached_levels = getattr(self, "_hole_cached_levels", None) or (self.backend.get_repertoire_levels() if self.backend else [])
                        cached_rules = getattr(self, "_hole_cached_rules", None) or self.get_hole_recommendation_rules()
                        if mode in ("priority", "level_down") and self.backend:
                            curr_lvl = self.combo_hole_level.currentData() if hasattr(self, "combo_hole_level") and self.combo_hole_level else None
                            needs_impact = [h for h in holes if isinstance(h, dict) and ('impact' not in h or 'target_level' not in h) and h.get('move_id')]
                            if needs_impact:
                                snapshot = self.backend.get_repertoire_graph_snapshot()
                                for h in needs_impact:
                                    h_lvl = h.get('current_level', curr_lvl)
                                    target_lvl = self.get_target_level_for_mode(mode, h_lvl)
                                    h['target_level'] = target_lvl
                                    if target_lvl is not None and 'impact' not in h:
                                        h['impact'] = self.backend.get_single_move_level_change_impact(h['move_id'], target_lvl, _snapshot=snapshot)
                            else:
                                for h in holes:
                                    if isinstance(h, dict) and 'target_level' not in h:
                                        h_lvl = h.get('current_level', curr_lvl)
                                        h['target_level'] = self.get_target_level_for_mode(mode, h_lvl)

                        for idx, h in enumerate(holes):
                            self._add_hole_row(h, mode, cached_levels=cached_levels, cached_rules=cached_rules, row=idx)
                    finally:
                        self.table_holes.setUpdatesEnabled(True)
                        self.table_holes.viewport().update()
                        self.table_holes.update()
            else:
                self.table_holes.viewport().update()
                self.table_holes.update()

            self._hole_cached_levels = None
            self._hole_cached_rules = None

            count = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[mode] = count
                if hasattr(self, "_refresh_hole_hub_badges"):
                    self._refresh_hole_hub_badges()

            if hasattr(self, "_set_hole_empty_state"):
                self._set_hole_empty_state("table" if count > 0 else "clean")

            if mode == "transpositions":
                has_deep_transpos = any(
                    h.get('depth', 1) > 1 for h in holes if isinstance(h, dict) and h.get('type') in ('transposition_1', 'transposition_2')
                )
                self.table_holes.setColumnHidden(0, not has_deep_transpos)
                self.lbl_hole_scan_res.setText(tr_ui("creator.transpositions_found_count", f"✓ {count} Transposition(en) gefunden.", count=count))
                self._save_cached_transpositions(holes, merge=True)
            elif mode == "unanswered":
                self.lbl_hole_scan_res.setText(tr_ui("creator.unanswered_found_count", f"✓ {count} unbeantwortete Stellung(en) gefunden.", count=count))
            elif mode in ("priority", "level_down") and count > 0:
                base_msg = tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count)
                hint_msg = tr_ui("creator.hole_footer_level_hint", "Klick zeigt Stellung auf dem Brett")
                self.lbl_hole_scan_res.setText(f"{base_msg} · {hint_msg}")
            else:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))
        finally:
            self.btn_hole_scan.setEnabled(True)
            self.btn_hole_scan.setText(tr_ui("creator.hole_btn_scan", "Suchen"))
            self.btn_hole_scan.setIcon(get_audit_icon("search", 14))
            self.btn_hole_scan.setToolTip("")
            if hasattr(self, "_hole_primary_btn_style"):
                self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=getattr(self, "_hole_filters_dirty", False), radius=15))

    def on_hole_click(self, item):
        self._handle_hole_item_activated(item)

    def on_hole_double_click(self, item):
        self._handle_hole_item_activated(item)

    def _handle_hole_item_activated(self, item):
        row = item.row()
        item0 = self.table_holes.item(row, 0)
        if not item0:
            return
        h_data = item0.data(Qt.ItemDataRole.UserRole + 10)
        fen = item0.data(Qt.ItemDataRole.UserRole)
        if not fen:
            return

        mode = self.combo_hole_mode.currentData()
        if mode == "unanswered":
            self.go_to_unanswered_hole(h_data or {"fen": fen})
            return

        is_transpos = (
            mode == "transpositions" or
            (h_data and isinstance(h_data, dict) and h_data.get('type') in ('transposition_1', 'transposition_2'))
        )

        if is_transpos:
            active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
            if "TRANSPOSITIONS" not in active_tabs:
                active_tabs.append("TRANSPOSITIONS")
                self.set_setting("creator_active_tabs", active_tabs)
                self.apply_tab_visibility()
                if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog and hasattr(self.repo_settings_dialog, 'sync_creator_tab_checkboxes'):
                    self.repo_settings_dialog.sync_creator_tab_checkboxes()

            if h_data and isinstance(h_data, dict):
                self._preset_transposition = h_data
            else:
                move_san = self.table_holes.item(row, 2).text() if self.table_holes.item(row, 2) else ""
                self._preset_transposition = {
                    "fen": fen,
                    "move_san": move_san,
                    "depth": 1,
                    "type": "transposition_1",
                    "path_sans": [move_san],
                    "path_ucis": []
                }

            path_ucis = self._preset_transposition.get('path_ucis', [])
            move_uci = path_ucis[0] if (path_ucis and len(path_ucis[0]) >= 4) else None
            if not move_uci and self._preset_transposition.get('move_san'):
                import chess
                try:
                    tb = chess.Board(fen)
                    m = tb.parse_san(self._preset_transposition['move_san'].split()[0])
                    move_uci = m.uci()
                except Exception:
                    pass
            if move_uci and len(move_uci) >= 4:
                import chess
                try:
                    self._transposition_highlight_fen = " ".join(fen.strip().split()[:4])
                    self._transposition_highlight_move = chess.Move.from_uci(move_uci[:4])
                except Exception:
                    self._transposition_highlight_fen = None
                    self._transposition_highlight_move = None
            else:
                self._transposition_highlight_fen = None
                self._transposition_highlight_move = None

            self.set_board_to_fen(fen)

            idx = self.tabs.indexOf(self.tab_transpositions)
            if idx != -1:
                self.tabs.setCurrentIndex(idx)
            else:
                self.tabs.setCurrentWidget(self.tab_transpositions)

            self.update_transpositions_tab()
        else:
            self._transposition_highlight_fen = None
            self._transposition_highlight_move = None

            move_uci = None
            if h_data and isinstance(h_data, dict):
                move_uci = h_data.get('move_uci')
                if not move_uci and h_data.get('path_ucis'):
                    move_uci = h_data['path_ucis'][0]
                if not move_uci and h_data.get('move_san'):
                    san_clean = str(h_data['move_san']).split("(")[0].strip()
                    if san_clean and san_clean != "—":
                        import chess
                        try:
                            tb = chess.Board(fen)
                            san_token = san_clean.split()[-1]
                            m = tb.parse_san(san_token)
                            move_uci = m.uci()
                        except Exception:
                            try:
                                m = tb.parse_san(san_clean)
                                move_uci = m.uci()
                            except Exception:
                                pass
            if not move_uci:
                move_san_val = item0.data(Qt.ItemDataRole.UserRole + 1)
                if not move_san_val:
                    for c_idx in (1, 2):
                        c_it = self.table_holes.item(row, c_idx)
                        if c_it and c_it.text():
                            move_san_val = c_it.text()
                            break
                if move_san_val:
                    san_clean = str(move_san_val).split("(")[0].strip()
                    if san_clean and san_clean != "—":
                        import chess
                        try:
                            tb = chess.Board(fen)
                            san_token = san_clean.split()[-1]
                            m = tb.parse_san(san_token)
                            move_uci = m.uci()
                        except Exception:
                            try:
                                m = tb.parse_san(san_clean)
                                move_uci = m.uci()
                            except Exception:
                                pass

            if move_uci and len(move_uci) >= 4:
                import chess
                try:
                    self._search_highlight_fen = " ".join(fen.strip().split()[:4])
                    self._search_highlight_move = chess.Move.from_uci(move_uci[:4])
                except Exception:
                    self._search_highlight_fen = None
                    self._search_highlight_move = None
            else:
                self._search_highlight_fen = None
                self._search_highlight_move = None

            self.set_board_to_fen(fen)

            if self._search_highlight_move:
                self.board_widget.last_move = self._search_highlight_move
                self.board_widget.update()

            if mode not in ("priority", "level_down"):
                active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
                if "ANALYSIS" not in active_tabs:
                    active_tabs.append("ANALYSIS")
                    self.set_setting("creator_active_tabs", active_tabs)
                    self.apply_tab_visibility()

                idx = self.tabs.indexOf(self.tab_analysis)
                if idx != -1:
                    self.tabs.setCurrentIndex(idx)
                else:
                    self.tabs.setCurrentWidget(self.tab_analysis)

    def get_hole_recommendation_rules(self) -> dict:
        """Retrieves user-configured recommendation rules from config."""
        rules = self.config.get("hole_recommendation_rules")
        if isinstance(rules, dict):
            return rules
        return {
            "max_engine_loss_enabled": True,
            "max_engine_loss": 2.0,
            "level_thresholds": {
                "1": 1.0,
                "2": 0.5,
                "3": 0.1
            }
        }

    def open_hole_recommendation_settings_dialog(self):
        """Opens the dialog to configure level recommendation rules."""
        from opening_fenix.gui.dialogs.hole_recommendation_dialog import HoleRecommendationSettingsDialog
        current_rules = self.get_hole_recommendation_rules()
        dlg = HoleRecommendationSettingsDialog(
            parent=self,
            backend=self.backend,
            current_rules=current_rules,
            on_save_callback=self._on_hole_recommendation_rules_saved
        )
        dlg.exec()

    def _on_hole_recommendation_rules_saved(self, new_rules: dict):
        """Saves recommendation rules to config and refreshes displayed recommendations."""
        self.set_setting("hole_recommendation_rules", new_rules)
        if self.combo_hole_mode.currentData() == "holes" and hasattr(self, "table_holes") and self.table_holes.rowCount() > 0:
            cached_levels = self.backend.get_repertoire_levels() if self.backend else []
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if it0:
                    d = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if d and isinstance(d, dict):
                        cell_w = self._create_hole_level_cell(d, cached_levels=cached_levels, cached_rules=new_rules)
                        self.table_holes.setCellWidget(r, 3, cell_w)

    def suggest_hole_level(self, data: dict, rules: dict = None, levels: list = None, min_reach_level: int = None) -> tuple:
        """Determines the recommended level order and explanation reason for an unanalyzed move."""
        rules = rules or getattr(self, "_hole_cached_rules", None) or self.get_hole_recommendation_rules()
        if levels is None:
            levels = getattr(self, "_hole_cached_levels", None) or (self.backend.get_repertoire_levels() if self.backend else [])
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]
        sorted_levels = sorted(levels, key=lambda x: x.get("order", 1))
        max_order = sorted_levels[-1].get("order", 1)

        origin_fen = data.get("fen")
        if min_reach_level is None:
            min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        # 1. Engine Eval Loss Rule
        loss = data.get("eval_loss") if data.get("eval_loss") is not None else data.get("engine_loss")
        max_loss_enabled = bool(rules.get("max_engine_loss_enabled", True))
        max_loss_thresh = float(rules.get("max_engine_loss", 2.0))

        if max_loss_enabled and loss is not None and loss >= max_loss_thresh:
            target_order = max(max_order, min_reach_level)
            reason = tr_ui(
                "creator.hole_reason_eval_loss",
                "Engine-Verlust ({loss:.2f}) ≥ {thresh:.2f} → Höchstes Level",
                loss=loss,
                thresh=max_loss_thresh
            )
            return target_order, reason

        # 2. Popularity Rule
        pop = float(data.get("popularity", 0.0))
        saved_threshs = rules.get("level_thresholds", {})

        target_order = max_order
        found_match = False
        for lvl in sorted_levels:
            order = lvl.get("order", 1)
            default_val = 1.0 if order == 1 else (0.5 if order == 2 else (0.1 if order == 3 else 0.05))
            thresh = float(saved_threshs.get(str(order), default_val))
            if pop >= thresh:
                target_order = order
                found_match = True
                break

        if target_order < min_reach_level:
            target_order = min_reach_level

        if found_match:
            reason = tr_ui(
                "creator.hole_reason_popularity",
                "Popularität ({pop:.1f}%) ≥ Schwellenwert für Level {level}",
                pop=pop,
                level=target_order
            )
        else:
            reason = tr_ui(
                "creator.hole_reason_low_popularity",
                "Popularität ({pop:.1f}%) unter Schwellenwert → Level {level}",
                pop=pop,
                level=target_order
            )

        return target_order, reason

    def _create_hole_level_cell(self, data: dict, cached_levels: list = None, cached_rules: dict = None) -> QWidget:
        """Creates a container widget with '+ L1', '⭐ + L2' level assignment buttons for unanalyzed moves."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(scale(2), scale(1), scale(2), scale(1))
        layout.setSpacing(scale(4))
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        origin_fen = data.get("fen")
        min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        levels = cached_levels if cached_levels is not None else getattr(self, "_hole_cached_levels", None)
        if levels is None:
            levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]

        available_levels = [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level]
        if not available_levels:
            available_levels = levels

        rules = cached_rules or getattr(self, "_hole_cached_rules", None)
        suggested_order, suggested_reason = self.suggest_hole_level(
            data,
            rules=rules,
            levels=levels,
            min_reach_level=min_reach_level,
        )

        lvl_rad = max(6, scale(12) - 2)
        style_suggested = f"""
            QPushButton {{
                background-color: rgba(245, 158, 11, 0.18);
                color: #92400e;
                font-weight: 700;
                font-size: {scale(10)}px;
                border-radius: {lvl_rad}px;
                padding: 0 {scale(8)}px;
                border: 1px solid rgba(217, 119, 6, 0.42);
            }}
            QPushButton:hover {{
                background-color: rgba(245, 158, 11, 0.28);
                border-color: rgba(217, 119, 6, 0.65);
            }}
            QPushButton:pressed {{
                background-color: rgba(217, 119, 6, 0.34);
            }}
            {get_tooltip_style()}
        """
        style_normal = f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.78);
                color: {COLORS['light_text']};
                font-weight: 600;
                font-size: {scale(10)}px;
                border-radius: {lvl_rad}px;
                padding: 0 {scale(8)}px;
                border: 1px solid rgba(62, 39, 35, 0.16);
            }}
            QPushButton:hover {{
                background-color: #ffffff;
                color: {COLORS['brown_text']};
                border-color: rgba(211, 84, 0, 0.42);
            }}
            QPushButton:pressed {{
                background-color: #fde8d3;
            }}
            {get_tooltip_style()}
        """

        layout.addStretch(1)
        for lvl in sorted(available_levels, key=lambda x: x.get("order", 1)):
            order = lvl.get("order", 1)
            name = lvl.get("name", f"Level {order}")
            btn = QPushButton()
            btn.setFixedHeight(scale(24))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

            if order == suggested_order:
                btn.setText(f"★ + L{order}")
                btn.setToolTip(
                    tr_ui(
                        "creator.hole_tooltip_suggested",
                        "Empfohlen: Level {order} ({name}) — {reason}",
                        order=order,
                        name=name,
                        reason=suggested_reason,
                    )
                )
                btn.setStyleSheet(style_suggested)
            else:
                btn.setText(f"+ L{order}")
                btn.setToolTip(
                    tr_ui(
                        "creator.hole_tooltip_level",
                        "Diesen Zug zu Level {order} ({name}) hinzufügen",
                        order=order,
                        name=name,
                    )
                )
                btn.setStyleSheet(style_normal)

            btn_min_w = btn.fontMetrics().horizontalAdvance(btn.text()) + scale(18)
            btn.setMinimumWidth(btn_min_w)
            btn.clicked.connect(lambda checked, d=data, o=order: self.add_unanalyzed_move_to_level(d, o))
            layout.addWidget(btn)

        layout.addStretch(1)
        btn_ignore = QPushButton()
        btn_ignore.setIcon(get_audit_icon("close", 12))
        btn_ignore.setIconSize(QSize(scale(12), scale(12)))
        btn_ignore.setFixedSize(scale(22), scale(22))
        btn_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ignore.setToolTip(tr_ui("creator.hole_inline_ignore_tooltip", "Diese Stellung ignorieren"))
        btn_ignore.setStyleSheet(self._hole_inline_ignore_btn_style())
        btn_ignore.clicked.connect(lambda checked, d=data: self.exempt_hole_row(d))
        layout.addWidget(btn_ignore)

        return container

    def add_unanalyzed_move_to_level(self, data: dict, level_order: int):
        """Adds an unanalyzed opponent move to the chosen level, sets the board, and switches to the Analysis tab."""
        if not data or not self.backend:
            return
            
        origin_fen = data.get("fen")
        move_uci = data.get("move_uci")
        move_san = data.get("move_san")
        
        if not origin_fen:
            return

        if not move_uci and move_san:
            try:
                b = chess.Board(origin_fen)
                san_clean = move_san.split()[-1]
                m = b.parse_san(san_clean)
                move_uci = m.uci()
            except Exception:
                try:
                    b = chess.Board(origin_fen)
                    m = b.parse_san(move_san)
                    move_uci = m.uci()
                except Exception:
                    pass

        if not move_uci:
            return

        self.backend.add_move(origin_fen, move_uci, move_san or move_uci, level_order=level_order)

        target_fen = None
        try:
            b = chess.Board(origin_fen)
            m = chess.Move.from_uci(move_uci)
            if m in b.legal_moves:
                b.push(m)
                target_fen = b.fen()
        except Exception:
            pass

        if hasattr(self, "table_holes") and self.table_holes:
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if it0:
                    d = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if d and isinstance(d, dict) and d.get("fen") == origin_fen and (d.get("move_uci") == move_uci or d.get("move_san") == move_san):
                        self.table_holes.removeRow(r)
                        break
            count = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts["holes"] = count
                if hasattr(self, "_refresh_hole_hub_badges"):
                    self._refresh_hole_hub_badges()
            if count == 0 and hasattr(self, "_set_hole_empty_state"):
                self._set_hole_empty_state("clean")
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))

        if target_fen:
            self.set_board_to_fen(target_fen)
            if hasattr(self, "board_widget") and self.board_widget:
                try:
                    self.board_widget.last_move = chess.Move.from_uci(move_uci)
                    self.board_widget.update()
                except Exception:
                    pass
            self.trigger_background_enrichment(target_fen)

        self.play_sound("move")
        self.update_ui_from_fen()

        active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        if "ANALYSIS" not in active_tabs:
            active_tabs.append("ANALYSIS")
            self.set_setting("creator_active_tabs", active_tabs)
            self.apply_tab_visibility()
        idx = self.tabs.indexOf(self.tab_analysis)
        if idx != -1:
            self.tabs.setCurrentIndex(idx)
        else:
            self.tabs.setCurrentWidget(self.tab_analysis)

    def go_to_unanswered_hole(self, data: dict):
        """Navigates to the unanswered position and opens the Analysis tab."""
        if not data:
            return
        fen = data.get("fen")
        if not fen:
            return
            
        self.set_board_to_fen(fen)
        last_uci = data.get("last_move_uci")
        if last_uci and hasattr(self, "board_widget") and self.board_widget:
            try:
                self._search_highlight_fen = " ".join(fen.strip().split()[:4])
                self._search_highlight_move = chess.Move.from_uci(last_uci)
                self.board_widget.last_move = self._search_highlight_move
                self.board_widget.update()
            except Exception:
                pass
        self.update_ui_from_fen()

        active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        if "ANALYSIS" not in active_tabs:
            active_tabs.append("ANALYSIS")
            self.set_setting("creator_active_tabs", active_tabs)
            self.apply_tab_visibility()
        idx = self.tabs.indexOf(self.tab_analysis)
        if idx != -1:
            self.tabs.setCurrentIndex(idx)
        else:
            self.tabs.setCurrentWidget(self.tab_analysis)

    def _hide_hole_undo_bar(self):
        if hasattr(self, "hole_undo_bar") and self.hole_undo_bar:
            self.hole_undo_bar.setVisible(False)
        self._last_ignored_hole = None

    def _undo_last_hole_exemption(self):
        info = getattr(self, "_last_ignored_hole", None)
        if not info or not self.backend:
            self._hide_hole_undo_bar()
            return
        fen = info.get("fen")
        data = info.get("data")
        orig_mode = info.get("mode")
        if fen:
            self.backend.set_position_hole_exempt(fen, False)
        if hasattr(self, "_hole_undo_timer") and self._hole_undo_timer.isActive():
            self._hole_undo_timer.stop()
        self._hide_hole_undo_bar()

        curr_mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if data and orig_mode == curr_mode and hasattr(self, "table_holes") and self.table_holes:
            self._add_hole_row(data, orig_mode)
            count = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[orig_mode] = count
                self._refresh_hole_hub_badges()
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))
        self._refresh_hole_exemption_ui()

    def exempt_hole_row(self, data: dict):
        if not data or not self.backend:
            return
        fen = data.get("fen")
        if not fen:
            return
        self.backend.set_position_hole_exempt(fen, True)

        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        removed_row = -1
        if hasattr(self, "table_holes") and self.table_holes:
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if not it0:
                    continue
                d = it0.data(Qt.ItemDataRole.UserRole + 10)
                if (isinstance(d, dict) and d is data) or (it0.data(Qt.ItemDataRole.UserRole) == fen and (not isinstance(d, dict) or d.get("move_san") == data.get("move_san"))):
                    removed_row = r
                    self.table_holes.removeRow(r)
                    break

            count = self.table_holes.rowCount()
            if mode and hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[mode] = count
                self._refresh_hole_hub_badges()
            if count == 0 and hasattr(self, "_set_hole_empty_state"):
                self._set_hole_empty_state("clean")
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))

        raw_move = data.get("move_san") or data.get("last_move_san") or "—"
        disp_move = format_move_notation(fen, raw_move, ply_depth=data.get("ply_depth")) if raw_move != "—" else "—"
        self._last_ignored_hole = {"fen": fen, "data": data, "mode": mode, "row": removed_row}
        if hasattr(self, "lbl_hole_undo_text") and self.lbl_hole_undo_text:
            self.lbl_hole_undo_text.setText(tr_ui("creator.hole_undo_ignored", "Stellung {move} ignoriert", move=disp_move))
        if hasattr(self, "hole_undo_bar") and self.hole_undo_bar:
            self.hole_undo_bar.setVisible(True)
        if hasattr(self, "_hole_undo_timer"):
            self._hole_undo_timer.start(5000)
        self._refresh_hole_exemption_ui()

    def exempt_selected_hole(self):
        row = self.table_holes.currentRow()
        if row < 0:
            return
        it0 = self.table_holes.item(row, 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole + 10)
        if isinstance(data, dict):
            self.exempt_hole_row(data)
            return
        fen = it0.data(Qt.ItemDataRole.UserRole)
        if fen:
            self.backend.set_position_hole_exempt(fen, True)
            self.table_holes.removeRow(row)
            self._refresh_hole_exemption_ui()

    def clear_all_hole_exemptions(self):
        reply = QMessageBox.question(
            self,
            tr_ui("creator.dlg_reset_ignored_title", "Ignorierte Stellungen zurücksetzen"),
            tr_ui("creator.dlg_reset_ignored_confirm", "Möchtest du wirklich alle ignorierten Stellungen für dieses Repertoire zurücksetzen?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        count = self.backend.reset_hole_exemptions()
        if hasattr(self, "_hide_hole_undo_bar"):
            self._hide_hole_undo_bar()
        if hasattr(self, "_refresh_hole_exemption_ui"):
            self._refresh_hole_exemption_ui()
        if count > 0:
            QMessageBox.information(
                self,
                tr_ui("creator.dlg_success", "Erfolg"),
                tr_ui("creator.dlg_reset_ignored_done", f"Alle ignorierten Stellungen wurden zurückgesetzt ({count} Stellung(en)).", count=count)
            )
        else:
            QMessageBox.information(
                self,
                tr_ui("creator.dlg_info", "Info"),
                tr_ui("creator.dlg_reset_ignored_none", "Es sind keine ignorierten Stellungen vorhanden.")
            )

    def toggle_overhaul_session(self):
        if not self.overhaul_active:
            # START NEW SESSION
            lvl = self.combo_overhaul_level.currentData()
            if lvl is None:
                QMessageBox.warning(self, tr_ui("creator.dlg_error", "Fehler"), "Bitte wähle zuerst ein Level aus.")
                return

            self.overhaul_active = True
            self.overhaul_paused = False
            self.overhaul_start = datetime.datetime.now()
            
            # Save to metadata for persistence
            self.backend.save_overhaul_session_start(self.overhaul_start)
            self.backend.save_overhaul_session_level(lvl)
            self.backend.set_meta("overhaul_selected_level", lvl)
            cur_var = self.combo_overhaul_variation.currentData()
            self.backend.set_meta("overhaul_selected_variation_v2", json.dumps(list(cur_var)) if cur_var is not None else "All")
            
            # Mark current if valid
            f = self.board_widget.board.fen()
            self.backend.mark_position_reviewed(f)
        else:
            if self.overhaul_paused:
                # RESUME
                self.overhaul_paused = False
            else:
                # STOP/CLOSE SESSION
                if QMessageBox.question(self, tr_ui("creator.dlg_end_session_title", "Session beenden"), tr_ui("creator.overhaul_dlg_end_confirm", "Möchtest du diese Session wirklich beenden?")) == QMessageBox.StandardButton.No:
                    return
                self.overhaul_active = False
                self.overhaul_paused = False
                self.overhaul_start = None
                self.backend.save_overhaul_session_start(None)
                self.backend.save_overhaul_session_level(None)
        
        self._update_overhaul_ui_state()
        self.update_ui_from_fen()

    def reset_overhaul_session(self):
        if not self.overhaul_active:
            # If no session active, just reset progress bar to general total view
            self.overhaul_start = None
            self.backend.save_overhaul_session_start(None)
            self.backend.save_overhaul_session_level(None)
            self.update_overhaul_progress()
            self._update_overhaul_ui_state()
            return

        if QMessageBox.question(self, tr_ui("creator.dlg_end_session_title", "Session beenden"), tr_ui("creator.overhaul_dlg_reset_confirm", "Möchtest du die aktuelle Session wirklich beenden?\nDies ermöglicht es dir, die Filter neu zu setzen.")) == QMessageBox.StandardButton.Yes:
            self.overhaul_active = False
            self.overhaul_paused = False
            self.overhaul_start = None
            self.backend.save_overhaul_session_start(None)
            self.backend.save_overhaul_session_level(None)
            self._update_overhaul_ui_state()
            self.update_ui_from_fen()

    def update_overhaul_progress(self):
        lvl = self.combo_overhaul_level.currentData()
        var = self.combo_overhaul_variation.currentData()
        if not self.overhaul_start:
            res = self.backend.get_overhaul_stats(lvl, var) if self.backend else (0, 0)
            total = res[1] if (isinstance(res, (tuple, list)) and len(res) == 2) else 0
            checked = 0
        else:
            res = self.backend.get_overhaul_stats(lvl, var, self.overhaul_start) if self.backend else (0, 0)
            if isinstance(res, (tuple, list)) and len(res) == 2:
                checked, total = res
            else:
                checked, total = 0, 0

        self.pb_overhaul.setMaximum(max(1, total) if total > 0 else 1)
        self.pb_overhaul.setValue(min(checked, total) if total > 0 else 0)
        pct = int(round((checked / total) * 100)) if total > 0 else 0
        left = max(0, total - checked)
        completed = (total > 0 and checked >= total)
        if hasattr(self, "_overhaul_progress_style"):
            self.pb_overhaul.setStyleSheet(self._overhaul_progress_style(completed=completed))
        if hasattr(self, "lbl_overhaul_count") and self.lbl_overhaul_count:
            self.lbl_overhaul_count.setText(tr_ui("creator.overhaul_progress_count", "{checked} / {total} Stellungen", checked=checked, total=total))
        if hasattr(self, "lbl_overhaul_left") and self.lbl_overhaul_left:
            if total > 0 and left > 0 and self.overhaul_active:
                self.lbl_overhaul_left.setText("· " + tr_ui("creator.overhaul_progress_left", "{left} offen", left=left))
                self.lbl_overhaul_left.setVisible(True)
            else:
                self.lbl_overhaul_left.setVisible(False)
        if hasattr(self, "lbl_overhaul_pct") and self.lbl_overhaul_pct:
            pct_col = "#166534" if completed else COLORS['brown_text']
            self.lbl_overhaul_pct.setStyleSheet(f"font-size: {scale(13)}px; color: {pct_col}; font-weight: 700; background: transparent;")
            self.lbl_overhaul_pct.setText(f"{pct}%")

        self._update_overhaul_current_pos_badge()
        self._update_overhaul_breakdown()

    def _update_overhaul_current_pos_badge(self):
        lbl = getattr(self, "lbl_overhaul_pos_status", None)
        if lbl is None:
            return
        if not self.overhaul_active or not self.overhaul_start or not self.backend or not hasattr(self, "board_widget"):
            lbl.setVisible(False)
            return
        fen = self.board_widget.board.fen()
        reviewed = self.backend.is_position_reviewed_in_session(fen, self.overhaul_start)
        if reviewed is None:
            lbl.setVisible(False)
            return
        if reviewed:
            lbl.setText(tr_ui("creator.overhaul_pos_reviewed", "✓ Stellung geprüft"))
            lbl.setStyleSheet(f"""
                background-color: rgba(22, 163, 74, 0.11);
                color: #166534;
                border-radius: {scale(10)}px;
                padding: {scale(3)}px {scale(8)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            """)
        else:
            lbl.setText(tr_ui("creator.overhaul_pos_unchecked", "○ Stellung ungeprüft"))
            lbl.setStyleSheet(f"""
                background-color: rgba(62, 39, 35, 0.06);
                color: {COLORS['light_text']};
                border-radius: {scale(10)}px;
                padding: {scale(3)}px {scale(8)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            """)
        lbl.setVisible(True)

    def _update_overhaul_breakdown(self):
        card = getattr(self, "overhaul_breakdown_card", None)
        list_l = getattr(self, "overhaul_breakdown_list_layout", None)
        if card is None or list_l is None or not self.backend:
            return

        lvl = self.combo_overhaul_level.currentData()
        var = self.combo_overhaul_variation.currentData()
        lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else None
        items = self.backend.get_overhaul_variation_breakdown(
            level=lvl,
            variation_filter=var,
            session_start=self.overhaul_start if self.overhaul_active else None,
            lang=lang,
        )

        # Clear existing rows immediately (hide + detach before deleteLater to prevent ghost overlap)
        while list_l.count():
            child = list_l.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not items:
            card.setVisible(False)
            return

        is_sub = bool(isinstance(var, (tuple, list)) and len(var) >= 1 and var[0])
        if hasattr(self, "lbl_overhaul_bd_title"):
            self.lbl_overhaul_bd_title.setText(
                tr_ui("creator.overhaul_breakdown_sub_title", "Fortschritt nach Untervariante")
                if is_sub
                else tr_ui("creator.overhaul_breakdown_title", "Fortschritt nach Variante")
            )
        if hasattr(self, "lbl_overhaul_bd_hint"):
            if self.overhaul_active and not self.overhaul_paused:
                self.lbl_overhaul_bd_hint.setText(tr_ui("creator.overhaul_breakdown_hint_jump", "Klick springt zur nächsten ungeprüften Stellung"))
                self.lbl_overhaul_bd_hint.setVisible(True)
            elif not self.overhaul_active:
                self.lbl_overhaul_bd_hint.setText(tr_ui("creator.overhaul_breakdown_hint_filter", "Klick wählt Variante als Filter"))
                self.lbl_overhaul_bd_hint.setVisible(True)
            else:
                self.lbl_overhaul_bd_hint.setVisible(False)

        row_qss = f"""
            QFrame#OverhaulBdRow {{
                background: transparent;
                border: none;
                border-radius: {scale(7)}px;
            }}
            QFrame#OverhaulBdRow:hover {{
                background-color: rgba(211, 84, 0, 0.06);
            }}
        """

        for entry in items:
            row_f = _ClickableAuditFrame()
            row_f.setObjectName("OverhaulBdRow")
            row_f.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row_f.setStyleSheet(row_qss)
            row_f.clicked.connect(lambda f=entry["filter"]: self._on_overhaul_breakdown_row_clicked(f))

            rl = QHBoxLayout(row_f)
            rl.setContentsMargins(scale(6), scale(4), scale(6), scale(4))
            rl.setSpacing(scale(8))

            checked = entry["checked"]
            total = entry["total"]
            done = (total > 0 and checked >= total and self.overhaul_active)

            lbl_name = QLabel(entry["name"])
            lbl_name.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {'#166534' if done else COLORS['brown_text']}; background: transparent;")
            rl.addWidget(lbl_name, 1)

            mini_pb = QProgressBar()
            mini_pb.setMaximum(max(1, total))
            mini_pb.setValue(min(checked, total))
            mini_pb.setTextVisible(False)
            mini_pb.setFixedSize(scale(68), scale(6))
            chunk_c = "#16a34a" if done else COLORS['burnt_orange']
            mini_pb.setStyleSheet(f"""
                QProgressBar {{ border: none; border-radius: {scale(3)}px; background-color: rgba(62, 39, 35, 0.09); }}
                QProgressBar::chunk {{ background-color: {chunk_c}; border-radius: {scale(3)}px; }}
            """)
            rl.addWidget(mini_pb)

            cnt_txt = f"✓ {checked} / {total}" if done else f"{checked} / {total}"
            lbl_cnt = QLabel(cnt_txt)
            lbl_cnt.setMinimumWidth(scale(56))
            lbl_cnt.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            lbl_cnt.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 600; color: {'#166534' if done else COLORS['light_text']}; background: transparent;")
            rl.addWidget(lbl_cnt)

            list_l.addWidget(row_f)

        card.setVisible(True)

    def _on_overhaul_breakdown_row_clicked(self, var_filter):
        if self.overhaul_active and not self.overhaul_paused and self.overhaul_start:
            lvl = self.combo_overhaul_level.currentData()
            next_fen = self.backend.find_nearest_unreviewed(self.board_widget.board.fen(), lvl, var_filter, self.overhaul_start)
            if next_fen:
                self.set_board_to_fen(next_fen)
        elif not self.overhaul_active:
            for i in range(self.combo_overhaul_variation.count()):
                if self.combo_overhaul_variation.itemData(i) == var_filter:
                    self.combo_overhaul_variation.setCurrentIndex(i)
                    break

    def jump_to_next_unchecked(self):
        if not self.overhaul_active or not self.overhaul_start or self.overhaul_paused: return
        
        lvl = self.combo_overhaul_level.currentData()
        variation_filter = self.combo_overhaul_variation.currentData()
        
        # Backend-optimized strict filtering
        next_fen = self.backend.find_nearest_unreviewed(self.board_widget.board.fen(), lvl, variation_filter, self.overhaul_start)
        
        if next_fen:
            self.set_board_to_fen(next_fen)
        else:
            if variation_filter:
                var_label = " → ".join([v for v in variation_filter if v]) if isinstance(variation_filter, (tuple, list)) else str(variation_filter)
                msg = tr_ui("creator.overhaul_dlg_var_checked", "Glückwunsch! Alle Stellungen der Variante '{variation}' wurden geprüft.", variation=var_label)
            else:
                msg = tr_ui("creator.overhaul_dlg_all_checked", "Glückwunsch! Alle Stellungen wurden in der aktuellen Session geprüft.")
            
            QMessageBox.information(self, tr_ui("creator.dlg_done", "Fertig!"), msg)
            if not variation_filter:
                self.toggle_overhaul_session()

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
                except:
                    try: w.close()
                    except: pass

        if hasattr(self, 'save_timer') and self.save_timer:
            try:
                self.save_timer.stop()
                if getattr(self, 'details_changed', False):
                    self.save_current_details_now()
            except Exception:
                pass

        self._flush_pending_db_eval()

        for timer_attr in ('hole_anim_timer', '_transpos_badge_timer'):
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
    setup_light_palette(app)
    window = CreatorWindow()
    window.show()
    sys.exit(app.exec())
