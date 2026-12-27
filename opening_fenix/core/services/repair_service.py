import collections
import heapq
from opening_fenix.core.db.models import Position, Move, RepertoireMove, Metadata, MovePriority
from opening_fenix.core.logger import logger


_START_FEN_PREFIX = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"


def compute_active_path_levels(session):
    """
    Computes the minimum bottleneck level `path_lvl[pos_id]` from the starting position
    strictly over active RepertoireMove rows (`is_active == True`) using Dijkstra.
    """
    m_color = session.query(Metadata).filter_by(key="color").first()
    player_color = (m_color.value[0].lower() if (m_color and m_color.value) else "w")

    pos_rows = session.query(Position.id, Position.fen).all()
    id_to_fen = {pid: fen for pid, fen in pos_rows if fen}

    root_id = None
    for pid, fen in id_to_fen.items():
        if fen.startswith(_START_FEN_PREFIX):
            root_id = pid
            break

    move_rows = session.query(
        Move.id, Move.from_position_id, Move.to_position_id, Move.priority_score, Move.san, Move.uci
    ).all()
    move_by_id = {}
    for mid, fid, tid, prio, san, uci in move_rows:
        move_by_id[mid] = (fid, tid, prio or 0.0, san, uci)

    rm_rows = session.query(RepertoireMove.id, RepertoireMove.move_id, RepertoireMove.level, RepertoireMove.is_active).all()

    active_out = collections.defaultdict(list)
    active_in = collections.defaultdict(list)
    move_level = {}
    rm_id_by_move = {}
    for rm_id, mid, lvl, is_active in rm_rows:
        rm_id_by_move[mid] = rm_id
        if not is_active:
            continue
        edge = move_by_id.get(mid)
        if not edge:
            continue
        fid, tid, _, _, _ = edge
        eff_lvl = lvl if lvl is not None else 1
        move_level[mid] = eff_lvl
        active_out[fid].append(mid)
        if tid is not None:
            active_in[tid].append(mid)

    def _run_dijkstra(lvl_map):
        if root_id is None:
            return {}
        pl = {root_id: 0}
        pq = [(0, root_id)]
        while pq:
            curr_lvl, u = heapq.heappop(pq)
            if curr_lvl > pl.get(u, float("inf")):
                continue
            for mid in active_out.get(u, ()):
                edge = move_by_id.get(mid)
                if not edge:
                    continue
                tid = edge[1]
                if tid is None:
                    continue
                nlvl = max(curr_lvl, lvl_map[mid])
                if nlvl < pl.get(tid, float("inf")):
                    pl[tid] = nlvl
                    heapq.heappush(pq, (nlvl, tid))
        return pl

    path_lvl = _run_dijkstra(move_level)
    return {
        "root_id": root_id,
        "path_lvl": path_lvl,
        "active_out": active_out,
        "active_in": active_in,
        "move_level": move_level,
        "rm_id_by_move": rm_id_by_move,
        "move_by_id": move_by_id,
        "id_to_fen": id_to_fen,
        "player_color": player_color,
        "_run_dijkstra": _run_dijkstra,
    }


def _pos_turn(id_to_fen, pos_id):
    fen = id_to_fen.get(pos_id)
    if not fen:
        return None
    parts = fen.split()
    return parts[1].lower() if len(parts) > 1 else None


