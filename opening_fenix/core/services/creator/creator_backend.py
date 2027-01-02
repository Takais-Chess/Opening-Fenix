import datetime
import collections
from typing import Optional

import chess
import chess.pgn
from sqlalchemy import text

from opening_fenix.core.models import (
    DatabaseManager, Position, Move, RepertoireMove, Metadata,
)
from opening_fenix.core.db.database import commit_with_retry
from opening_fenix.core.utils import (
    get_user_dir,  # noqa: F401
    get_repertoire_db_path, get_repertoire_dir, initialize_repertoire_assets,
    combine_comments, natural_sort_key,
)


def _cb_get_user_dir():
    from opening_fenix.core.services.creator import creator_backend as _cb
    return _cb.get_user_dir()

from opening_fenix.core.services.creator.move_editor_mixin import MoveEditorMixin
from opening_fenix.core.services.creator.transposition_mixin import TranspositionMixin
from opening_fenix.core.services.creator.level_mixin import LevelMixin
from opening_fenix.core.services.creator.diagnostic_mixin import DiagnosticMixin, LocalizedExporter  # noqa: F401


class CreatorBackend(MoveEditorMixin, TranspositionMixin, LevelMixin, DiagnosticMixin):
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
        self._active_path_parent_cache = None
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
            if getattr(self, "_skip_full_cache_clear_on_commit", False):
                self._export_graph_cache = None
                self._structure_tree_cache.clear()
                return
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
            self._active_path_parent_cache = None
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
            CloudSyncManager.instance().schedule_background_push(delay_ms=15000, scopes={"repertoires"}, max_wait_ms=180000)
        except Exception:
            pass

    def invalidate_position_cache(self, *fens):
        """Invalidates cached UI entries only for the given FEN(s) instead of wiping all caches."""
        for fen in fens:
            if not fen:
                continue
            clean_fen = " ".join(fen.strip().split()[:4])
            if not clean_fen:
                continue
            self._ui_cache.pop(f"pos_data_{clean_fen}", None)
            cand_prefix = f"cand_moves_{clean_fen}"
            stale_keys = [k for k in self._ui_cache if k == cand_prefix or k.startswith(cand_prefix + " ")]
            for k in stale_keys:
                self._ui_cache.pop(k, None)
        self._outgoing_transpositions_cache = {}
        self._reachable_ids_cache = {}
        self._export_graph_cache = None
        self._structure_tree_cache = {}
        try:
            from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
            CloudSyncManager.instance().schedule_background_push(delay_ms=15000, scopes={"repertoires"}, max_wait_ms=180000)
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
            "is_explanatory_comment": bool(getattr(pos, "is_explanatory_comment", False)),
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
        except Exception:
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

    def _ensure_active_path_parent_cache(self):
        if self._active_path_parent_cache is not None:
            return self._active_path_parent_cache

        import heapq
        import chess
        clean_root = " ".join(chess.STARTING_FEN.split()[:4])
        root_pos_id = self._get_pos_id_by_fen(clean_root)
        if not root_pos_id:
            self._active_path_parent_cache = (None, None, {})
            return self._active_path_parent_cache

        root_pos = self.session.get(Position, root_pos_id)
        root_fen = root_pos.fen if root_pos else clean_root

        rows = (
            self.session.query(
                Move.from_position_id,
                Move.to_position_id,
                Move.uci,
                Move.priority_score,
                RepertoireMove.level,
            )
            .join(RepertoireMove, Move.id == RepertoireMove.move_id)
            .filter(RepertoireMove.is_active == True)
            .all()
        )
        adj = collections.defaultdict(list)
        for fid, tid, uci, prio, lvl in rows:
            if tid is not None:
                adj[fid].append((tid, uci, prio or 0.0, lvl if lvl is not None else 1))

        best_cost = {root_pos_id: (0, 0, 0.0)}
        parent_map = {}
        pq = [(0, 0, 0.0, root_pos_id)]
        while pq:
            b_lvl, depth, neg_prio, u = heapq.heappop(pq)
            cost = (b_lvl, depth, neg_prio)
            if cost > best_cost.get(u, (float("inf"), float("inf"), float("inf"))):
                continue
            for v, uci, prio, e_lvl in adj.get(u, ()):
                ncost = (max(b_lvl, e_lvl), depth + 1, neg_prio - prio)
                if ncost < best_cost.get(v, (float("inf"), float("inf"), float("inf"))):
                    best_cost[v] = ncost
                    parent_map[v] = (u, uci)
                    heapq.heappush(pq, (*ncost, v))

        self._active_path_parent_cache = (root_pos_id, root_fen, parent_map)
        return self._active_path_parent_cache

    def get_path_to_fen(self, fen):
        if not self.session or not fen: return None, []
        clean_fen = " ".join(fen.strip().split()[:4])
        cache_key = f"path_{clean_fen}"
        cached = self._ui_cache.get(cache_key)
        if cached is not None:
            return cached[0], list(cached[1])
        pos_id = self._get_pos_id_by_fen(clean_fen)
        if not pos_id: return None, []

        # Prefer active, root-reachable path first so navigation never detours through inactive branches
        root_id, root_fen, parent_map = self._ensure_active_path_parent_cache()
        if root_id is not None:
            if pos_id == root_id:
                self._ui_cache[cache_key] = (root_fen, ())
                return root_fen, []
            if pos_id in parent_map:
                active_path = []
                curr = pos_id
                seen = {curr}
                while curr != root_id and curr in parent_map:
                    prev_id, uci = parent_map[curr]
                    active_path.append(uci)
                    if prev_id in seen:
                        break
                    seen.add(prev_id)
                    curr = prev_id
                if curr == root_id:
                    active_path.reverse()
                    self._ui_cache[cache_key] = (root_fen, tuple(active_path))
                    return root_fen, active_path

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
                "v1_inherited": False, "v2_inherited": False, "v3_inherited": False,
                "is_explanatory_comment": False}
        if not pos: 
            self._ui_cache[cache_key] = data
            return data

        data["id"] = pos.id
        data["comment"] = pos.comment or ""
        data["is_explanatory_comment"] = bool(getattr(pos, "is_explanatory_comment", False))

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
            except Exception:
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
            CloudSyncManager.instance().schedule_background_push(delay_ms=15000, scopes={"repertoires"}, max_wait_ms=180000)
        except Exception:
            pass
        if key == "color":
            self._ui_cache.pop("__repo_color__", None)

    def is_branch_fully_reviewed(self, pos_id, session_start, level=None):
        """
        Checks if a position and all its reachable repertoire descendants at or
        within the given level (default 99 = all levels) have been reviewed in
        the current session using a cached graph and memoized lookup.
        Automatically invalidated via clear_cache() when positions or moves change.
        """
        if not self.session or not session_start or not pos_id:
            return False

        eff_level = 99 if level is None else int(level)
        if isinstance(session_start, str):
            try:
                session_dt = datetime.datetime.fromisoformat(session_start)
            except ValueError:
                session_dt = session_start
        else:
            session_dt = session_start
        session_iso = session_dt.isoformat() if hasattr(session_dt, "isoformat") else str(session_dt)
        cache_key = ("branch_reviewed", pos_id, session_iso, eff_level)
        if cache_key in self._ui_cache:
            return self._ui_cache[cache_key]

        try:
            graph_key = ("overhaul_review_graph", session_iso, eff_level)
            if graph_key not in self._ui_cache:
                unreviewed_rows = (
                    self.session.query(Position.id)
                    .filter(
                        (Position.last_overhaul_review.is_(None))
                        | (Position.last_overhaul_review < session_dt)
                    )
                    .all()
                )
                unreviewed_ids = {r[0] for r in unreviewed_rows}

                edge_rows = self.session.execute(
                    text("""
                        SELECT m.from_position_id, m.to_position_id
                        FROM moves m
                        INNER JOIN repertoire_moves rm ON m.id = rm.move_id
                        WHERE rm.is_active = 1 AND COALESCE(rm.level, 1) <= :level
                    """),
                    {"level": eff_level}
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



    def get_hole_exemption_count(self, mode=None) -> int:
        if not self.session:
            return 0
        try:
            from opening_fenix.core.services.hole_finder_service import parse_exempt_modes
            rows = self.session.query(Position.hole_exempt_modes, Position.is_hole_exempt).all()
            if mode:
                return sum(1 for raw, flag in rows if mode in parse_exempt_modes(raw, bool(flag)))
            return sum(1 for raw, flag in rows if parse_exempt_modes(raw, bool(flag)))
        except Exception:
            return 0

    def reset_hole_exemptions(self, mode=None):
        if not self.session:
            return 0
        from opening_fenix.core.services.hole_finder_service import parse_exempt_modes
        positions = self.session.query(Position).all()
        count = 0
        for pos in positions:
            modes = parse_exempt_modes(pos.hole_exempt_modes, bool(pos.is_hole_exempt))
            if not modes:
                continue
            if mode is None:
                pos.hole_exempt_modes = ""
                pos.is_hole_exempt = False
                count += 1
            elif mode in modes:
                modes.discard(mode)
                pos.hole_exempt_modes = ",".join(sorted(modes))
                pos.is_hole_exempt = bool(modes)
                count += 1
        if count > 0:
            self.session.commit()
            self.clear_cache()
        return count

    def set_position_hole_exempt(self, fen, exempt, mode=None):
        if not self.session:
            return
        from opening_fenix.core.services.hole_finder_service import parse_exempt_modes
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self.session.query(Position).filter(Position.fen.op('GLOB')(clean_fen + "*")).first()
        if not pos:
            return
        modes = parse_exempt_modes(pos.hole_exempt_modes, bool(pos.is_hole_exempt))
        if mode:
            if exempt:
                modes.add(mode)
            else:
                modes.discard(mode)
            pos.hole_exempt_modes = ",".join(sorted(modes))
            pos.is_hole_exempt = bool(modes)
        else:
            if exempt:
                modes.update(("holes", "unanswered", "transpositions"))
                pos.hole_exempt_modes = ",".join(sorted(modes))
                pos.is_hole_exempt = True
            else:
                pos.hole_exempt_modes = ""
                pos.is_hole_exempt = False
        self.session.commit()
        self.clear_cache(graph_changed=False)

    def set_position_explanatory_comment(self, fen: str, is_explanatory: bool) -> bool:
        if not self.session or not fen:
            return False
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self.session.query(Position).filter(Position.fen.op('GLOB')(clean_fen + "*")).first()
        if not pos:
            return False
        pos.is_explanatory_comment = bool(is_explanatory)
        self.session.commit()
        self.clear_cache(graph_changed=False)
        return True


