import json
from typing import List, Dict, Tuple, Any, Optional
from sqlalchemy import text
from opening_fenix.core.db.models import Position, Move, RepertoireMove, RepertoireLevel
from opening_fenix.core.db.meta_utils import set_meta
from opening_fenix.core.logger import logger

from opening_fenix.core.services.repertoire_core_service import RepertoireService
from opening_fenix.core.services.tree_navigation_service import TreeNavigationService
from opening_fenix.core.services.explorer_service import ExplorerService

class RepertoireManager:
    def __init__(self, profile_name: str = "Default") -> None:
        self.profile_name = profile_name
        
        # New split services
        self.core = RepertoireService()
        self.nav = None
        self.explorer = None
        
        self.priority_cache = None 

    @property
    def active_repertoire_name(self):
        return self.core.active_repertoire_name

    @property
    def is_active_test(self):
        return self.core.is_active_test

    def get_all_repertoires(self) -> List[str]:
        return self.core.get_all_repertoires()

    def set_active_repertoire(self, repo_name: Optional[str], is_test: Optional[bool] = None, create_if_missing: bool = True) -> None:
        self.core.set_active_repertoire(repo_name, is_test, create_if_missing=create_if_missing)
        
        if self.core.repo_session:
            self.nav = TreeNavigationService(self.core.repo_session)
            self.explorer = ExplorerService(self.core.repo_session)
        else:
            self.nav = None
            self.explorer = None
            
        self.priority_cache = None 

    @property
    def repo_session(self):
        return self.core.repo_session

    @property
    def repo_db(self):
        return self.core.repo_db

    def close(self) -> None:
        self.core.close()

    def delete_repertoire(self, repo_name: str) -> Tuple[bool, str]:
        # If the deleted repertoire was active, we need to clear our sub-services too
        if self.active_repertoire_name == repo_name:
            self.set_active_repertoire(None)
            
        success = self.core.delete_repertoire(repo_name)
        return success, "Gelöscht" if success else "Fehler beim Löschen"

    def rename_repertoire(self, old_name: str, new_name: str) -> Tuple[bool, str]:
        """Renames the repertoire and re-initializes sub-services if the renamed repo was active."""
        was_active = (self.active_repertoire_name == old_name)
        
        success, msg = self.core.rename_repertoire(old_name, new_name)
        
        if success and was_active:
            # Re-initialize with new name
            self.set_active_repertoire(new_name)
            
        return success, msg

    def get_repertoire_levels(self) -> List[Dict[str, Any]]:
        return self.core.get_repertoire_levels()

    def get_level_info(self, level_order: int) -> Optional[RepertoireLevel]:
        return self.core.get_level_info(level_order)

    def update_level_elo(self, level_order: int, target_elo: int) -> None:
        self.core.update_level_elo(level_order, target_elo)

    def move_all_to_level(self, level: int) -> int:
        return self.core.move_all_to_level(level)

    def get_move_all_to_level_impact(self, level: int) -> Dict[str, Any]:
        return self.core.get_move_all_to_level_impact(level)

    def get_repertoire_info(self, fast_only=False) -> Dict[str, Any]:
        return self.core.get_repertoire_info(fast_only=fast_only)

    def set_repertoire_description(self, description: str) -> None:
        self.core.set_repertoire_description(description)

    def get_repertoire_color(self) -> str:
        return self.core.get_repertoire_color()

    def get_comment_language(self, default: str = "auto") -> str:
        return self.core.get_comment_language(default=default)

    def get_repertoire_start_move(self) -> int:
        return self.core.get_start_move()

    def set_repertoire_start_move(self, start_move: int) -> None:
        if not self.repo_session: return
        set_meta(self.repo_session, "start_move", str(start_move))
        self.repo_session.commit()
        if self.core:
            self.core._cached_start_move = int(start_move) if start_move is not None else 1

    def get_variation_structure(self, lang: Optional[str] = None):
        if not self.nav: return {}
        return self.nav.get_variation_structure(lang=lang)

    def get_variation_tree_data(self, lang: Optional[str] = None) -> Dict[str, Any]:
        if not self.nav:
            from opening_fenix.core.services.variation_tree_builder import build_variation_tree_data
            return build_variation_tree_data(None, lang=lang)
        return self.nav.get_variation_tree_data(lang=lang)

    def _prepare_variation_filter(self, variation_name):
        """Internal helper for training_manager and tests."""
        if not self.nav: return {"roots": set(), "lead_up": set()}
        return self.nav.get_variation_filter_info(variation_name)

    def get_variation_entry_point_fen(self, variation_name: str, training_manager=None) -> Optional[str]:
        if not self.nav: return None
        return self.nav.get_variation_entry_point_fen(variation_name, training_manager=training_manager)

    def get_history_for_move(self, move_obj, variation_name: Optional[str] = None, training_manager=None):
        if not move_obj:
            return []
        if training_manager is not None:
            parent_cache = getattr(training_manager, '_move_parent_cache', None)
            pos_cache = getattr(training_manager, '_pos_cache', None)
            move_by_id = getattr(training_manager, '_move_by_id_cache', None)
            if parent_cache is not None and pos_cache is not None and move_by_id is not None:
                curr = move_by_id.get(move_obj.id) or move_obj
                history_rev = []
                visited_pos = set()
                matches_fn = None
                if variation_name:
                    from opening_fenix.core.utils import matches_variation_name as matches_fn
                for _ in range(50):
                    to_pos = pos_cache.get(curr.to_position_id)
                    if not to_pos:
                        break
                    history_rev.append({
                        'san': curr.san,
                        'uci': curr.uci,
                        'fen': to_pos.fen,
                        'comment': to_pos.comment,
                        'nag': curr.nag,
                        'is_explanatory_comment': bool(getattr(to_pos, 'is_explanatory_comment', False)),
                        'variation_1': getattr(to_pos, 'variation_1', None),
                        'variation_2': getattr(to_pos, 'variation_2', None),
                        'variation_3': getattr(to_pos, 'variation_3', None),
                        'cached_v1': getattr(to_pos, 'cached_v1', None),
                        'cached_v2': getattr(to_pos, 'cached_v2', None),
                        'cached_v3': getattr(to_pos, 'cached_v3', None),
                    })
                    from_id = curr.from_position_id
                    if from_id in visited_pos:
                        break
                    visited_pos.add(from_id)
                    parents = parent_cache.get(from_id)
                    if not parents:
                        break
                    if variation_name and len(parents) > 1 and matches_fn is not None:
                        chosen = parents[0]
                        for cand in parents:
                            fp = pos_cache.get(cand.from_position_id)
                            if fp and (
                                matches_fn(fp.variation_1, variation_name)
                                or matches_fn(fp.variation_2, variation_name)
                                or matches_fn(fp.variation_3, variation_name)
                                or matches_fn(fp.cached_v1, variation_name)
                                or matches_fn(fp.cached_v2, variation_name)
                                or matches_fn(fp.cached_v3, variation_name)
                            ):
                                chosen = cand
                                break
                        curr = chosen
                    else:
                        curr = parents[0]
                if history_rev:
                    history_rev.reverse()
                    return history_rev
        if not self.nav: return []
        return self.nav.get_history_for_move_recursive(move_obj.id, variation_name=variation_name)

    def get_history_for_fen(self, fen, variation_name: Optional[str] = None, training_manager=None):
        if not self.repo_session: return []
        s = fen.strip()
        clean_fen = s.rsplit(" ", 2)[0] if s.count(" ") >= 5 else " ".join(s.split(" ")[:4])

        if training_manager is not None:
            pos_cache = getattr(training_manager, '_pos_cache', None)
            parent_cache = getattr(training_manager, '_move_parent_cache', None)
            if pos_cache is not None and parent_cache is not None:
                pos_id = None
                for pid, p_obj in pos_cache.items():
                    if p_obj.fen == clean_fen:
                        pos_id = pid
                        break
                if pos_id is not None:
                    parents = parent_cache.get(pos_id)
                    if parents:
                        chosen = parents[0]
                        if variation_name and len(parents) > 1:
                            from opening_fenix.core.utils import matches_variation_name
                            for cand in parents:
                                fp = pos_cache.get(cand.from_position_id)
                                if fp and (
                                    matches_variation_name(fp.variation_1, variation_name)
                                    or matches_variation_name(fp.variation_2, variation_name)
                                    or matches_variation_name(fp.variation_3, variation_name)
                                ):
                                    chosen = cand
                                    break
                        return self.get_history_for_move(chosen, variation_name=variation_name, training_manager=training_manager)
                    return []

        pos = self.repo_session.query(Position).filter_by(fen=clean_fen).first()
        if not pos: return []
        
        # Priority for path retrieval: if we have a variation filter, prefer moves that lead to this position 
        # and belong to that variation.
        prio_sql = ""
        params: Dict[str, Any] = {"pid": pos.id}
        if variation_name:
            prio_sql = "CASE WHEN (p.variation_1 = :v OR p.variation_2 = :v OR p.variation_3 = :v OR p.variation_1 LIKE :v_json OR p.variation_2 LIKE :v_json OR p.variation_3 LIKE :v_json) THEN 1 ELSE 0 END DESC,"
            params["v"] = variation_name
            params["v_json"] = f'%"{variation_name}"%'

        query = text(f"""
            SELECT m.id FROM moves m
            JOIN positions p ON m.from_position_id = p.id
            WHERE m.to_position_id = :pid
            ORDER BY {prio_sql} m.priority_score DESC
            LIMIT 1
        """)
        try:
            res = self.repo_session.execute(query, params).fetchone()
            if not res: return []
            move_id = res[0]
            # Since get_history_for_move_recursive takes an ID, we just need the Move object or its proxy
            # But the service now takes move_id directly, so let's simplify.
            return self.nav.get_history_for_move_recursive(move_id, variation_name=variation_name)
        except Exception as e:
            logger.error(f"Error in get_history_for_fen: {e}")
            return []

    def get_repertoire_root_fen(self):
        if not self.repo_session: return None
        any_move = self.repo_session.query(Move).join(RepertoireMove).first()
        if not any_move: return None
        return self.nav.get_absolute_ancestor_fen(any_move.id)

    def get_explorer_data_for_fen(self, fen, training_manager):
        if not self.explorer: return {}
        self.explorer.training_manager = training_manager
        return self.explorer.get_explorer_data_for_fen(fen, self.get_repertoire_color())

    def get_repertoire_moves_for_fen(self, fen, training_manager=None):
        if not self.repo_session: return []
        s = fen.strip()
        parts = s.split(" ")
        clean_fen = s.rsplit(" ", 2)[0] if len(parts) >= 6 else " ".join(parts[:4])
        turn_char = parts[1] if len(parts) > 1 else 'w'
        repertoire_color = self.get_repertoire_color()
        is_player_turn = (turn_char == repertoire_color)

        tm = training_manager or (getattr(self.explorer, 'training_manager', None) if self.explorer else None)
        if tm is not None:
            pos_cache = getattr(tm, '_pos_cache', None)
            fwd_cache = getattr(tm, '_forward_moves_cache', None)
            rep_cache = getattr(tm, '_rep_move_cache', None)
            if pos_cache is not None and fwd_cache is not None and rep_cache is not None:
                pos_id = None
                for pid, p_obj in pos_cache.items():
                    if p_obj.fen == clean_fen:
                        pos_id = pid
                        break
                if pos_id is None:
                    return []
                out_moves = fwd_cache.get(pos_id, ())
                if is_player_turn:
                    return [m.uci for m in out_moves if m.id in rep_cache and getattr(rep_cache[m.id], 'is_active', True)]
                res = []
                for m in out_moves:
                    for nxt in fwd_cache.get(m.to_position_id, ()):
                        rm = rep_cache.get(nxt.id)
                        if rm and getattr(rm, 'is_active', True):
                            res.append(m.uci)
                            break
                return res

        pos = self.repo_session.query(Position).filter_by(fen=clean_fen).first()
        if not pos: return []

        all_ucis = set()
        if is_player_turn:
            player_moves = self.repo_session.query(Move.uci)\
                .join(RepertoireMove, Move.id == RepertoireMove.move_id)\
                .filter(Move.from_position_id == pos.id, RepertoireMove.is_active == True).all()
            for move in player_moves: all_ucis.add(move[0])
        else:
            opponent_moves = self.repo_session.query(Move.uci, Move.to_position_id).filter(Move.from_position_id == pos.id).all()
            to_ids = [to_id for _, to_id in opponent_moves if to_id]
            if to_ids:
                covered_to_ids = {
                    from_pid for (from_pid,) in self.repo_session.query(Move.from_position_id)
                    .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.from_position_id.in_(to_ids), RepertoireMove.is_active == True)
                    .distinct().all()
                }
                for uci, to_id in opponent_moves:
                    if to_id in covered_to_ids:
                        all_ucis.add(uci)

        return list(all_ucis)

    def _ensure_priority_cache(self):
        if self.priority_cache is None and self.repo_session:
            try:
                q = self.repo_session.query(Position.fen, Move.uci, Move.priority_score)\
                    .join(Move, Position.id == Move.from_position_id)
                self.priority_cache = {(fen, uci): (prio or 0.0) for fen, uci, prio in q.all()}
            except Exception as e:
                logger.error(f"Error loading priority cache: {e}")
                self.priority_cache = {}

    def invalidate_priority_cache(self):
        self.priority_cache = None

    def check_if_alternative_good_move(self, move_obj, played_uci, training_manager=None):
        return bool(self.get_alternative_move_type(move_obj, played_uci, training_manager=training_manager))

    def get_alternative_move_type(self, move_obj, played_uci, training_manager=None):
        if not move_obj:
            return None

        # Fast O(1) in-memory cache path when TrainingManager caches are populated
        tm = training_manager or (getattr(self.explorer, 'training_manager', None) if self.explorer else None)
        if tm is not None:
            fwd_cache = getattr(tm, '_forward_moves_cache', None)
            rep_cache = getattr(tm, '_rep_move_cache', None)
            pos_cache = getattr(tm, '_pos_cache', None)
            if fwd_cache is not None and rep_cache is not None and pos_cache is not None:
                for m in fwd_cache.get(move_obj.from_position_id, ()):
                    if m.uci == played_uci and m.id in rep_cache:
                        rm = rep_cache[m.id]
                        if getattr(rm, 'is_active', True):
                            return 'repertoire'

                pos = pos_cache.get(move_obj.from_position_id)
                if pos is not None:
                    if pos.good_moves:
                        try:
                            good_set = getattr(pos, '_good_moves_set', None)
                            if good_set is None:
                                good_set = frozenset(json.loads(pos.good_moves))
                                try:
                                    pos._good_moves_set = good_set
                                except Exception:
                                    pass
                            if played_uci in good_set:
                                return 'good'
                        except Exception as e:
                            logger.debug(f"Error parsing good_moves in get_alternative_move_type: {e}")
                    return None

        if not self.repo_session: return None
        
        # 1. Check if the move is active in the repertoire (only select the ID to keep it light)
        exists = self.repo_session.query(RepertoireMove.id).join(Move).filter(
            Move.from_position_id == move_obj.from_position_id,
            Move.uci == played_uci,
            RepertoireMove.is_active == True
        ).first() is not None
        
        if exists:
            return 'repertoire'
            
        # 2. Check if it is a good move (only select the good_moves column to keep it light)
        good_moves_json = self.repo_session.query(Position.good_moves).filter(
            Position.id == move_obj.from_position_id
        ).scalar()
        
        if good_moves_json:
            try:
                good_list = json.loads(good_moves_json)
                if played_uci in good_list:
                    return 'good'
            except Exception as e:
                logger.debug(f"Error parsing good_moves in get_alternative_move_type: {e}")
                
        return None