def _reconcile_in_memory(
    graph,
    fix_isolated=True,
    fix_gaps="none",
    promote_move_ids=None,
    forced_follow_pos_ids=None,
):
    """Runs Passes A–D in memory on `graph`, returning (new_levels, metrics)."""
    root_id = graph["root_id"]
    if root_id is None:
        return dict(graph["move_level"]), {
            "isolated_fixed": 0,
            "gaps_fixed": 0,
            "ancestors_promoted": 0,
            "forced_promoted": 0,
            "total_changed": 0,
            "changed_move_ids": [],
        }

    orig_levels = graph["move_level"]
    lvl_map = dict(orig_levels)
    active_out = graph["active_out"]
    active_in = graph["active_in"]
    move_by_id = graph["move_by_id"]
    id_to_fen = graph["id_to_fen"]
    player_color = graph["player_color"]
    run_dijkstra = graph["_run_dijkstra"]

    path_lvl = dict(graph["path_lvl"])
    ancestors_promoted = 0
    forced_promoted = 0
    isolated_fixed = 0
    gaps_fixed = 0

    # Pass A: Ancestor promotion for promoted moves
    if promote_move_ids:
        any_anc = False
        for mid in promote_move_ids:
            if mid not in lvl_map:
                continue
            t_lvl = lvl_map[mid]
            u = move_by_id[mid][0]
            if u not in path_lvl or path_lvl[u] <= t_lvl:
                continue
            # Dijkstra from root_id to u minimizing (promoted_edges_count, hop_count, -priority_sum)
            best_cost = {root_id: (0, 0, 0.0)}
            parent_edge = {}
            pq = [(0, 0, 0.0, root_id)]
            while pq:
                p_cnt, hops, neg_prio, curr = heapq.heappop(pq)
                cost = (p_cnt, hops, neg_prio)
                if cost > best_cost.get(curr, (float("inf"), float("inf"), float("inf"))):
                    continue
                if curr == u:
                    break
                for emid in active_out.get(curr, ()):
                    _, tid, prio, _, _ = move_by_id[emid]
                    if tid is None:
                        continue
                    add_p = 1 if lvl_map[emid] > t_lvl else 0
                    ncost = (p_cnt + add_p, hops + 1, neg_prio - prio)
                    if ncost < best_cost.get(tid, (float("inf"), float("inf"), float("inf"))):
                        best_cost[tid] = ncost
                        parent_edge[tid] = (curr, emid)
                        heapq.heappush(pq, (*ncost, tid))
            if u in parent_edge:
                curr = u
                seen_p = set()
                while curr != root_id and curr in parent_edge and curr not in seen_p:
                    seen_p.add(curr)
                    prev_pos, emid = parent_edge[curr]
                    if lvl_map[emid] > t_lvl:
                        lvl_map[emid] = t_lvl
                        ancestors_promoted += 1
                        any_anc = True
                    curr = prev_pos
        if any_anc:
            path_lvl = run_dijkstra(lvl_map)

    # Pass B: Forced-line / user-gap promotion follow-through
    if forced_follow_pos_ids:
        any_forced = False
        visited_b = set()
        queue_b = collections.deque(forced_follow_pos_ids)
        while queue_b:
            pos_id = queue_b.popleft()
            if pos_id in visited_b:
                continue
            visited_b.add(pos_id)
            eff = path_lvl.get(pos_id)
            if eff is None or eff == 0:
                continue
            outs = active_out.get(pos_id, ())
            if not outs:
                continue
            if len(outs) == 1:
                omid = outs[0]
                if lvl_map[omid] > eff:
                    lvl_map[omid] = eff
                    forced_promoted += 1
                    any_forced = True
                    tid = move_by_id[omid][1]
                    if tid is not None:
                        if tid not in path_lvl or eff < path_lvl[tid]:
                            path_lvl[tid] = eff
                        queue_b.append(tid)
            else:
                turn = _pos_turn(id_to_fen, pos_id)
                if turn == player_color and all(lvl_map[omid] > eff for omid in outs):
                    best_omid = max(
                        outs,
                        key=lambda omid: (move_by_id[omid][2], -lvl_map[omid], -omid),
                    )
                    lvl_map[best_omid] = eff
                    forced_promoted += 1
                    any_forced = True
                    tid = move_by_id[best_omid][1]
                    if tid is not None:
                        if tid not in path_lvl or eff < path_lvl[tid]:
                            path_lvl[tid] = eff
                        queue_b.append(tid)
        if any_forced:
            path_lvl = run_dijkstra(lvl_map)

    def _run_clamp_pass():
        nonlocal path_lvl, isolated_fixed
        while True:
            path_lvl = run_dijkstra(lvl_map)
            changed_iter = False
            for u, u_lvl in path_lvl.items():
                if u_lvl <= 0:
                    continue
                for omid in active_out.get(u, ()):
                    if lvl_map[omid] < u_lvl:
                        lvl_map[omid] = u_lvl
                        isolated_fixed += 1
                        changed_iter = True
            if not changed_iter:
                break

    # Pass C: Clamp isolated moves (never pulls transposition edges upward)
    if fix_isolated:
        _run_clamp_pass()

    # Pass D: Gap repair
    if fix_gaps in ("promote_reply", "demote_opponent"):
        any_gap = False
        path_lvl = run_dijkstra(lvl_map)
        for u, u_lvl in list(path_lvl.items()):
            if u_lvl <= 0:
                continue
            if _pos_turn(id_to_fen, u) != player_color:
                continue
            outs = active_out.get(u, ())
            if not outs:
                continue
            if all(lvl_map[omid] > u_lvl for omid in outs):
                if fix_gaps == "promote_reply":
                    best_omid = max(
                        outs,
                        key=lambda omid: (move_by_id[omid][2], -lvl_map[omid], -omid),
                    )
                    lvl_map[best_omid] = u_lvl
                    gaps_fixed += 1
                    any_gap = True
                elif fix_gaps == "demote_opponent":
                    min_out = min(lvl_map[omid] for omid in outs)
                    for imid in active_in.get(u, ()):
                        from_u = move_by_id[imid][0]
                        if from_u in path_lvl and lvl_map[imid] < min_out:
                            lvl_map[imid] = min_out
                            gaps_fixed += 1
                            any_gap = True
        if any_gap and fix_isolated:
            _run_clamp_pass()

    changed_move_ids = [mid for mid, lvl in lvl_map.items() if orig_levels.get(mid) != lvl]
    return lvl_map, {
        "isolated_fixed": isolated_fixed,
        "gaps_fixed": gaps_fixed,
        "ancestors_promoted": ancestors_promoted,
        "forced_promoted": forced_promoted,
        "total_changed": len(changed_move_ids),
        "changed_move_ids": changed_move_ids,
    }


