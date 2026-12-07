from collections import deque
from typing import Any, Dict, List, Optional, Set, Tuple

import chess
from sqlalchemy import func

from opening_fenix.core.db.models import Move, Position, RepertoireLevel, RepertoireMove
from opening_fenix.core.utils import parse_variation_name


def format_prio_pct(priority: Optional[float]) -> str:
    """Formats a normalized [0.0, 1.0] priority score as a compact percentage string."""
    if priority is None or priority <= 0.0:
        return "—"
    if priority >= 0.9995:
        return "100%"
    pct = float(priority) * 100.0
    if pct < 0.01:
        return "<0.01%"
    if pct < 1.0:
        return f"{pct:.2f}%"
    return f"{pct:.1f}%"


def format_level_counts(level_counts: Optional[List[int]]) -> str:
    """Formats cumulative per-level move counts as slash-separated integers."""
    if not level_counts:
        return "0"
    return " / ".join(str(int(c)) for c in level_counts)


def _clean_tag(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    s = str(val).strip()
    return s if s else None


def _localize(raw_val: Optional[str], lang: Optional[str]) -> Optional[str]:
    if not raw_val:
        return None
    if raw_val == "Sonstiges":
        return "Sonstiges"
    if lang:
        parsed = parse_variation_name(raw_val, lang=lang)
        return parsed if parsed else raw_val
    return raw_val


def _norm_fen4(fen: Optional[str]) -> str:
    if not fen:
        return ""
    return " ".join(fen.strip().split()[:4])


def build_variation_tree_data(session, lang: Optional[str] = None) -> Dict[str, Any]:
    """Builds the 3-level variation hierarchy, clean anchor FENs, priorities, and
    cumulative active repertoire move counts per level in 3 bulk queries."""
    start_norm = _norm_fen4(chess.STARTING_FEN)
    if not session:
        return {
            "max_depth": 1,
            "levels": [1],
            "root": {"fen": chess.STARTING_FEN, "priority": 1.0, "level_counts": [0]},
            "nodes": [],
        }

    # 1. Repertoire levels
    level_rows = (
        session.query(RepertoireLevel.order)
        .order_by(RepertoireLevel.order)
        .all()
    )
    level_orders = [int(r[0]) for r in level_rows if r[0] is not None]
    if not level_orders:
        active_lvls = (
            session.query(RepertoireMove.level)
            .filter(RepertoireMove.is_active == True)
            .distinct()
            .order_by(RepertoireMove.level)
            .all()
        )
        level_orders = [int(r[0]) for r in active_lvls if r[0] is not None]
    if not level_orders:
        level_orders = [1]

    num_levels = len(level_orders)

    # 2. All positions
    pos_rows = session.query(
        Position.id,
        Position.fen,
        Position.variation_1,
        Position.variation_2,
        Position.variation_3,
        Position.cached_v1,
        Position.cached_v2,
        Position.cached_v3,
    ).all()

    if not pos_rows:
        return {
            "max_depth": 1,
            "levels": level_orders,
            "root": {"fen": chess.STARTING_FEN, "priority": 1.0, "level_counts": [0] * num_levels},
            "nodes": [],
        }

    pos_fen: Dict[int, str] = {}
    explicit_tags: Dict[int, Tuple[Optional[str], Optional[str], Optional[str]]] = {}
    cached_tags: Dict[int, Tuple[Optional[str], Optional[str], Optional[str]]] = {}
    start_pos_ids: List[int] = []

    for pid, fen, v1, v2, v3, cv1, cv2, cv3 in pos_rows:
        pos_fen[pid] = fen or ""
        explicit_tags[pid] = (_clean_tag(v1), _clean_tag(v2), _clean_tag(v3))
        cached_tags[pid] = (_clean_tag(cv1), _clean_tag(cv2), _clean_tag(cv3))
        if _norm_fen4(fen) == start_norm:
            start_pos_ids.append(pid)

    # 3. All moves outer-joined with RepertoireMove
    move_rows = (
        session.query(
            Move.id,
            Move.from_position_id,
            Move.to_position_id,
            Move.priority_score,
            RepertoireMove.level,
            RepertoireMove.is_active,
        )
        .outerjoin(RepertoireMove, RepertoireMove.move_id == Move.id)
        .all()
    )

    m_from: Dict[int, int] = {}
    m_to: Dict[int, int] = {}
    m_prio: Dict[int, float] = {}
    m_active: Dict[int, bool] = {}
    m_level: Dict[int, Optional[int]] = {}

    for mid, from_id, to_id, prio, rm_lvl, rm_active in move_rows:
        if mid not in m_from:
            m_from[mid] = from_id
            m_to[mid] = to_id
            m_prio[mid] = float(prio) if prio is not None else 0.0
            m_active[mid] = False
            m_level[mid] = None
        if rm_active:
            m_active[mid] = True
            lvl_val = int(rm_lvl) if rm_lvl is not None else 1
            prev_lvl = m_level[mid]
            m_level[mid] = lvl_val if prev_lvl is None else min(prev_lvl, lvl_val)

    children_map: Dict[int, List[int]] = {}
    parents_map: Dict[int, List[int]] = {}
    from_ids: Set[int] = set()
    to_ids: Set[int] = set()

    for mid, from_id in m_from.items():
        to_id = m_to[mid]
        children_map.setdefault(from_id, []).append(mid)
        parents_map.setdefault(to_id, []).append(mid)
        from_ids.add(from_id)
        if to_id is not None:
            to_ids.add(to_id)

    for pid, mids in parents_map.items():
        mids.sort(key=lambda mid: (-m_prio[mid], mid))

    pos_prio: Dict[int, float] = {}
    pos_max_in_prio: Dict[int, float] = {}
    for pid in pos_fen:
        in_mids = parents_map.get(pid)
        if in_mids:
            pos_prio[pid] = min(1.0, sum(m_prio[mid] for mid in in_mids))
            pos_max_in_prio[pid] = max(m_prio[mid] for mid in in_mids)
        else:
            pos_prio[pid] = 0.0
            pos_max_in_prio[pid] = 0.0

    # Determine graph roots & shortest ply depth
    root_ids: List[int] = list(dict.fromkeys(start_pos_ids + sorted(from_ids - to_ids)))
    for pid in sorted(pos_fen):
        if pid not in to_ids and pid not in root_ids:
            root_ids.append(pid)
    if not root_ids:
        root_ids = [min(pos_fen)]

    # Determine root FEN
    if start_pos_ids:
        root_fen = pos_fen[start_pos_ids[0]] or chess.STARTING_FEN
    else:
        root_fen = chess.STARTING_FEN
        if len(root_ids) == 1 and root_ids[0] in pos_fen:
            cand_fen = pos_fen[root_ids[0]]
            if cand_fen:
                try:
                    chess.Board(cand_fen)
                    root_fen = cand_fen
                except Exception:
                    pass

    pos_depth: Dict[int, int] = {}
    bfs_order: List[int] = []
    q: deque = deque()
    for rid in root_ids:
        if rid not in pos_depth:
            pos_depth[rid] = 0
            q.append(rid)

    while q:
        curr = q.popleft()
        if curr in pos_fen:
            bfs_order.append(curr)
        d = pos_depth[curr]
        for mid in children_map.get(curr, ()):
            nxt = m_to[mid]
            if nxt is not None and nxt not in pos_depth:
                pos_depth[nxt] = d + 1
                q.append(nxt)

    for pid in pos_fen:
        if pid not in pos_depth:
            pos_depth[pid] = 999999
            bfs_order.append(pid)

    # Resolve effective (raw) variation tuple for every position in BFS order
    resolved_raw: Dict[int, Tuple[Optional[str], Optional[str], Optional[str]]] = {}
    for pid in bfs_order:
        ev1, ev2, ev3 = explicit_tags[pid]
        cv1, cv2, cv3 = cached_tags[pid]

        p_v1 = p_v2 = p_v3 = None
        in_mids = parents_map.get(pid)
        if in_mids:
            best_parent = m_from[in_mids[0]]
            if best_parent in resolved_raw:
                p_v1, p_v2, p_v3 = resolved_raw[best_parent]

        eff1 = ev1 or cv1 or p_v1
        if ev1 and p_v1 and ev1 != p_v1:
            eff2 = ev2 or cv2
            eff3 = ev3 or cv3
        else:
            eff2 = ev2 or cv2 or p_v2
            if ev2 and p_v2 and ev2 != p_v2:
                eff3 = ev3 or cv3
            else:
                eff3 = ev3 or cv3 or p_v3

        if (eff2 or eff3) and not eff1:
            eff1 = "Sonstiges"
        if eff3 and not eff2:
            eff2 = "Sonstiges"

        resolved_raw[pid] = (eff1, eff2, eff3)

    # Localize display tags and build hierarchy
    is_all_lang = bool(lang and str(lang).strip().lower() == "all")
    resolved_disp: Dict[int, Tuple[Optional[str], Optional[str], Optional[str]]] = {}

    v1_map: Dict[str, Dict[str, Any]] = {}
    v2_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    v3_map: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    # Track best ranking tuple per node so anchor FEN selection never picks a deeper line when a shallower one exists
    best_rank_v1: Dict[str, Tuple[int, int, float, int]] = {}
    best_rank_v2: Dict[Tuple[str, str], Tuple[int, int, float, int]] = {}
    best_rank_v3: Dict[Tuple[str, str, str], Tuple[int, int, float, int]] = {}

    for pid in pos_fen:
        r1, r2, r3 = resolved_raw[pid]
        d1 = _localize(r1, lang) if r1 else None
        d2 = _localize(r2, lang) if r2 else None
        d3 = _localize(r3, lang) if r3 else None
        resolved_disp[pid] = (d1, d2, d3)

        ev1, ev2, ev3 = explicit_tags[pid]
        cv1, cv2, cv3 = cached_tags[pid]
        has_any_tag = any((ev1, ev2, ev3, cv1, cv2, cv3))
        if not has_any_tag or not d1:
            continue

        prio = pos_prio[pid]
        sort_prio = max(prio, pos_max_in_prio[pid])
        depth = pos_depth[pid]
        fen = pos_fen[pid]

        # V1 node
        has_exp_v1 = 1 if ev1 else 0
        is_exact_v1 = 1 if (ev1 and not ev2 and not ev3) else 0
        rank1 = (has_exp_v1, is_exact_v1, prio, -depth)
        f_name1 = (r1 or d1) if is_all_lang else d1
        if d1 not in v1_map:
            v1_map[d1] = {
                "name": d1,
                "raw_name": r1 or d1,
                "filter_name": f_name1,
                "level": 1,
                "fen": fen,
                "priority": prio,
                "_sort_prio": sort_prio,
                "level_counts": [0] * num_levels,
                "children": [],
            }
            best_rank_v1[d1] = rank1
        else:
            v1_map[d1]["_sort_prio"] = max(v1_map[d1]["_sort_prio"], sort_prio)
            if rank1 > best_rank_v1[d1]:
                best_rank_v1[d1] = rank1
                v1_map[d1]["fen"] = fen
                v1_map[d1]["priority"] = prio
                v1_map[d1]["raw_name"] = r1 or d1
                v1_map[d1]["filter_name"] = f_name1

        # V2 node
        if d2:
            k2 = (d1, d2)
            has_exp_v2 = 1 if ev2 else 0
            is_exact_v2 = 1 if (ev2 and not ev3) else 0
            rank2 = (has_exp_v2, is_exact_v2, prio, -depth)
            f_name2 = (r2 or d2) if is_all_lang else d2
            if k2 not in v2_map:
                v2_node = {
                    "name": d2,
                    "raw_name": r2 or d2,
                    "filter_name": f_name2,
                    "level": 2,
                    "fen": fen,
                    "priority": prio,
                    "_sort_prio": sort_prio,
                    "level_counts": [0] * num_levels,
                    "children": [],
                }
                v2_map[k2] = v2_node
                v1_map[d1]["children"].append(v2_node)
                best_rank_v2[k2] = rank2
            else:
                v2_map[k2]["_sort_prio"] = max(v2_map[k2]["_sort_prio"], sort_prio)
                if rank2 > best_rank_v2[k2]:
                    best_rank_v2[k2] = rank2
                    v2_map[k2]["fen"] = fen
                    v2_map[k2]["priority"] = prio
                    v2_map[k2]["raw_name"] = r2 or d2
                    v2_map[k2]["filter_name"] = f_name2

            # V3 node
            if d3:
                k3 = (d1, d2, d3)
                has_exp_v3 = 1 if ev3 else 0
                is_exact_v3 = 1 if ev3 else 0
                rank3 = (has_exp_v3, is_exact_v3, prio, -depth)
                f_name3 = (r3 or d3) if is_all_lang else d3
                if k3 not in v3_map:
                    v3_node = {
                        "name": d3,
                        "raw_name": r3 or d3,
                        "filter_name": f_name3,
                        "level": 3,
                        "fen": fen,
                        "priority": prio,
                        "_sort_prio": sort_prio,
                        "level_counts": [0] * num_levels,
                        "children": [],
                    }
                    v3_map[k3] = v3_node
                    v2_map[k2]["children"].append(v3_node)
                    best_rank_v3[k3] = rank3
                else:
                    v3_map[k3]["_sort_prio"] = max(v3_map[k3]["_sort_prio"], sort_prio)
                    if rank3 > best_rank_v3[k3]:
                        best_rank_v3[k3] = rank3
                        v3_map[k3]["fen"] = fen
                        v3_map[k3]["priority"] = prio
                        v3_map[k3]["raw_name"] = r3 or d3
                        v3_map[k3]["filter_name"] = f_name3

    # Compute cumulative active repertoire move counts per level (all sides)
    root_counts = [0] * num_levels
    for li, max_lvl in enumerate(level_orders):
        counted_moves: Set[int] = set()
        visited_pos: Set[int] = set(root_ids)
        bfs_q: deque = deque(root_ids)

        while bfs_q:
            curr = bfs_q.popleft()
            for mid in children_map.get(curr, ()):
                if not m_active.get(mid):
                    continue
                lvl = m_level.get(mid)
                if lvl is None or lvl > max_lvl:
                    continue

                if mid not in counted_moves:
                    counted_moves.add(mid)
                    root_counts[li] += 1
                    to_pid = m_to[mid]
                    if to_pid in resolved_disp:
                        td1, td2, td3 = resolved_disp[to_pid]
                        if td1 and td1 in v1_map:
                            v1_map[td1]["level_counts"][li] += 1
                            if td2 and (td1, td2) in v2_map:
                                v2_map[(td1, td2)]["level_counts"][li] += 1
                                if td3 and (td1, td2, td3) in v3_map:
                                    v3_map[(td1, td2, td3)]["level_counts"][li] += 1

                to_pid = m_to[mid]
                if to_pid is not None and to_pid not in visited_pos:
                    visited_pos.add(to_pid)
                    bfs_q.append(to_pid)

    # Sort each level by descending priority (keeping "Sonstiges" at the bottom)
    def _sort_nodes(node_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for n in node_list:
            if n["children"]:
                n["children"] = _sort_nodes(n["children"])
        node_list.sort(key=lambda n: n["name"].lower())
        node_list.sort(
            key=lambda n: (0 if n["name"] == "Sonstiges" else 1, float(n.get("_sort_prio", n["priority"]))),
            reverse=True,
        )
        for n in node_list:
            n.pop("_sort_prio", None)
        return node_list

    nodes = _sort_nodes(list(v1_map.values()))

    max_depth = 1
    for n1 in nodes:
        if n1["children"]:
            max_depth = max(max_depth, 2)
            for n2 in n1["children"]:
                if n2["children"]:
                    max_depth = 3
                    break
        if max_depth == 3:
            break

    return {
        "max_depth": max_depth,
        "levels": level_orders,
        "root": {
            "fen": root_fen,
            "priority": 1.0,
            "level_counts": root_counts,
        },
        "nodes": nodes,
    }
