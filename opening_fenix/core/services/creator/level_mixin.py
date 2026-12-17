import os
import collections

from sqlalchemy import func, desc, text
from sqlalchemy.orm import joinedload

from opening_fenix.core.models import (
    DatabaseManager, Position, Move, RepertoireMove, RepertoireLevel,
    Metadata, LichessData,
)
from opening_fenix.core.data_tools import (
    get_user_dir,
)
from opening_fenix.core.logger import logger


def _cb_get_user_dir():
    from opening_fenix.core.services.creator import creator_backend as _cb
    return _cb.get_user_dir()


class LevelMixin:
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
            
        # 2. Update levels and reconcile DAG once
        for rm in q_moves:
            rm.level = target_level
        self.session.flush()

        from opening_fenix.core.services.repair_service import reconcile_repertoire_levels
        reconcile_repertoire_levels(
            self.session,
            fix_isolated=True,
            promote_move_ids=[rm.move_id for rm in q_moves],
            forced_follow_pos_ids=[rm.move.to_position_id for rm in q_moves if rm.move and rm.move.to_position_id],
            auto_commit=False,
        )
            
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

            matches_level = (lvl_val <= current_level) if find_rare else (lvl_val >= current_level)
            if matches_level:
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
        level_op = (RepertoireMove.level <= current_level) if find_rare else (RepertoireMove.level >= current_level)

        moves_with_rm = self.session.query(Move, RepertoireMove).join(
            RepertoireMove, Move.id == RepertoireMove.move_id
        ).options(joinedload(Move.from_position)).filter(
            RepertoireMove.is_active == True,
            level_op,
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

        from opening_fenix.core.services.repair_service import reconcile_repertoire_levels
        if mode == "priority":
            reconcile_repertoire_levels(
                self.session,
                fix_isolated=True,
                promote_move_ids=[move.id for move, _ in qualifying],
                forced_follow_pos_ids=[move.to_position_id for move, _ in qualifying if move.to_position_id],
                auto_commit=False,
            )
        else:
            reconcile_repertoire_levels(
                self.session,
                fix_isolated=True,
                auto_commit=False,
            )

        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()

        return impact

    def get_repertoire_graph_snapshot(self):
        """Builds an in-memory graph representation for fast simulations (active root-reachable only)."""
        if not self.session:
            return None

        rep_moves = (
            self.session.query(Move.id, Move.from_position_id, Move.to_position_id, Move.priority_score, RepertoireMove.level)
            .join(RepertoireMove, Move.id == RepertoireMove.move_id)
            .filter(RepertoireMove.is_active == True)
            .all()
        )

        root_pos = self.session.query(Position.id).filter(
            Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
        ).first()
        reachable_pos_ids = None
        if root_pos:
            raw_outgoing = collections.defaultdict(list)
            for mid, from_id, to_id, _, _ in rep_moves:
                raw_outgoing[from_id].append((to_id, mid))
            reachable_pos_ids = self._get_reachable_active_position_ids(root_pos[0], raw_outgoing)

        incoming = collections.defaultdict(list)
        outgoing = collections.defaultdict(list)
        move_levels = {}
        move_from_pos = {}
        move_to_pos = {}
        best_parent = {}

        for mid, from_id, to_id, prio, lvl in rep_moves:
            if reachable_pos_ids is not None and from_id not in reachable_pos_ids:
                continue
            lvl_val = lvl if lvl is not None else 1
            prio_val = prio or 0.0
            move_levels[mid] = lvl_val
            move_from_pos[mid] = from_id
            move_to_pos[mid] = to_id
            incoming[to_id].append((from_id, mid))
            outgoing[from_id].append((to_id, mid))
            if to_id is not None:
                prev_best = best_parent.get(to_id)
                if not prev_best or prio_val > prev_best[2]:
                    best_parent[to_id] = (from_id, mid, prio_val)

        path_lvl = {}
        root_id = root_pos[0] if root_pos else None
        if root_id is not None:
            import heapq as _heapq
            path_lvl[root_id] = 0
            pq_pl = [(0, root_id)]
            while pq_pl:
                curr_pl, u_pid = _heapq.heappop(pq_pl)
                if curr_pl > path_lvl.get(u_pid, float("inf")):
                    continue
                for v_pid, emid in outgoing.get(u_pid, ()):
                    if v_pid is None:
                        continue
                    n_pl = max(curr_pl, move_levels.get(emid, 1))
                    if n_pl < path_lvl.get(v_pid, float("inf")):
                        path_lvl[v_pid] = n_pl
                        _heapq.heappush(pq_pl, (n_pl, v_pid))

        return {
            'incoming': incoming,
            'outgoing': outgoing,
            'move_levels': move_levels,
            'move_from_pos': move_from_pos,
            'move_to_pos': move_to_pos,
            'best_parent': best_parent,
            'path_lvl': path_lvl,
            'root_id': root_id,
        }

    def get_single_move_level_change_impact(self, move_id: int, target_level: int, _snapshot=None) -> dict:
        """
        Simulates the effect of changing a single move's level to target_level
        (with ancestor promotion when needed and downstream propagation).
        Returns exact counts of positions and moves that change level.
        """
        snapshot = _snapshot or self.get_repertoire_graph_snapshot()
        if not snapshot or move_id not in snapshot['move_levels']:
            return {'positions_changed': 0, 'moves_changed': 0, 'target_level': target_level}

        incoming = snapshot['incoming']
        outgoing = snapshot['outgoing']
        move_levels = snapshot['move_levels']
        move_from_pos = snapshot.get('move_from_pos', {})
        move_to_pos = snapshot['move_to_pos']
        best_parent = snapshot.get('best_parent', {})
        path_lvl = snapshot.get('path_lvl', {})
        root_id = snapshot.get('root_id')

        orig_lvl = move_levels.get(move_id)
        if orig_lvl == target_level:
            return {'positions_changed': 0, 'moves_changed': 0, 'target_level': target_level}

        sim_levels = {move_id: target_level}
        changed_mids = {move_id}

        if orig_lvl is not None and target_level < orig_lvl and root_id is not None:
            from_pid = move_from_pos.get(move_id)
            if from_pid is not None and path_lvl.get(from_pid, 0) > target_level:
                curr_anc = from_pid
                seen_anc = {curr_anc}
                while curr_anc != root_id:
                    p_info = best_parent.get(curr_anc)
                    if not p_info:
                        break
                    prev_pid, anc_mid, _ = p_info
                    if move_levels.get(anc_mid, 1) > target_level:
                        sim_levels[anc_mid] = target_level
                        changed_mids.add(anc_mid)
                    if prev_pid in seen_anc:
                        break
                    seen_anc.add(prev_pid)
                    curr_anc = prev_pid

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

        old_level = rm.level
        rm.level = target_level
        self.session.flush()
        from opening_fenix.core.services.repair_service import reconcile_repertoire_levels
        is_promotion = (old_level is not None and target_level < old_level)
        rec_metrics = reconcile_repertoire_levels(
            self.session,
            fix_isolated=True,
            promote_move_ids=[move_id] if is_promotion else None,
            forced_follow_pos_ids=[move.to_position_id] if is_promotion and move.to_position_id else None,
            auto_commit=False,
        )
        changed_move_ids = list({move_id} | set((rec_metrics or {}).get("changed_move_ids", ())))
        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()

        return {
            'success': True,
            'positions_changed': impact.get('positions_changed', 0),
            'moves_changed': impact.get('moves_changed', 0),
            'target_level': target_level,
            'changed_move_ids': changed_move_ids,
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
            else:
                try:
                    from opening_fenix.core.services.repair_service import reconcile_repertoire_levels
                    reconcile_repertoire_levels(self.session, fix_isolated=True, auto_commit=True)
                except Exception as e:
                    from opening_fenix.core.logger import logger
                    logger.warning(f"Level reconciliation after level delete failed: {e}")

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

    def preview_level_health_repair(self, gap_strategy: str = "none", variation_filter=None, max_ply=None) -> dict:
        if not self.session:
            return {
                "isolated_moves": 0,
                "isolated_entries": 0,
                "gap_positions": 0,
                "gap_moves": 0,
                "moves_changed": 0,
                "positions_changed": 0,
            }
        from opening_fenix.core.services.repair_service import preview_level_health_repair
        return preview_level_health_repair(
            self.session,
            gap_strategy=gap_strategy,
            variation_filter=variation_filter,
            max_ply=max_ply,
        )

    def apply_level_health_repair(
        self,
        gap_strategy: str = "none",
        variation_filter=None,
        max_ply=None,
        create_backup: bool = True,
    ) -> dict:
        if not self.session:
            return {
                "isolated_moves": 0,
                "isolated_entries": 0,
                "gap_positions": 0,
                "gap_moves": 0,
                "moves_changed": 0,
                "positions_changed": 0,
            }
        if create_backup and getattr(self, "active_repo_name", None) and not getattr(self, "is_test", False):
            try:
                from opening_fenix.core.services.backup_service import create_repertoire_backup
                create_repertoire_backup(self.active_repo_name, trigger_type="pre_level_repair")
            except Exception as e:
                logger.warning(f"Pre-level-repair backup failed: {e}")

        from opening_fenix.core.services.repair_service import apply_level_health_repair
        res = apply_level_health_repair(
            self.session,
            gap_strategy=gap_strategy,
            variation_filter=variation_filter,
            max_ply=max_ply,
            auto_commit=False,
        )
        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
        self.session.commit()
        self.clear_cache()
        return res

    def repair_single_level_health_issue(self, issue_type: str, move_id: int, strategy: str) -> dict:
        if not self.session:
            return {"success": False, "moves_changed": 0, "positions_changed": 0, "changed_move_ids": []}
        from opening_fenix.core.services.repair_service import repair_single_level_issue
        res = repair_single_level_issue(
            self.session,
            issue_type=issue_type,
            move_id=move_id,
            strategy=strategy,
            auto_commit=False,
        )
        if res.get("success"):
            from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
            clear_repertoire_comment_languages_meta(self.session, self.active_repo_name)
            self.session.commit()
            self.clear_cache()
        return res