def _apply_level_map_updates(session, graph, new_levels, auto_commit=False):
    orig_levels = graph["move_level"]
    rm_id_by_move = graph["rm_id_by_move"]
    changed_move_ids = [mid for mid, lvl in new_levels.items() if orig_levels.get(mid) != lvl]
    updates = [
        {"id": rm_id_by_move[mid], "level": new_levels[mid]}
        for mid in changed_move_ids
        if mid in rm_id_by_move
    ]
    if updates:
        for i in range(0, len(updates), 1000):
            session.bulk_update_mappings(RepertoireMove, updates[i:i + 1000])
        session.flush()
    if auto_commit:
        session.commit()
    return changed_move_ids


def reconcile_repertoire_levels(
    session,
    fix_isolated=True,
    fix_gaps="none",
    promote_move_ids=None,
    forced_follow_pos_ids=None,
    auto_commit=False,
):
    """
    Unified DAG-aware level reconciler operating strictly over active, root-reachable moves.
    """
    graph = compute_active_path_levels(session)
    new_levels, metrics = _reconcile_in_memory(
        graph,
        fix_isolated=fix_isolated,
        fix_gaps=fix_gaps,
        promote_move_ids=promote_move_ids,
        forced_follow_pos_ids=forced_follow_pos_ids,
    )
    _apply_level_map_updates(session, graph, new_levels, auto_commit=auto_commit)
    return metrics


