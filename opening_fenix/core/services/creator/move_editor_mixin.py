import heapq
import json
import io
import collections
import unicodedata

import chess
import chess.pgn
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from opening_fenix.core.models import (
    Position, Move, RepertoireMove, RepertoireLevel,
    Metadata, LichessData, MovePriority,
)
from opening_fenix.core.db.database import commit_with_retry
from opening_fenix.core.data_tools import (
    calculate_local_priority_scores,
)
from opening_fenix.core.utils import (
    get_multilingual_comment_dict, format_multilingual_comment,
    natural_sort_key,
    clean_comment_parentheses,
)


def _cb_get_user_dir():
    from opening_fenix.core.services.creator import creator_backend as _cb
    return _cb.get_user_dir()


class MoveEditorMixin:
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
            except Exception:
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


    def _has_standard_chess_root(self) -> bool:
        if not self.session:
            return False
        return self.session.query(Position.id).filter(
            Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
        ).first() is not None

    def update_move_level(self, move_id, level_order):
        if not self.session: return
        move = self.session.get(Move, move_id)
        if not move: return
        rep_move = self.session.query(RepertoireMove).filter_by(move_id=move.id).first()
        old_level = rep_move.level if rep_move else None
        if not rep_move:
            rep_move = RepertoireMove(move_id=move.id, level=level_order)
            self.session.add(rep_move)
        else:
            rep_move.level = level_order
        
        self.session.flush()
        self._last_cascade_trace = []
        if self._has_standard_chess_root():
            from opening_fenix.core.services.repair_service import reconcile_repertoire_levels
            is_promotion = (old_level is not None and level_order < old_level)
            reconcile_repertoire_levels(
                self.session,
                fix_isolated=True,
                promote_move_ids=[move.id] if is_promotion else None,
                forced_follow_pos_ids=[move.to_position_id] if is_promotion and move.to_position_id else None,
                auto_commit=False,
            )
        else:
            # Synthetic non-chess test graph fallback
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
        Forcefully sets the level of a move and all its descendants, protecting
        shared transpositions that remain reachable at a stronger level from outside.
        """
        if not self.session: return
        move = self.session.get(Move, move_id)
        if not move: return
        
        rep_move = self.session.query(RepertoireMove).filter_by(move_id=move.id).first()
        old_level = rep_move.level if rep_move else None
        is_promotion = (old_level is not None and level_order < old_level)

        has_root = self._has_standard_chess_root()
        protected_pos_ids = set()
        if has_root and not is_promotion:
            from opening_fenix.core.services.repair_service import compute_active_path_levels
            graph = compute_active_path_levels(self.session)
            # Collect edges inside the strong-update cone starting at `move`
            cone_mids = {move.id}
            cone_q = collections.deque([move.to_position_id] if move.to_position_id else [])
            cone_vis = {move.to_position_id} if move.to_position_id else set()
            while cone_q:
                pid = cone_q.popleft()
                for omid in graph["active_out"].get(pid, ()):
                    if omid not in cone_mids:
                        cone_mids.add(omid)
                        tid = graph["move_by_id"][omid][1]
                        if tid and tid not in cone_vis:
                            cone_vis.add(tid)
                            cone_q.append(tid)
            # Any position in cone_vis that has an active incoming move OUTSIDE cone_mids
            # whose source path_lvl & edge level are both < level_order must be protected.
            path_lvl = graph["path_lvl"]
            for pid in cone_vis:
                for imid in graph["active_in"].get(pid, ()):
                    if imid in cone_mids:
                        continue
                    from_id = graph["move_by_id"][imid][0]
                    if from_id in path_lvl:
                        arr_lvl = max(path_lvl[from_id], graph["move_level"][imid])
                        if arr_lvl < level_order:
                            protected_pos_ids.add(pid)
                            break

        if not rep_move:
            rep_move = RepertoireMove(move_id=move.id, level=level_order)
            self.session.add(rep_move)
        else:
            rep_move.level = level_order
        
        self.session.flush()
        
        # Recursive force update (active moves only, respecting protected transpositions)
        if move.to_position_id not in protected_pos_ids:
            self._update_level_strong_recursive(move.to_position_id, set(), level_order, protected_pos_ids=protected_pos_ids)

        if has_root:
            from opening_fenix.core.services.repair_service import reconcile_repertoire_levels
            reconcile_repertoire_levels(
                self.session,
                fix_isolated=True,
                promote_move_ids=[move.id] if is_promotion else None,
                auto_commit=False,
            )

        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()

    def _update_level_strong_recursive(self, pos_id, visited, new_level, protected_pos_ids=None):
        if pos_id in visited or (protected_pos_ids and pos_id in protected_pos_ids):
            return
        visited.add(pos_id)
        
        # Find all active outgoing repertoire moves
        outgoing_rep = (
            self.session.query(RepertoireMove)
            .join(Move, RepertoireMove.move_id == Move.id)
            .filter(Move.from_position_id == pos_id, RepertoireMove.is_active == True)
            .all()
        )
        
        for rm in outgoing_rep:
            rm.level = new_level
            self.session.flush()
            m = self.session.get(Move, rm.move_id)
            if m:
                self._update_level_strong_recursive(m.to_position_id, visited, new_level, protected_pos_ids=protected_pos_ids)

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

        if self._has_standard_chess_root():
            from opening_fenix.core.services.repair_service import (
                reconcile_repertoire_levels,
                zero_unreachable_active_priorities,
            )
            zero_unreachable_active_priorities(self.session)
            reconcile_repertoire_levels(self.session, fix_isolated=True, auto_commit=False)

        self.session.commit()
        self.clear_cache()
        return rep_move.is_active

    def _update_level_recursive(self, pos_id, visited, new_level):
        """
        Recursively propagates a level change down a branch.
        Rule: The level of an outgoing move can never be 'stronger' (lower number)
        than the most important (lowest number) of all active incoming paths reaching that position.
        """
        if pos_id in visited:
            return
        visited.add(pos_id)
        
        # Calculate the "effective level" of the position: 
        # The strongest (lowest numerical) level of all ACTIVE incoming repertoire paths.
        incoming_rep = (
            self.session.query(RepertoireMove)
            .join(Move, RepertoireMove.move_id == Move.id)
            .filter(Move.to_position_id == pos_id, RepertoireMove.is_active == True)
            .all()
        )
        if not incoming_rep:
            return
            
        effective_level = min(rm.level for rm in incoming_rep)

        # Find all active outgoing repertoire moves from this position
        outgoing_moves = self.session.query(Move).filter_by(from_position_id=pos_id).all()
        outgoing_rep = []
        for m in outgoing_moves:
            rm = self.session.query(RepertoireMove).filter_by(move_id=m.id, is_active=True).first()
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

        clean_root = " ".join(chess.STARTING_FEN.split(" ")[:4])
        from_lvl = self.get_position_min_reachable_level(clean_from) if clean_from != clean_root else 1

        final_level = None
        if not rep_move:
            if level_order is None:
                # NEW DEFAULT LEVEL LOGIC:
                # 1. Check for active siblings first. If siblings exist, assign the HIGHEST level order available in the entire repertoire.
                # 2. If no siblings, inherit from active reachable parent level.

                has_siblings = self.session.query(RepertoireMove).join(Move).filter(
                    Move.from_position_id == from_pos.id,
                    RepertoireMove.is_active == True,
                ).count() > 0

                if has_siblings:
                    # Assign the highest level available in the DB (lowest priority)
                    levels = self.get_repertoire_levels() if hasattr(self, "get_repertoire_levels") else []
                    if levels:
                        final_level = max(lvl["order"] for lvl in levels if lvl.get("order") is not None)
                    else:
                        max_level_in_db = self.session.query(func.max(RepertoireLevel.order)).scalar()
                        final_level = max_level_in_db if max_level_in_db is not None else 1
                else:
                    final_level = from_lvl if clean_from != clean_root else 1
            else:
                # Clamp explicit level_order to at least from_lvl so adding a move never creates an isolated move
                final_level = max(level_order, from_lvl) if clean_from != clean_root else level_order
            self.session.add(RepertoireMove(move_id=db_move.id, level=final_level))
            changed = True
        else:
            clamped_order = (max(level_order, from_lvl) if (level_order is not None and clean_from != clean_root) else level_order)
            if clamped_order is not None and clamped_order < rep_move.level:
                final_level = clamped_order
                rep_move.level = clamped_order
                changed = True
            else:
                final_level = rep_move.level

        if changed:
            self.session.flush()
            # If the target position already has active outgoing moves and it is our turn,
            # ensure at least one reply is <= reach_to so linking into an existing line creates no gap.
            reach_to = max(from_lvl, final_level if final_level is not None else 1)
            to_parts = clean_to.split(" ")
            repo_color = self.get_repertoire_color() if hasattr(self, "get_repertoire_color") else None
            player_color = (repo_color[0].lower() if repo_color else "w")
            if len(to_parts) > 1 and to_parts[1].lower() == player_color and reach_to > 0:
                existing_out = (
                    self.session.query(Move, RepertoireMove)
                    .join(RepertoireMove, Move.id == RepertoireMove.move_id)
                    .filter(Move.from_position_id == to_pos.id, RepertoireMove.is_active == True)
                    .all()
                )
                if existing_out and all((rm.level or 1) > reach_to for _, rm in existing_out):
                    best_m, best_rm = max(
                        existing_out,
                        key=lambda pair: (pair[0].priority_score or 0.0, -(pair[1].level or 1), -pair[0].id),
                    )
                    best_rm.level = reach_to
                    self.session.flush()
            from_pos_id = from_pos.id
            to_pos_id = to_pos.id
            to_pos_data = self._build_position_data_dict(to_pos)
            self._skip_full_cache_clear_on_commit = True
            try:
                commit_with_retry(self.session)
            finally:
                self._skip_full_cache_clear_on_commit = False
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
            self.invalidate_position_cache(clean_from, clean_to)
            self._pos_id_cache[clean_from] = from_pos_id
            self._pos_id_cache[clean_to] = to_pos_id
            self._ui_cache[f"pos_data_{clean_to}"] = to_pos_data
            if hasattr(self, "window") and self.window:
                if hasattr(self.window, "clear_transposition_caches"):
                    try:
                        self.window.clear_transposition_caches(reset_min_reach=False)
                    except TypeError:
                        try:
                            self.window.clear_transposition_caches()
                        except Exception:
                            pass
                    except Exception:
                        pass

    def add_moves_bulk(self, items):
        """
        Adds/updates multiple moves in a single database transaction with preloaded caches.
        Each item is (from_fen, move_uci, move_san, level_order) or (..., nag).
        Returns the number of moves processed.
        """
        if not self.session or not items:
            return 0

        from opening_fenix.core.utils import normalize_castling_uci, CASTLING_ALT, CASTLING_SANS

        clean_root = " ".join(chess.STARTING_FEN.split(" ")[:4])
        m_color = self.session.query(Metadata).filter_by(key="color").first()
        player_color = (m_color.value[0].lower() if (m_color and m_color.value) else "w")
        max_level_in_db = self.session.query(func.max(RepertoireLevel.order)).scalar()
        max_level_val = max_level_in_db if max_level_in_db is not None else 1

        # Warm min reachable level cache once so every move uses O(1) lookup
        if self._min_reachable_level_cache is None:
            self.get_position_min_reachable_level(clean_root)

        # Pre-compute normalized moves and preload referenced Positions
        prepared = []
        all_fens = set()
        for entry in items:
            if len(entry) >= 5:
                from_fen, move_uci, move_san, level_order, nag = entry[:5]
            else:
                from_fen, move_uci, move_san, level_order = entry[:4]
                nag = 0
            if not from_fen or not move_uci:
                continue
            clean_from = " ".join(from_fen.split(" ")[:4])
            try:
                board = chess.Board(from_fen)
                move = chess.Move.from_uci(move_uci)
                if move not in board.legal_moves:
                    continue
                board.push(move)
                clean_to = " ".join(board.fen().split(" ")[:4])
            except Exception:
                continue
            norm_uci = normalize_castling_uci(move_uci, move_san)
            prepared.append((clean_from, clean_to, norm_uci, move_san, level_order, nag))
            all_fens.add(clean_from)
            all_fens.add(clean_to)

        if not prepared:
            return 0

        pos_by_fen = {}
        fen_list = list(all_fens)
        for i in range(0, len(fen_list), 500):
            chunk = fen_list[i:i + 500]
            rows = self.session.query(Position).filter(Position.fen.in_(chunk)).all()
            for p in rows:
                if p and p.fen:
                    pos_by_fen[" ".join(p.fen.split(" ")[:4])] = p

        # Ensure all needed Position rows exist
        new_positions = []
        for clean_from, clean_to, _, _, _, _ in prepared:
            if clean_from not in pos_by_fen:
                fp = self._get_pos_by_fen(clean_from)
                if not fp:
                    fp = Position(fen=clean_from)
                    self.session.add(fp)
                    new_positions.append((clean_from, fp))
                pos_by_fen[clean_from] = fp
            if clean_to not in pos_by_fen:
                tp = self._get_pos_by_fen(clean_to)
                if not tp:
                    tp = Position(fen=clean_to)
                    fp = pos_by_fen[clean_from]
                    if fp.cached_v1: tp.cached_v1 = fp.cached_v1
                    if fp.cached_v2: tp.cached_v2 = fp.cached_v2
                    if fp.cached_v3: tp.cached_v3 = fp.cached_v3
                    self.session.add(tp)
                    new_positions.append((clean_to, tp))
                pos_by_fen[clean_to] = tp

        changed = bool(new_positions)
        if new_positions:
            self.session.flush()
            if getattr(self, "_fen_index", None) is not None:
                for cf, _ in new_positions:
                    self._fen_index.add(cf)

        # Preload existing moves & repertoire_moves for all referenced from/to positions
        from_ids = list({pos_by_fen[cf].id for cf, _, _, _, _, _ in prepared if pos_by_fen[cf].id is not None})
        to_ids = list({pos_by_fen[ct].id for _, ct, _, _, _, _ in prepared if pos_by_fen[ct].id is not None})
        moves_by_from_uci = {}
        active_out_by_from = {}
        for i in range(0, len(from_ids), 500):
            chunk = from_ids[i:i + 500]
            rows = (
                self.session.query(Move, RepertoireMove)
                .outerjoin(RepertoireMove, RepertoireMove.move_id == Move.id)
                .filter(Move.from_position_id.in_(chunk))
                .all()
            )
            for mv, rm in rows:
                moves_by_from_uci[(mv.from_position_id, mv.uci)] = (mv, rm)
                if rm and rm.is_active:
                    active_out_by_from.setdefault(mv.from_position_id, []).append((mv, rm))

        active_out_by_to = {}
        for i in range(0, len(to_ids), 500):
            chunk = to_ids[i:i + 500]
            rows = (
                self.session.query(Move, RepertoireMove)
                .join(RepertoireMove, Move.id == RepertoireMove.move_id)
                .filter(Move.from_position_id.in_(chunk), RepertoireMove.is_active == True)
                .all()
            )
            for mv, rm in rows:
                active_out_by_to.setdefault(mv.from_position_id, []).append((mv, rm))

        processed = 0
        pending_edges = []
        for clean_from, clean_to, move_uci, move_san, level_order, nag in prepared:
            from_pos = pos_by_fen[clean_from]
            to_pos = pos_by_fen[clean_to]
            db_move, rep_move = moves_by_from_uci.get((from_pos.id, move_uci), (None, None))
            if not db_move and move_san in CASTLING_SANS:
                alt_uci = CASTLING_ALT.get(move_uci)
                if alt_uci:
                    alt_pair = moves_by_from_uci.get((from_pos.id, alt_uci))
                    if alt_pair:
                        db_move, rep_move = alt_pair
                        db_move.uci = move_uci
                        moves_by_from_uci[(from_pos.id, move_uci)] = (db_move, rep_move)
                        changed = True

            if not db_move:
                db_move = Move(from_position_id=from_pos.id, to_position_id=to_pos.id, uci=move_uci, san=move_san, nag=nag)
                self.session.add(db_move)
                self.session.flush()
                moves_by_from_uci[(from_pos.id, move_uci)] = (db_move, None)
                changed = True
            elif nag != 0 and db_move.nag != nag:
                db_move.nag = nag
                changed = True

            from_lvl = (
                self._min_reachable_level_cache.get(clean_from, 1)
                if (self._min_reachable_level_cache is not None and clean_from != clean_root)
                else 1
            )

            if not rep_move:
                if level_order is None:
                    has_siblings = bool(active_out_by_from.get(from_pos.id))
                    final_level = max_level_val if has_siblings else (from_lvl if clean_from != clean_root else 1)
                else:
                    final_level = max(level_order, from_lvl) if clean_from != clean_root else level_order
                rep_move = RepertoireMove(move_id=db_move.id, level=final_level)
                self.session.add(rep_move)
                moves_by_from_uci[(from_pos.id, move_uci)] = (db_move, rep_move)
                active_out_by_from.setdefault(from_pos.id, []).append((db_move, rep_move))
                active_out_by_to.setdefault(from_pos.id, []).append((db_move, rep_move))
                changed = True
            else:
                clamped_order = (max(level_order, from_lvl) if (level_order is not None and clean_from != clean_root) else level_order)
                if clamped_order is not None and clamped_order < rep_move.level:
                    final_level = clamped_order
                    rep_move.level = clamped_order
                    changed = True
                else:
                    final_level = rep_move.level

            # Ensure at least one reply on our turn at target is <= reach_to
            reach_to = max(from_lvl, final_level if final_level is not None else 1)
            to_parts = clean_to.split(" ")
            if len(to_parts) > 1 and to_parts[1].lower() == player_color and reach_to > 0:
                existing_out = active_out_by_to.get(to_pos.id)
                if existing_out and all((rm.level or 1) > reach_to for _, rm in existing_out):
                    _, best_rm = max(
                        existing_out,
                        key=lambda pair: (pair[0].priority_score or 0.0, -(pair[1].level or 1), -(pair[0].id or 0)),
                    )
                    best_rm.level = reach_to
                    changed = True

            # Incrementally update min reachable level cache immediately for subsequent items in batch
            if self._min_reachable_level_cache is not None:
                if clean_to in self._min_reachable_level_cache:
                    self._min_reachable_level_cache[clean_to] = min(self._min_reachable_level_cache[clean_to], reach_to)
                else:
                    self._min_reachable_level_cache[clean_to] = reach_to

            pending_edges.append((clean_from, clean_to))
            processed += 1

        if changed:
            self.session.flush()
            commit_with_retry(self.session)
            if getattr(self, "_repo_adj", None) is not None:
                for cf, ct in pending_edges:
                    self._repo_adj.setdefault(cf, []).append(ct)
            self.clear_cache(graph_changed=False)
            self._outgoing_transpositions_cache = {}
            self._reachable_ids_cache = {}
            if hasattr(self, "window") and self.window and hasattr(self.window, "clear_transposition_caches"):
                try:
                    self.window.clear_transposition_caches(reset_min_reach=False)
                except TypeError:
                    try:
                        self.window.clear_transposition_caches()
                    except Exception:
                        pass
                except Exception:
                    pass

        return processed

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

            # Collect surviving transposition target positions whose incoming move(s) are being deleted
            surviving_target_ids = set()
            if dm:
                dm_list = list(dm)
                for i in range(0, len(dm_list), 900):
                    chunk = dm_list[i:i+900]
                    for (tid,) in self.session.query(Move.to_position_id).filter(Move.id.in_(chunk)).all():
                        if tid and tid not in dp:
                            surviving_target_ids.add(tid)
                for i in range(0, len(dm_list), 900):
                    chunk = dm_list[i:i+900]
                    self.session.query(MovePriority).filter(MovePriority.move_id.in_(chunk)).delete(synchronize_session=False)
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
                # Recalculate any surviving transposition targets whose deleted incoming branch
                # may have been inflating their subtree's priority scores.
                for tid in surviving_target_ids:
                    if tid != parent_pos_id:
                        calculate_local_priority_scores(self.session, tid, elo_category)
                self.session.commit()
            except Exception:
                # Do not block deletion on prio update errors; leave scores as-is
                self.session.rollback()

            if self._has_standard_chess_root():
                from opening_fenix.core.services.repair_service import (
                    reconcile_repertoire_levels,
                    zero_unreachable_active_priorities,
                )
                zero_unreachable_active_priorities(self.session)
                reconcile_repertoire_levels(self.session, fix_isolated=True, auto_commit=False)
                self.session.commit()
            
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
        moves_to_add = []
        comments_to_append = {}
        board = game.board()

        def visit(node):
            pushed = False
            if node.move:
                from_f = board.fen()
                san, uci = board.san(node.move), node.move.uci()
                nag = list(node.nags)[0] if node.nags else 0
                moves_to_add.append((from_f, uci, san, level, nag))
                board.push(node.move)
                pushed = True
                if node.comment:
                    clean_to = " ".join(board.fen().split(" ")[:4])
                    comments_to_append.setdefault(clean_to, []).append(node.comment)
            for v in node.variations:
                visit(v)
            if pushed:
                board.pop()

        visit(game)
        if moves_to_add:
            self.add_moves_bulk(moves_to_add)
        if comments_to_append:
            for fen_key, c_list in comments_to_append.items():
                pos = self._get_pos_by_fen(fen_key)
                if pos:
                    for c in c_list:
                        if c:
                            self.update_position_data(fen_key, c, "", "", "", append=True)
        self.clear_cache()
        return True, "Imported."

    def import_pgn_file(self, path, level=1):
        try:
            with open(path, "r", encoding="utf-8") as f: return self.import_pgn_text(f.read(), level)
        except Exception as e: return False, str(e)