def zero_unreachable_active_priorities(session) -> int:
    """
    Sets Move.priority_score = 0.0 (and matching MovePriority rows across all Elos)
    on moves that are inactive or whose from_position_id is not reachable from the
    starting position via active moves.
    """
    graph = compute_active_path_levels(session)
    root_id = graph["root_id"]
    if root_id is None:
        return 0

    reachable_pos_ids = set(graph["path_lvl"].keys())
    active_mids = set(graph["move_level"].keys())

    rows = session.query(Move.id, Move.from_position_id, Move.priority_score).all()
    updates = []
    unreachable_mids = set()
    for mid, fid, prio in rows:
        is_reachable_active = (mid in active_mids) and (fid in reachable_pos_ids)
        if not is_reachable_active:
            unreachable_mids.add(mid)
            if (prio or 0.0) != 0.0:
                updates.append({"id": mid, "priority_score": 0.0})

    if updates:
        for i in range(0, len(updates), 1000):
            session.bulk_update_mappings(Move, updates[i:i + 1000])

    mp_updates = []
    if unreachable_mids:
        unreach_list = list(unreachable_mids)
        for i in range(0, len(unreach_list), 900):
            chunk = unreach_list[i:i + 900]
            for mp_id, mp_prio in (
                session.query(MovePriority.id, MovePriority.priority_score)
                .filter(MovePriority.move_id.in_(chunk))
                .all()
            ):
                if (mp_prio or 0.0) != 0.0:
                    mp_updates.append({"id": mp_id, "priority_score": 0.0})

    if mp_updates:
        for i in range(0, len(mp_updates), 1000):
            session.bulk_update_mappings(MovePriority, mp_updates[i:i + 1000])

    if updates or mp_updates:
        session.flush()
    return len(updates)


def _clamp_isolated_cone(graph, lvl_map, start_move_id):
    """
    Clamps `start_move_id` and its downstream isolated cone to active `path_lvl`,
    leaving unrelated branches untouched.
    """
    move_by_id = graph["move_by_id"]
    active_out = graph["active_out"]
    run_dijkstra = graph["_run_dijkstra"]
    edge = move_by_id.get(start_move_id)
    if not edge or start_move_id not in lvl_map:
        return

    from_id, to_id, _, _, _ = edge
    path_lvl = run_dijkstra(lvl_map)
    u_lvl = path_lvl.get(from_id)
    if u_lvl is None or u_lvl <= 0 or lvl_map[start_move_id] >= u_lvl:
        return

    lvl_map[start_move_id] = u_lvl
    cone_pos = {to_id} if to_id is not None else set()

    while True:
        path_lvl = run_dijkstra(lvl_map)
        changed = False
        for p in list(cone_pos):
            p_lvl = path_lvl.get(p)
            if p_lvl is None or p_lvl <= 0:
                continue
            for cmid in active_out.get(p, ()):
                if lvl_map[cmid] < p_lvl:
                    lvl_map[cmid] = p_lvl
                    changed = True
                    ctid = move_by_id[cmid][1]
                    if ctid is not None:
                        cone_pos.add(ctid)
        if not changed:
            break


def repair_single_level_issue(session, issue_type: str, move_id: int, strategy: str, auto_commit: bool = False) -> dict:
    """
    Repairs a single level-health issue (`orphaned_move` or `level_mismatch`) using the requested strategy.
    """
    graph = compute_active_path_levels(session)
    if graph["root_id"] is None or move_id not in graph["move_level"]:
        return {"success": False, "moves_changed": 0, "positions_changed": 0, "changed_move_ids": []}

    orig_levels = graph["move_level"]
    move_by_id = graph["move_by_id"]
    active_out = graph["active_out"]
    active_in = graph["active_in"]
    path_lvl = graph["path_lvl"]

    if issue_type == "orphaned_move":
        if strategy == "clamp_to_path":
            lvl_map = dict(orig_levels)
            _clamp_isolated_cone(graph, lvl_map, move_id)
            changed_ids = _apply_level_map_updates(session, graph, lvl_map, auto_commit=auto_commit)
            changed_pos = {move_by_id[mid][1] for mid in changed_ids if move_by_id[mid][1] is not None}
            return {
                "success": True,
                "moves_changed": len(changed_ids),
                "positions_changed": len(changed_pos),
                "changed_move_ids": changed_ids,
            }
        elif strategy == "promote_path":
            res = reconcile_repertoire_levels(
                session,
                fix_isolated=False,
                fix_gaps="none",
                promote_move_ids=[move_id],
                auto_commit=auto_commit,
            )
            changed_ids = res["changed_move_ids"]
            changed_pos = {move_by_id[mid][1] for mid in changed_ids if move_by_id[mid][1] is not None}
            return {
                "success": True,
                "moves_changed": len(changed_ids),
                "positions_changed": len(changed_pos),
                "changed_move_ids": changed_ids,
            }
    elif issue_type == "level_mismatch":
        from_id, to_id, _, _, _ = move_by_id[move_id]
        u_lvl = path_lvl.get(from_id)
        if u_lvl is None or u_lvl <= 0:
            return {"success": False, "moves_changed": 0, "positions_changed": 0, "changed_move_ids": []}

        if strategy == "promote_reply":
            lvl_map = dict(orig_levels)
            lvl_map[move_id] = u_lvl
            # Follow strictly forced single-move continuations so promoting our reply doesn't leave a 1-move island
            q = collections.deque([to_id] if to_id is not None else [])
            vis = set()
            while q:
                pid = q.popleft()
                if pid in vis:
                    continue
                vis.add(pid)
                outs = active_out.get(pid, ())
                if len(outs) == 1:
                    omid = outs[0]
                    if lvl_map[omid] > u_lvl:
                        lvl_map[omid] = u_lvl
                        tid = move_by_id[omid][1]
                        if tid is not None:
                            q.append(tid)
            changed_ids = _apply_level_map_updates(session, graph, lvl_map, auto_commit=auto_commit)
            changed_pos = {move_by_id[mid][1] for mid in changed_ids if move_by_id[mid][1] is not None}
            return {
                "success": True,
                "moves_changed": len(changed_ids),
                "positions_changed": len(changed_pos),
                "changed_move_ids": changed_ids,
            }
        elif strategy == "demote_opponent":
            outs = active_out.get(from_id, ())
            if not outs:
                return {"success": False, "moves_changed": 0, "positions_changed": 0, "changed_move_ids": []}
            min_out = min(orig_levels[omid] for omid in outs)
            lvl_map = dict(orig_levels)
            demoted = []
            for imid in active_in.get(from_id, ()):
                if move_by_id[imid][0] in path_lvl and lvl_map[imid] < min_out:
                    lvl_map[imid] = min_out
                    demoted.append(imid)
            for dmid in demoted:
                # Re-clamp any sibling branches under dmid's target if now isolated
                dtid = move_by_id[dmid][1]
                if dtid is not None:
                    pl_now = graph["_run_dijkstra"](lvl_map)
                    d_lvl = pl_now.get(dtid, 0)
                    for omid in active_out.get(dtid, ()):
                        if lvl_map[omid] < d_lvl:
                            _clamp_isolated_cone(graph, lvl_map, omid)
            changed_ids = _apply_level_map_updates(session, graph, lvl_map, auto_commit=auto_commit)
            changed_pos = {move_by_id[mid][1] for mid in changed_ids if move_by_id[mid][1] is not None}
            return {
                "success": True,
                "moves_changed": len(changed_ids),
                "positions_changed": len(changed_pos),
                "changed_move_ids": changed_ids,
            }

    return {"success": False, "moves_changed": 0, "positions_changed": 0, "changed_move_ids": []}


def _compute_level_health_repair_plan(session, gap_strategy: str = "none", variation_filter=None, max_ply=None):
    from opening_fenix.core.services.hole_finder_service import find_level_mismatches

    mismatches = find_level_mismatches(session, variation_filter=variation_filter, max_ply=max_ply)
    isolated_items = [m for m in mismatches if m.get("type") == "orphaned_move"]
    gap_items = [m for m in mismatches if m.get("type") == "level_mismatch"]
    isolated_entries = [m for m in isolated_items if m.get("is_entry_point", True)]
    gap_positions = len({m.get("from_position_id") or m.get("fen") for m in gap_items})

    graph = compute_active_path_levels(session)
    if graph["root_id"] is None:
        return graph, dict(graph["move_level"]), {
            "isolated_moves": len(isolated_items),
            "isolated_entries": len(isolated_entries),
            "gap_positions": gap_positions,
            "gap_moves": len(gap_items),
            "moves_changed": 0,
            "positions_changed": 0,
        }

    is_filtered = (variation_filter is not None) or (max_ply is not None)
    if not is_filtered:
        new_levels, metrics = _reconcile_in_memory(
            graph,
            fix_isolated=True,
            fix_gaps=gap_strategy if gap_strategy in ("promote_reply", "demote_opponent") else "none",
        )
        changed_ids = metrics["changed_move_ids"]
    else:
        lvl_map = dict(graph["move_level"])
        for item in isolated_entries:
            mid = item.get("move_id")
            if mid:
                _clamp_isolated_cone(graph, lvl_map, mid)
        if gap_strategy in ("promote_reply", "demote_opponent"):
            by_pos = collections.defaultdict(list)
            for item in gap_items:
                by_pos[item.get("from_position_id")].append(item)
            for from_pid, items in by_pos.items():
                if from_pid is None:
                    continue
                pl_now = graph["_run_dijkstra"](lvl_map)
                u_lvl = pl_now.get(from_pid)
                if u_lvl is None or u_lvl <= 0:
                    continue
                outs = graph["active_out"].get(from_pid, ())
                if not outs or not all(lvl_map[omid] > u_lvl for omid in outs):
                    continue
                if gap_strategy == "promote_reply":
                    best_omid = max(outs, key=lambda omid: (graph["move_by_id"][omid][2], -lvl_map[omid], -omid))
                    lvl_map[best_omid] = u_lvl
                elif gap_strategy == "demote_opponent":
                    min_out = min(lvl_map[omid] for omid in outs)
                    for imid in graph["active_in"].get(from_pid, ()):
                        if graph["move_by_id"][imid][0] in pl_now and lvl_map[imid] < min_out:
                            lvl_map[imid] = min_out
            for item in isolated_entries:
                mid = item.get("move_id")
                if mid:
                    _clamp_isolated_cone(graph, lvl_map, mid)
        changed_ids = [mid for mid, lvl in lvl_map.items() if graph["move_level"].get(mid) != lvl]
        new_levels = lvl_map

    changed_pos = {graph["move_by_id"][mid][1] for mid in changed_ids if graph["move_by_id"][mid][1] is not None}
    summary = {
        "isolated_moves": len(isolated_items),
        "isolated_entries": len(isolated_entries),
        "gap_positions": gap_positions,
        "gap_moves": len(gap_items),
        "moves_changed": len(changed_ids),
        "positions_changed": len(changed_pos),
    }
    return graph, new_levels, summary


def preview_level_health_repair(session, gap_strategy: str = "none", variation_filter=None, max_ply=None) -> dict:
    """Simulates bulk level-health repair in memory without writing to the DB."""
    _, _, summary = _compute_level_health_repair_plan(
        session, gap_strategy=gap_strategy, variation_filter=variation_filter, max_ply=max_ply
    )
    return summary


def apply_level_health_repair(session, gap_strategy: str = "none", variation_filter=None, max_ply=None, auto_commit: bool = False) -> dict:
    """Applies bulk level-health repair to the database."""
    graph, new_levels, summary = _compute_level_health_repair_plan(
        session, gap_strategy=gap_strategy, variation_filter=variation_filter, max_ply=max_ply
    )
    _apply_level_map_updates(session, graph, new_levels, auto_commit=auto_commit)
    return summary


def repair_repertoire_health(session, fast=False, auto_commit: bool = True):
    """
    Runs a set of maintenance tasks to ensure the repertoire is logically consistent.
    1. Repairs Gaps (Broken move chains)
    2. Reconciles Level Consistency (DAG-aware, active-only, never pulls rare transpositions to L1)
    3. Canonicalizes Castling UCIs
    """
    logger.info("Maintenance: Running repertoire health check...")

    # Load graph into memory once instead of running multi-pass full-table SQL scans per ply
    all_moves = session.query(Move.id, Move.from_position_id, Move.to_position_id).all()
    rep_rows = session.query(RepertoireMove.id, RepertoireMove.move_id, RepertoireMove.level).all()

    move_by_id = {m_id: (from_id, to_id) for m_id, from_id, to_id in all_moves}
    incoming_by_pos = {}
    outgoing_by_pos = {}
    for m_id, from_id, to_id in all_moves:
        outgoing_by_pos.setdefault(from_id, []).append(m_id)
        if to_id is not None:
            incoming_by_pos.setdefault(to_id, []).append(m_id)

    rep_level_by_move = {}
    for rm_id, m_id, lvl in rep_rows:
        eff_lvl = lvl if lvl is not None else 1
        rep_level_by_move[m_id] = eff_lvl

    # 1. Repair Gaps (propagate upwards in memory)
    gaps_fixed = 0
    new_rep_moves = []
    pos_with_rep_out = set()
    for m_id in rep_level_by_move:
        edge = move_by_id.get(m_id)
        if edge:
            pos_with_rep_out.add(edge[0])

    # Queue positions that have outgoing repertoire moves and check their unassigned incoming moves
    from collections import deque
    queue = deque(pos_with_rep_out)
    while queue:
        pos_id = queue.popleft()
        out_lvls = [rep_level_by_move[m_id] for m_id in outgoing_by_pos.get(pos_id, ()) if m_id in rep_level_by_move]
        if not out_lvls:
            continue
        min_out_lvl = min(out_lvls)
        for in_m_id in incoming_by_pos.get(pos_id, ()):
            if in_m_id not in rep_level_by_move:
                from_id, _ = move_by_id[in_m_id]
                in_lvls = [rep_level_by_move[pm_id] for pm_id in incoming_by_pos.get(from_id, ()) if pm_id in rep_level_by_move]
                lvl = min([min_out_lvl] + in_lvls) if in_lvls else min_out_lvl
                rep_level_by_move[in_m_id] = lvl
                new_rep_moves.append({'move_id': in_m_id, 'level': lvl, 'is_active': True})
                gaps_fixed += 1
                if not fast and from_id not in pos_with_rep_out:
                    pos_with_rep_out.add(from_id)
                    queue.append(from_id)

    if new_rep_moves:
        session.bulk_insert_mappings(RepertoireMove, new_rep_moves)
        session.flush()
        logger.info(f"Maintenance: Fixed {gaps_fixed} repertoire gaps.")

    # 2. Reconcile Level Consistency (DAG-aware, active-only, safe clamping)
    levels_updated = 0
    try:
        rec_res = reconcile_repertoire_levels(
            session,
            fix_isolated=True,
            fix_gaps="none",
            auto_commit=False,
        )
        levels_updated = rec_res.get("total_changed", 0)
    except Exception as e:
        logger.error(f"Maintenance: Error during level consistency repair: {e}")

    if levels_updated > 0:
        logger.info(f"Maintenance: Updated {levels_updated} levels for consistency.")

    # 3. Canonicalize Castling UCIs (Chess960 e1h1 -> Standard e1g1)
    repair_castling_ucis(session, auto_commit=False)

    if auto_commit:
        session.commit()
    else:
        session.flush()
    return gaps_fixed, levels_updated

def repair_castling_ucis(session, auto_commit: bool = True) -> int:
    """
    Finds moves where SAN represents castling (O-O, O-O-O) but UCI was stored in
    Chess960 / FRC format (e1h1, e1a1, e8h8, e8a8), and normalizes them to standard
    chess UCI (e1g1, e1c1, e8g8, e8c8).
    Handles potential uniqueness collisions if standard UCI already exists.
    """
    from opening_fenix.core.utils import CASTLE_FRC_TO_STD, CASTLING_SANS
    
    frc_moves = session.query(Move).filter(
        Move.san.in_(list(CASTLING_SANS)),
        Move.uci.in_(list(CASTLE_FRC_TO_STD.keys()))
    ).all()
    
    if not frc_moves:
        return 0
        
    fixed_count = 0
    for m in frc_moves:
        target_uci = CASTLE_FRC_TO_STD.get(m.uci)
        if not target_uci:
            continue
            
        # Check if target_uci already exists from the same position
        existing_std = session.query(Move).filter_by(
            from_position_id=m.from_position_id,
            uci=target_uci
        ).first()
        
        if existing_std:
            # Re-link or remove RepertoireMove referencing m
            rm_frc = session.query(RepertoireMove).filter_by(move_id=m.id).first()
            rm_std = session.query(RepertoireMove).filter_by(move_id=existing_std.id).first()
            if rm_frc and not rm_std:
                rm_frc.move_id = existing_std.id
            elif rm_frc and rm_std:
                session.delete(rm_frc)
            session.delete(m)
        else:
            m.uci = target_uci
            
        fixed_count += 1
        
    if fixed_count > 0:
        if auto_commit:
            session.commit()
        else:
            session.flush()
        logger.info(f"Maintenance: Repaired {fixed_count} castling UCI moves to standard notation.")
        
    return fixed_count

def repair_unassigned_moves(session) -> int:
    """
    Finds moves in the database that originate from a known repertoire position
    but lack an entry in `repertoire_moves` (e.g. leaf moves of variations
    from older PGN imports), and assigns them to the parent move's repertoire level.
    """
    from collections import deque
    total_fixed = 0

    start_pos = session.query(Position.id).filter_by(fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -").first()
    start_id = start_pos[0] if start_pos else None

    all_moves = session.query(Move.id, Move.from_position_id, Move.to_position_id).all()
    rep_rows = session.query(RepertoireMove.move_id, RepertoireMove.level).all()
    assigned_lvl = {m_id: (lvl if lvl is not None else 1) for m_id, lvl in rep_rows}

    outgoing_unassigned = {}
    pos_incoming_min = {}
    for m_id, from_id, to_id in all_moves:
        if m_id in assigned_lvl:
            if to_id is not None:
                lvl = assigned_lvl[m_id]
                prev = pos_incoming_min.get(to_id)
                if prev is None or lvl < prev:
                    pos_incoming_min[to_id] = lvl
        else:
            outgoing_unassigned.setdefault(from_id, []).append((m_id, to_id))

    if not outgoing_unassigned:
        return 0

    seed_positions = set(pos_incoming_min.keys())
    if start_id is not None and start_id not in pos_incoming_min:
        pos_incoming_min[start_id] = 1
        seed_positions.add(start_id)

    new_rows = []
    queue = deque(seed_positions)
    while queue:
        pos_id = queue.popleft()
        lvl = pos_incoming_min.get(pos_id)
        if lvl is None:
            continue
        unassigned_list = outgoing_unassigned.pop(pos_id, None)
        if not unassigned_list:
            continue
        for m_id, to_id in unassigned_list:
            new_rows.append({'move_id': m_id, 'level': lvl, 'is_active': True})
            total_fixed += 1
            if to_id is not None:
                prev = pos_incoming_min.get(to_id)
                if prev is None or lvl < prev:
                    pos_incoming_min[to_id] = lvl
                    queue.append(to_id)

    if new_rows:
        for i in range(0, len(new_rows), 1000):
            session.bulk_insert_mappings(RepertoireMove, new_rows[i:i + 1000])
        session.commit()
        logger.info(f"Maintenance: Repaired {total_fixed} unassigned leaf moves into repertoire levels.")

    return total_fixed

def repair_schema_and_orphans(session):
    """Placeholder for other diagnostic repairs if needed."""
    # This logic remains in CreatorBackend for now as it involves DatabaseManager's migrate
    pass
