import collections
import heapq
import json
import os
import sys
import subprocess
import time
import chess
import chess.engine
from typing import Optional, Callable, Dict, Any, List, Set
from sqlalchemy.orm import Session
from opening_fenix.core.models import Position, Move, RepertoireMove, RepertoireLevel, LichessData, Metadata
from opening_fenix.core.db.database import DatabaseManager, commit_with_retry
from opening_fenix.core.utils import get_repertoire_db_path, CASTLING_ALT, CASTLING_SANS, get_configured_engine_hash, clamp_engine_hash_to_available_ram
from opening_fenix.core.engine import disable_engine_power_throttling
from opening_fenix.core.services.engine_cache_service import EngineCacheService
from opening_fenix.core.logger import logger

VALID_EXEMPT_MODES = ("holes", "unanswered", "level_check", "priority", "level_down", "transpositions")
LEGACY_EXEMPT_MODES = frozenset({"holes", "unanswered", "transpositions"})


def parse_exempt_modes(raw: Optional[str], legacy_flag: bool = False) -> Set[str]:
    """Parses Position.hole_exempt_modes into a set of mode names, with legacy boolean fallback."""
    if raw:
        modes = {m.strip() for m in str(raw).split(",") if m.strip()}
        if modes:
            return modes
    if legacy_flag:
        return set(LEGACY_EXEMPT_MODES)
    return set()


def get_exempt_fens(session: Session, mode: str) -> Set[str]:
    """Returns normalized 4-field FENs ignored for the given Search / Transpositions mode."""
    exempt: Set[str] = set()
    rows = session.query(Position.fen, Position.hole_exempt_modes, Position.is_hole_exempt).all()
    for fen, raw_modes, legacy_flag in rows:
        if not fen:
            continue
        if mode in parse_exempt_modes(raw_modes, bool(legacy_flag)):
            exempt.add(" ".join(fen.strip().split(" ")[:4]))
    return exempt


def get_lichess_data_coverage(session: Session, elo_range: str = "high") -> Dict[str, Any]:
    """
    Computes how many active reachable repertoire positions have cached Lichess Explorer data.
    Used by Hole Finder UI to warn users before scanning an un-fetched repertoire.
    """
    if not session:
        return {
            "total_positions": 0,
            "covered_positions": 0,
            "coverage_pct": 100.0,
            "has_requested_elo": True,
            "effective_elo": elo_range,
        }

    id_to_fen = dict(session.query(Position.id, Position.fen).all())
    sp = session.query(Position.id).filter(
        Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
    ).first()

    if sp:
        root_id = sp[0]
        rep_edges = (
            session.query(Move.from_position_id, Move.to_position_id)
            .join(RepertoireMove, Move.id == RepertoireMove.move_id)
            .filter(RepertoireMove.is_active == True)
            .all()
        )
        adj = collections.defaultdict(list)
        for fid, tid in rep_edges:
            if tid:
                adj[fid].append(tid)

        visited = {root_id}
        q = collections.deque([root_id])
        while q:
            pid = q.popleft()
            for nxt in adj.get(pid, []):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        active_fens = {" ".join(id_to_fen[pid].split()[:4]) for pid in visited if id_to_fen.get(pid)}
    else:
        active_fens = {" ".join(f.split()[:4]) for f in id_to_fen.values() if f}

    total_positions = len(active_fens)
    if total_positions == 0:
        return {
            "total_positions": 0,
            "covered_positions": 0,
            "coverage_pct": 100.0,
            "has_requested_elo": True,
            "effective_elo": elo_range,
        }

    req_fens = {
        " ".join(row[0].split()[:4])
        for row in session.query(LichessData.fen).filter_by(elo_range=elo_range).all()
        if row[0]
    }
    has_requested_elo = len(req_fens) > 0
    effective_elo = elo_range if has_requested_elo else None
    effective_fens = req_fens

    if not effective_fens:
        meta_elo = session.query(Metadata).filter(Metadata.key.in_(["elo", "lichess_elo"])).all()
        for m_e in meta_elo:
            cand_elo = m_e.value.strip() if m_e.value else ""
            if cand_elo and cand_elo != elo_range:
                cand_fens = {
                    " ".join(row[0].split()[:4])
                    for row in session.query(LichessData.fen).filter_by(elo_range=cand_elo).all()
                    if row[0]
                }
                if cand_fens:
                    effective_elo = cand_elo
                    effective_fens = cand_fens
                    break
        if not effective_fens:
            first_ld = session.query(LichessData.elo_range).first()
            if first_ld and first_ld[0]:
                effective_elo = first_ld[0]
                effective_fens = {
                    " ".join(row[0].split()[:4])
                    for row in session.query(LichessData.fen).filter_by(elo_range=effective_elo).all()
                    if row[0]
                }

    covered_positions = len(active_fens & effective_fens)
    coverage_pct = round((covered_positions / total_positions) * 100.0, 1)
    return {
        "total_positions": total_positions,
        "covered_positions": covered_positions,
        "coverage_pct": coverage_pct,
        "has_requested_elo": has_requested_elo,
        "effective_elo": effective_elo,
    }


def _tag_matches_variation(raw_val: Optional[str], target: str) -> bool:
    """Matches a variation column value against either a raw string or a localized name inside JSON."""
    if not raw_val or not target:
        return False
    if raw_val == target:
        return True
    try:
        from opening_fenix.core.utils import get_multilingual_variation_dict
        v_dict = get_multilingual_variation_dict(raw_val)
        return target in v_dict.values()
    except Exception:
        return False


def _resolve_variation_allowed_pids(session: Session, variation_filter) -> Optional[set[int]]:
    """
    Resolves a hierarchical variation filter `(v1, v2)` or string `v1` to the set of matching Position IDs.
    Returns None when no variation filter is active.
    """
    if not variation_filter or not session:
        return None

    if isinstance(variation_filter, (list, tuple)):
        fv1 = variation_filter[0] if len(variation_filter) > 0 else None
        fv2 = variation_filter[1] if len(variation_filter) > 1 else None
    else:
        fv1, fv2 = variation_filter, None

    if not fv1 and not fv2:
        return None

    rows = session.query(
        Position.id,
        Position.variation_1,
        Position.variation_2,
        Position.variation_3,
        Position.cached_v1,
        Position.cached_v2,
        Position.cached_v3,
    ).all()

    allowed = set()
    for pid, v1, v2, v3, cv1, cv2, cv3 in rows:
        tags = [t for t in (v1, v2, v3, cv1, cv2, cv3) if t]
        if fv1:
            if fv1 == "Sonstiges":
                has_v1 = bool(v1 or cv1)
                if has_v1 and not any(_tag_matches_variation(t, fv1) for t in tags):
                    continue
            elif not any(_tag_matches_variation(t, fv1) for t in tags):
                continue
        if fv2 and not any(_tag_matches_variation(t, fv2) for t in tags):
            continue
        allowed.add(pid)
    return allowed


def _extract_info_item(info_res):
    if isinstance(info_res, list):
        return info_res[0] if info_res else {}
    return info_res if isinstance(info_res, dict) else {}


def _extract_pv_and_score(info_res):
    item = _extract_info_item(info_res)
    pv = item.get("pv", [])
    uci = pv[0].uci().lower() if pv else None
    s_obj = item.get("score")
    score_val = s_obj.relative.score(mate_score=10000) if s_obj else None
    return uci, score_val


def _hole_uci_matches(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    al, bl = a.strip().lower(), b.strip().lower()
    return al == bl or CASTLING_ALT.get(al) == bl or CASTLING_ALT.get(bl) == al


def _hole_resolve_legal_move(board_obj: chess.Board, uci_str: str) -> Optional[chess.Move]:
    for cand in (uci_str, CASTLING_ALT.get(uci_str, "")):
        if not cand:
            continue
        try:
            m_obj = chess.Move.from_uci(cand)
            if m_obj in board_obj.legal_moves:
                return m_obj
        except Exception:
            continue
    return None


def evaluate_single_hole_move(
    clean_fen: str,
    move_uci: str,
    depth: int = 22,
    engine_path: Optional[str] = None,
    threads_count: int = 1,
    hash_size: Optional[int] = None,
    engine: Optional[Any] = None,
    cache_service: Optional[EngineCacheService] = None,
    parent_eval_memo: Optional[Dict[str, Dict[str, Any]]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Evaluates a single missing opponent move (cache-first, parent depth vs child depth-1)."""
    result: Dict[str, Any] = {
        "eval_loss": None,
        "eval_loss_cp": None,
        "best_move_uci": None,
        "eval_depth": depth,
        "eval_skipped": False,
        "eval_pending": False,
    }
    m_u = (move_uci or "").strip().lower()
    cf = " ".join(str(clean_fen or "").split(" ")[:4])
    if not m_u or not cf:
        return result

    own_cache = cache_service is None
    if own_cache:
        cache_service = EngineCacheService()
    memo = parent_eval_memo if parent_eval_memo is not None else {}
    active_engine = engine
    own_engine = False
    child_depth = max(1, depth - 1)
    creationflags = (0x08000000 | 0x00004000) if sys.platform == "win32" else 0

    def _ensure_engine():
        nonlocal active_engine, own_engine
        if active_engine is not None:
            return active_engine
        if not (engine_path and os.path.exists(engine_path)):
            return None
        try:
            active_engine = chess.engine.SimpleEngine.popen_uci(engine_path, creationflags=creationflags)
            own_engine = True
            disable_engine_power_throttling(active_engine)
            eng_cfg = {}
            if "Threads" in active_engine.options:
                eng_cfg["Threads"] = threads_count
            if "Hash" in active_engine.options:
                eng_cfg["Hash"] = clamp_engine_hash_to_available_ram(
                    hash_size if hash_size is not None else get_configured_engine_hash()
                )
            if eng_cfg:
                active_engine.configure(eng_cfg)
            return active_engine
        except Exception as e:
            logger.warning(f"Could not start engine for single hole eval: {e}")
            return None

    try:
        parent_entry = memo.get(cf)
        if parent_entry is None and cache_service is not None:
            try:
                cached_eval = cache_service.get_eval_data(cf, min_depth=depth)
                if cached_eval and cached_eval.get("best_score") is not None and cached_eval.get("best_uci"):
                    parent_entry = {
                        "best_uci": str(cached_eval["best_uci"]).strip().lower(),
                        "best_score": cached_eval["best_score"],
                        "moves": dict(cached_eval.get("moves") or {}),
                    }
                    memo[cf] = parent_entry
            except Exception:
                pass

        board = chess.Board(cf)
        if parent_entry is None:
            if cancel_check and cancel_check():
                return result
            eng = _ensure_engine()
            if eng is not None and board.legal_moves.count() > 0:
                try:
                    parent_res = eng.analyse(board, chess.engine.Limit(depth=depth))
                    best_uci, best_score = _extract_pv_and_score(parent_res)
                    if best_uci and best_score is not None:
                        parent_entry = {
                            "best_uci": best_uci,
                            "best_score": best_score,
                            "moves": {best_uci: best_score},
                        }
                        memo[cf] = parent_entry
                        if cache_service is not None:
                            try:
                                cache_service.set_eval_data(cf, depth, best_uci, dict(parent_entry))
                            except Exception:
                                pass
                except Exception as e:
                    logger.debug(f"Engine parent analysis error on FEN {cf}: {e}")

        if parent_entry is None:
            return result

        best_uci = parent_entry["best_uci"]
        best_score = parent_entry["best_score"]
        result["best_move_uci"] = best_uci

        if _hole_uci_matches(m_u, best_uci):
            result["eval_loss"] = 0.0
            result["eval_loss_cp"] = 0
            return result

        score_m = parent_entry["moves"].get(m_u)
        if score_m is None:
            alt_u = CASTLING_ALT.get(m_u)
            if alt_u:
                score_m = parent_entry["moves"].get(alt_u)

        if score_m is None:
            m_obj = _hole_resolve_legal_move(board, m_u)
            if m_obj is not None:
                child_board = board.copy()
                child_board.push(m_obj)
                if child_board.is_checkmate():
                    score_m = 10000
                elif (
                    child_board.is_stalemate()
                    or child_board.is_insufficient_material()
                    or child_board.can_claim_threefold_repetition()
                    or child_board.is_fifty_moves()
                ):
                    score_m = 0
                else:
                    child_cf = " ".join(child_board.fen().split(" ")[:4])
                    child_best_score = None
                    if cache_service is not None:
                        try:
                            cached_child = cache_service.get_eval_data(child_cf, min_depth=child_depth)
                            if cached_child and cached_child.get("best_score") is not None:
                                child_best_score = cached_child["best_score"]
                        except Exception:
                            child_best_score = None
                    if child_best_score is None and not (cancel_check and cancel_check()):
                        eng = _ensure_engine()
                        if eng is not None:
                            try:
                                child_res = eng.analyse(child_board, chess.engine.Limit(depth=child_depth))
                                child_best_uci, child_best_score = _extract_pv_and_score(child_res)
                                if child_best_uci and child_best_score is not None and cache_service is not None:
                                    try:
                                        cache_service.set_eval_data(
                                            child_cf,
                                            child_depth,
                                            child_best_uci,
                                            {
                                                "best_uci": child_best_uci,
                                                "best_score": child_best_score,
                                                "moves": {child_best_uci: child_best_score},
                                            },
                                        )
                                    except Exception:
                                        pass
                            except Exception as e:
                                logger.debug(f"Engine child analysis error on FEN {child_cf}: {e}")
                    if child_best_score is not None:
                        score_m = -child_best_score

                if score_m is not None:
                    parent_entry["moves"][m_u] = score_m
                    if cache_service is not None:
                        try:
                            cache_service.set_eval_data(
                                cf,
                                depth,
                                best_uci,
                                {
                                    "best_uci": best_uci,
                                    "best_score": best_score,
                                    "moves": {m_u: score_m},
                                },
                            )
                        except Exception:
                            pass

        if score_m is not None and best_score is not None:
            loss_cp = max(0, best_score - score_m)
            result["eval_loss"] = round(loss_cp / 100.0, 2)
            result["eval_loss_cp"] = loss_cp
    except Exception as e:
        logger.debug(f"evaluate_single_hole_move error on {cf} {m_u}: {e}")
    finally:
        if own_engine and active_engine is not None:
            try:
                active_engine.quit()
            except Exception:
                pass
        if own_cache and cache_service is not None:
            try:
                cache_service.close()
            except Exception:
                pass

    return result


def run_hole_finder_task(repo_name, is_test, threshold, elo_range, mode="holes", level=None, find_rare=False,
                        engine_path=None, threads_count=1, item_callback=None, cancel_check=None, engine=None,
                        depth=22, progress_callback=None, recheck_unadded: bool = False, hash_size: Optional[int] = None,
                        variation_filter=None, max_ply: Optional[int] = None, max_results: Optional[int] = None,
                        max_eval_count: Optional[int] = 5, initial_list_callback=None):
    """
    Stand-alone task to find repertoire holes or priority mismatches.
    Creates its own DB session for thread safety.
    """
    db_path = get_repertoire_db_path(repo_name, is_test)
    db_manager = DatabaseManager(db_path)
    session = db_manager.get_session()
    
    try:
        if mode == "holes":
            return find_repertoire_holes(
                session, threshold, elo_range,
                include_user_gaps=False,
                engine_path=engine_path,
                threads_count=threads_count,
                depth=depth,
                item_callback=item_callback,
                cancel_check=cancel_check,
                hash_size=hash_size,
                variation_filter=variation_filter,
                max_ply=max_ply,
                max_results=max_results,
                max_eval_count=max_eval_count,
                initial_list_callback=initial_list_callback,
            )
        elif mode == "unanswered":
            return find_unanswered_moves(
                session,
                threshold=threshold,
                cancel_check=cancel_check,
                item_callback=item_callback,
                progress_callback=progress_callback,
                variation_filter=variation_filter,
                max_ply=max_ply,
            )
        elif mode == "level_check":
            return find_level_mismatches(
                session,
                cancel_check=cancel_check,
                variation_filter=variation_filter,
                max_ply=max_ply,
            )
        elif mode == "transpositions":
            return find_repertoire_transpositions(
                session,
                elo_range,
                engine_path=engine_path,
                threads_count=threads_count,
                item_callback=item_callback,
                cancel_check=cancel_check,
                engine=engine,
                depth=depth,
                progress_callback=progress_callback,
                recheck_unadded=recheck_unadded,
                hash_size=hash_size,
            )
        else:
            return find_priority_mismatches(
                session,
                level,
                threshold,
                find_rare=find_rare,
                cancel_check=cancel_check,
                variation_filter=variation_filter,
                max_ply=max_ply,
            )
    finally:
        session.close()
        db_manager.close()

def find_repertoire_holes(session: Session, threshold: float, elo_range: str = "high",
                          include_user_gaps: bool = True,
                          engine_path: Optional[str] = None,
                          threads_count: int = 1,
                          depth: int = 22,
                          item_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
                          cancel_check: Optional[Callable[[], bool]] = None,
                          engine: Optional[Any] = None,
                          cache_service: Optional[EngineCacheService] = None,
                          hash_size: Optional[int] = None,
                          variation_filter=None,
                          max_ply: Optional[int] = None,
                          max_results: Optional[int] = None,
                          max_eval_count: Optional[int] = 5,
                          initial_list_callback: Optional[Callable[[List[Dict[str, Any]]], None]] = None):
    """Ported logic from CreatorBackend.find_repertoire_holes"""
    threshold_val = threshold / 100.0
    allowed_pids = _resolve_variation_allowed_pids(session, variation_filter)
    
    # Get Repertoire Color
    m = session.query(Metadata).filter_by(key="color").first()
    user_turn_char = m.value[0].lower() if (m and m.value) else 'w'

    # 1. Pre-fetch
    all_moves_db = session.query(Move).all()
    rep_move_ids = {
        rm.move_id
        for rm in session.query(RepertoireMove.move_id).filter_by(is_active=True).all()
    }

    all_moves_from = collections.defaultdict(list)
    rep_moves_from = collections.defaultdict(list)
    for m in all_moves_db:
        all_moves_from[m.from_position_id].append(m)
        if m.id in rep_move_ids:
            rep_moves_from[m.from_position_id].append(m)

    id_to_fen = dict(session.query(Position.id, Position.fen).all())

    lichess_cache = {}
    rows = session.query(LichessData).filter_by(elo_range=elo_range).all()
    if not rows:
        # Fallback to the repertoire's saved lichess_elo / elo metadata, or any available elo_range in DB
        meta_elo = session.query(Metadata).filter(Metadata.key.in_(["elo", "lichess_elo"])).all()
        for m_e in meta_elo:
            if m_e.value and m_e.value.strip() != elo_range:
                rows = session.query(LichessData).filter_by(elo_range=m_e.value.strip()).all()
                if rows: break
        if not rows:
            first_ld = session.query(LichessData.elo_range).first()
            if first_ld:
                rows = session.query(LichessData).filter_by(elo_range=first_ld[0]).all()

    for ld in rows:
        clean = " ".join(ld.fen.split(" ")[:4])
        try:
            lichess_cache[clean] = json.loads(ld.moves_json)
        except Exception: pass

    exempt_fens = get_exempt_fens(session, "holes")

    def covered_ucis_for(pid):
        ucis = set()
        for m in rep_moves_from.get(pid, []):
            u = m.uci.strip().lower()
            ucis.add(u)
            if m.san in CASTLING_SANS:
                alt = CASTLING_ALT.get(u)
                if alt: ucis.add(alt)
        return ucis

    # 2. Root
    sp = session.query(Position.id).filter(
        Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
    ).first()
    if not sp: return []
    root_id = sp[0]

    # 3. BFS
    reach_probs = {root_id: 1.0}
    pos_by_depth = []
    bfs_queue = collections.deque([(root_id, 0)])
    bfs_visited = set()

    while bfs_queue:
        pid, d = bfs_queue.popleft()
        if pid in bfs_visited: continue
        bfs_visited.add(pid)
        if d > 150: continue

        while len(pos_by_depth) <= d: pos_by_depth.append([])
        pos_by_depth[d].append(pid)

        fen = id_to_fen.get(pid, "")
        parts = fen.split(" ")
        is_user = len(parts) > 1 and parts[1] == user_turn_char

        nexts = rep_moves_from.get(pid, []) if is_user else all_moves_from.get(pid, [])
        for m in nexts:
            if m.to_position_id and m.to_position_id not in bfs_visited:
                bfs_queue.append((m.to_position_id, d + 1))

    # 4. Propagation
    holes = []
    for d, depth_list in enumerate(pos_by_depth):
        within_depth = (max_ply is None or (d + 1) <= max_ply)
        for pid in depth_list:
            p_reach = reach_probs.get(pid, 0.0)
            fen = id_to_fen.get(pid)
            if not fen: continue
            clean_fen = " ".join(fen.split(" ")[:4])
            is_exempt = clean_fen in exempt_fens
            pos_matches_filter = within_depth and (allowed_pids is None or pid in allowed_pids)

            parts = clean_fen.split(" ")
            is_user = len(parts) > 1 and parts[1] == user_turn_char
            rep_moves = rep_moves_from.get(pid, [])
            
            # --- FEATURE: REPERTOIRE GAP DETECTION (User turn but no moves) ---
            # These should show up regardless of threshold_val when user gaps are requested
            if is_user and not rep_moves:
                if include_user_gaps and not is_exempt and pos_matches_filter:
                    holes.append({
                        "fen": clean_fen,
                        "move_san": "—",
                        "type": "repertoire_gap",
                        "popularity": p_reach * 100,
                        "ply_depth": d,
                    })

            if p_reach <= 0.0 or p_reach < threshold_val:
                continue

            if is_user:
                if not rep_moves:
                    # User candidate logic (Lichess suggestions)
                    if include_user_gaps and not is_exempt and pos_matches_filter:
                        lichess_moves = lichess_cache.get(clean_fen, {})
                        total_games = sum(v.get('total', 0) for v in lichess_moves.values())
                        if total_games > 0:
                            for uci, stats in lichess_moves.items():
                                move_total = stats.get('total', 0)
                                p_move = move_total / total_games
                                p_total = p_reach * p_move
                                if p_total >= threshold_val:
                                    move_san = stats.get('san')
                                    if not move_san:
                                        try:
                                            board = chess.Board(clean_fen)
                                            move = chess.Move.from_uci(uci)
                                            move_san = board.san(move)
                                        except Exception:
                                            move_san = uci
                                            
                                    holes.append({
                                        "fen": clean_fen,
                                        "move_san": move_san,
                                        "type": "user",
                                        "popularity": p_total * 100,
                                        "ply_depth": d,
                                    })
                else:
                    p_next = p_reach
                    for m in rep_moves:
                        if m.to_position_id:
                            reach_probs[m.to_position_id] = max(reach_probs.get(m.to_position_id, 0.0), p_next)
            else:
                lichess_moves = lichess_cache.get(clean_fen, {})
                total_games = sum(v.get('total', 0) for v in lichess_moves.values())
                if total_games == 0:
                    out_moves = all_moves_from.get(pid, [])
                    if out_moves:
                        p_next = p_reach / len(out_moves)
                        for m in out_moves:
                            if m.to_position_id:
                                reach_probs[m.to_position_id] = max(reach_probs.get(m.to_position_id, 0.0), p_next)
                    continue

                covered = covered_ucis_for(pid)
                for uci, stats in lichess_moves.items():
                    move_total = stats.get('total', 0)
                    if move_total == 0: continue
                    norm_uci = uci.strip().lower()
                    p_move = move_total / total_games
                    p_total = p_reach * p_move

                    if norm_uci in covered or CASTLING_ALT.get(norm_uci, '') in covered:
                        for m in rep_moves:
                            m_uci = m.uci.strip().lower()
                            if m_uci == norm_uci or CASTLING_ALT.get(m_uci, '') == norm_uci:
                                if m.to_position_id:
                                    reach_probs[m.to_position_id] = max(reach_probs.get(m.to_position_id, 0.0), p_total)
                                break
                    else:
                        meets_threshold = (p_total > 0.0) if threshold_val <= 0.0 else (p_total >= threshold_val)
                        if meets_threshold and not is_exempt and pos_matches_filter:
                            move_san = stats.get('san')
                            if not move_san:
                                try:
                                    board = chess.Board(clean_fen)
                                    move = chess.Move.from_uci(uci)
                                    move_san = board.san(move)
                                except Exception:
                                    move_san = uci

                            holes.append({
                                "fen": clean_fen,
                                "move_san": move_san,
                                "move_uci": norm_uci,
                                "type": "opponent",
                                "popularity": p_total * 100,
                                "pos_prio": p_move * 100.0,
                                "ply_depth": d,
                                "eval_loss": None,
                                "eval_loss_cp": None,
                                "best_move_uci": None,
                                "eval_depth": depth,
                                "eval_skipped": False,
                            })

    holes.sort(key=lambda x: x['popularity'], reverse=True)
    if max_results is not None and max_results > 0 and len(holes) > max_results:
        holes = holes[:max_results]

    # Engine loss evaluation & live streaming (Parent at `depth` vs. Child at `depth - 1`)
    def _extract_info_item(info_res):
        if isinstance(info_res, list):
            return info_res[0] if info_res else {}
        return info_res if isinstance(info_res, dict) else {}

    def _extract_pv_and_score(info_res):
        item = _extract_info_item(info_res)
        pv = item.get("pv", [])
        uci = pv[0].uci().lower() if pv else None
        s_obj = item.get("score")
        score_val = s_obj.relative.score(mate_score=10000) if s_obj else None
        return uci, score_val

    def _uci_matches(a: Optional[str], b: Optional[str]) -> bool:
        if not a or not b:
            return False
        al, bl = a.strip().lower(), b.strip().lower()
        return al == bl or CASTLING_ALT.get(al) == bl or CASTLING_ALT.get(bl) == al

    def _resolve_legal_move(board_obj: chess.Board, uci_str: str) -> Optional[chess.Move]:
        for cand in (uci_str, CASTLING_ALT.get(uci_str, "")):
            if not cand:
                continue
            try:
                m_obj = chess.Move.from_uci(cand)
                if m_obj in board_obj.legal_moves:
                    return m_obj
            except Exception:
                continue
        return None

    has_engine = bool(engine or (engine_path and os.path.exists(engine_path)))
    if holes:
        eval_limit = (
            max_eval_count
            if (max_eval_count is not None and max_eval_count > 0)
            else len(holes)
        )
        own_cache = cache_service is None
        if own_cache:
            cache_service = EngineCacheService()
        active_engine = engine
        creationflags = 0
        if sys.platform == "win32":
            creationflags = 0x08000000 | 0x00004000  # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS

        unique_fens = list(dict.fromkeys(h["fen"] for h in holes if h.get("move_uci")))
        eval_cache_map = {}
        if cache_service is not None and unique_fens and hasattr(cache_service, "get_eval_data_batch"):
            try:
                eval_cache_map = cache_service.get_eval_data_batch(unique_fens, min_depth=depth)
            except Exception:
                eval_cache_map = {}

        parent_eval_memo: Dict[str, Dict[str, Any]] = {}
        child_depth = max(1, depth - 1)
        engine_failed = False

        # Pre-populate cached evals and emit initial list immediately before starting Stockfish
        if initial_list_callback is not None:
            for idx, h in enumerate(holes):
                m_u = (h.get("move_uci") or "").strip().lower()
                clean_fen = " ".join(h["fen"].split(" ")[:4])
                h["eval_depth"] = depth
                h["eval_pending"] = False
                h["eval_skipped"] = False
                if not m_u:
                    continue

                parent_entry = parent_eval_memo.get(clean_fen)
                if parent_entry is None:
                    cached_eval = eval_cache_map.get(clean_fen)
                    if cached_eval is None and cache_service is not None and not eval_cache_map:
                        cached_eval = cache_service.get_eval_data(clean_fen, min_depth=depth)
                    if cached_eval and cached_eval.get("best_score") is not None and cached_eval.get("best_uci"):
                        parent_entry = {
                            "best_uci": str(cached_eval["best_uci"]).strip().lower(),
                            "best_score": cached_eval["best_score"],
                            "moves": dict(cached_eval.get("moves") or {}),
                        }
                        parent_eval_memo[clean_fen] = parent_entry

                if parent_entry is not None:
                    best_uci = parent_entry["best_uci"]
                    best_score = parent_entry["best_score"]
                    h["best_move_uci"] = best_uci
                    if _uci_matches(m_u, best_uci):
                        h["eval_loss"] = 0.0
                        h["eval_loss_cp"] = 0
                        continue
                    score_m = parent_entry["moves"].get(m_u)
                    if score_m is None:
                        alt_u = CASTLING_ALT.get(m_u)
                        if alt_u:
                            score_m = parent_entry["moves"].get(alt_u)
                    if score_m is not None and best_score is not None:
                        loss_cp = max(0, best_score - score_m)
                        h["eval_loss"] = round(loss_cp / 100.0, 2)
                        h["eval_loss_cp"] = loss_cp
                        continue

                if idx < eval_limit and has_engine:
                    h["eval_pending"] = True
                    h["eval_skipped"] = False
                elif idx >= eval_limit:
                    h["eval_pending"] = False
                    h["eval_skipped"] = True

            if not (cancel_check and cancel_check()):
                initial_list_callback([dict(h) for h in holes])

        try:
            for idx, h in enumerate(holes):
                if cancel_check and cancel_check():
                    break
                if initial_list_callback is not None:
                    if not h.get("eval_pending"):
                        continue
                    h["eval_pending"] = False
                m_u = (h.get("move_uci") or "").strip().lower()
                clean_fen = " ".join(h["fen"].split(" ")[:4])
                within_eval_cap = idx < eval_limit
                h["eval_depth"] = depth

                if not m_u:
                    if item_callback:
                        item_callback(h)
                    continue

                # Check memo / batch cache first (also benefits rows beyond eval_limit for free)
                parent_entry = parent_eval_memo.get(clean_fen)
                if parent_entry is None:
                    cached_eval = eval_cache_map.get(clean_fen)
                    if cached_eval is None and cache_service is not None and not eval_cache_map:
                        cached_eval = cache_service.get_eval_data(clean_fen, min_depth=depth)
                    if cached_eval and cached_eval.get("best_score") is not None and cached_eval.get("best_uci"):
                        parent_entry = {
                            "best_uci": str(cached_eval["best_uci"]).strip().lower(),
                            "best_score": cached_eval["best_score"],
                            "moves": dict(cached_eval.get("moves") or {}),
                        }
                        parent_eval_memo[clean_fen] = parent_entry

                # For rows beyond Top-N cap, reuse cache if already available, otherwise skip engine
                if not within_eval_cap:
                    if parent_entry is not None:
                        best_uci = parent_entry["best_uci"]
                        best_score = parent_entry["best_score"]
                        h["best_move_uci"] = best_uci
                        if _uci_matches(m_u, best_uci):
                            h["eval_loss"] = 0.0
                            h["eval_loss_cp"] = 0
                            h["eval_skipped"] = False
                        else:
                            score_m = parent_entry["moves"].get(m_u)
                            if score_m is None:
                                alt_u = CASTLING_ALT.get(m_u)
                                if alt_u:
                                    score_m = parent_entry["moves"].get(alt_u)
                            if score_m is not None and best_score is not None:
                                loss_cp = max(0, best_score - score_m)
                                h["eval_loss"] = round(loss_cp / 100.0, 2)
                                h["eval_loss_cp"] = loss_cp
                                h["eval_skipped"] = False
                            else:
                                h["eval_skipped"] = True
                    else:
                        h["eval_skipped"] = True
                    if item_callback:
                        item_callback(h)
                    continue

                if not has_engine and parent_entry is None:
                    h["eval_skipped"] = False
                    if item_callback:
                        item_callback(h)
                    continue

                def _ensure_engine():
                    nonlocal active_engine, engine_failed
                    if active_engine is not None:
                        return active_engine
                    if engine_failed or not (engine_path and os.path.exists(engine_path)):
                        return None
                    try:
                        active_engine = chess.engine.SimpleEngine.popen_uci(engine_path, creationflags=creationflags)
                        disable_engine_power_throttling(active_engine)
                        eng_cfg = {}
                        if "Threads" in active_engine.options:
                            eng_cfg["Threads"] = threads_count
                        if "Hash" in active_engine.options:
                            eng_cfg["Hash"] = clamp_engine_hash_to_available_ram(
                                hash_size if hash_size is not None else get_configured_engine_hash()
                            )
                        if eng_cfg:
                            active_engine.configure(eng_cfg)
                        return active_engine
                    except Exception as e:
                        logger.warning(f"Could not start engine for hole eval: {e}")
                        engine_failed = True
                        return None

                try:
                    board = chess.Board(clean_fen)
                except Exception:
                    if item_callback:
                        item_callback(h)
                    continue

                # Step A: Parent position at `depth` (single-PV)
                if parent_entry is None:
                    eng = _ensure_engine()
                    if eng is not None and board.legal_moves.count() > 0:
                        try:
                            parent_res = eng.analyse(board, chess.engine.Limit(depth=depth))
                            best_uci, best_score = _extract_pv_and_score(parent_res)
                            if best_uci and best_score is not None:
                                parent_entry = {
                                    "best_uci": best_uci,
                                    "best_score": best_score,
                                    "moves": {best_uci: best_score},
                                }
                                parent_eval_memo[clean_fen] = parent_entry
                                if cache_service is not None:
                                    try:
                                        cache_service.set_eval_data(clean_fen, depth, best_uci, dict(parent_entry))
                                    except Exception:
                                        pass
                        except Exception as e:
                            logger.debug(f"Engine parent analysis error on FEN {clean_fen}: {e}")

                if parent_entry is None:
                    if item_callback:
                        item_callback(h)
                    continue

                best_uci = parent_entry["best_uci"]
                best_score = parent_entry["best_score"]
                h["best_move_uci"] = best_uci

                # Step B: Fast-path skip if candidate move is already the best move
                if _uci_matches(m_u, best_uci):
                    h["eval_loss"] = 0.0
                    h["eval_loss_cp"] = 0
                    h["eval_skipped"] = False
                    if item_callback:
                        item_callback(h)
                    continue

                # Step C: Reuse parent cache for move_uci, else evaluate child at `max(1, depth - 1)`
                score_m = parent_entry["moves"].get(m_u)
                if score_m is None:
                    alt_u = CASTLING_ALT.get(m_u)
                    if alt_u:
                        score_m = parent_entry["moves"].get(alt_u)

                if score_m is None:
                    m_obj = _resolve_legal_move(board, m_u)
                    if m_obj is not None:
                        child_board = board.copy()
                        child_board.push(m_obj)
                        if child_board.is_checkmate():
                            score_m = 10000
                        elif (
                            child_board.is_stalemate()
                            or child_board.is_insufficient_material()
                            or child_board.can_claim_threefold_repetition()
                            or child_board.is_fifty_moves()
                        ):
                            score_m = 0
                        else:
                            child_clean_fen = " ".join(child_board.fen().split(" ")[:4])
                            child_best_score = None
                            if cache_service is not None:
                                try:
                                    cached_child = cache_service.get_eval_data(child_clean_fen, min_depth=child_depth)
                                    if cached_child and cached_child.get("best_score") is not None:
                                        child_best_score = cached_child["best_score"]
                                except Exception:
                                    child_best_score = None
                            if child_best_score is None:
                                eng = _ensure_engine()
                                if eng is not None and not (cancel_check and cancel_check()):
                                    try:
                                        child_res = eng.analyse(child_board, chess.engine.Limit(depth=child_depth))
                                        child_best_uci, child_best_score = _extract_pv_and_score(child_res)
                                        if child_best_uci and child_best_score is not None and cache_service is not None:
                                            try:
                                                cache_service.set_eval_data(
                                                    child_clean_fen,
                                                    child_depth,
                                                    child_best_uci,
                                                    {
                                                        "best_uci": child_best_uci,
                                                        "best_score": child_best_score,
                                                        "moves": {child_best_uci: child_best_score},
                                                    },
                                                )
                                            except Exception:
                                                pass
                                    except Exception as e:
                                        logger.debug(f"Engine child analysis error on FEN {child_clean_fen}: {e}")
                            if child_best_score is not None:
                                score_m = -child_best_score

                        if score_m is not None:
                            parent_entry["moves"][m_u] = score_m
                            if cache_service is not None:
                                try:
                                    cache_service.set_eval_data(
                                        clean_fen,
                                        depth,
                                        best_uci,
                                        {
                                            "best_uci": best_uci,
                                            "best_score": best_score,
                                            "moves": {m_u: score_m},
                                        },
                                    )
                                except Exception:
                                    pass

                if score_m is not None and best_score is not None:
                    loss_cp = max(0, best_score - score_m)
                    h["eval_loss"] = round(loss_cp / 100.0, 2)
                    h["eval_loss_cp"] = loss_cp
                    h["eval_skipped"] = False

                if item_callback:
                    item_callback(h)
        finally:
            if active_engine and active_engine is not engine:
                try:
                    active_engine.quit()
                except Exception:
                    pass
            if own_cache and cache_service is not None:
                try:
                    cache_service.close()
                except Exception:
                    pass

    return holes

def find_unanswered_moves(session: Session, threshold: float = 0.0,
                          cancel_check: Optional[Callable[[], bool]] = None,
                          item_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
                          progress_callback: Optional[Callable[[int, int, str], None]] = None,
                          variation_filter=None,
                          max_ply: Optional[int] = None) -> List[Dict[str, Any]]:
    """
    Finds positions where it is our turn and we have no move in the repertoire
    (unanswered branches where our response is missing).
    """
    threshold_val = threshold / 100.0 if threshold > 0 else 0.0
    allowed_pids = _resolve_variation_allowed_pids(session, variation_filter)

    m = session.query(Metadata).filter_by(key="color").first()
    user_turn_char = m.value[0].lower() if (m and m.value) else 'w'

    all_positions = session.query(Position).all()
    id_to_fen = {p.id: p.fen for p in all_positions}

    rep_moves_db = session.query(Move).join(
        RepertoireMove, Move.id == RepertoireMove.move_id
    ).filter(RepertoireMove.is_active == True).all()

    rep_moves_from = collections.defaultdict(list)
    for rm in rep_moves_db:
        rep_moves_from[rm.from_position_id].append(rm)

    exempt_fens = get_exempt_fens(session, "unanswered")

    # Root position
    sp = session.query(Position.id).filter(
        Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
    ).first()
    if not sp:
        return []
    root_id = sp[0]

    reach_probs = {root_id: 1.0}
    depth_map = {root_id: 0}
    incoming_move_map = {}

    bfs_queue = collections.deque([(root_id, 0)])
    bfs_visited = set()
    pos_by_depth = []

    while bfs_queue:
        if cancel_check and cancel_check():
            return []
        pid, d = bfs_queue.popleft()
        if pid in bfs_visited:
            continue
        bfs_visited.add(pid)
        if d > 150:
            continue

        while len(pos_by_depth) <= d:
            pos_by_depth.append([])
        pos_by_depth[d].append(pid)

        nexts = rep_moves_from.get(pid, [])
        for m_obj in nexts:
            if m_obj.to_position_id:
                if m_obj.to_position_id not in incoming_move_map:
                    incoming_move_map[m_obj.to_position_id] = m_obj
                if m_obj.to_position_id not in bfs_visited:
                    bfs_queue.append((m_obj.to_position_id, d + 1))
                    depth_map[m_obj.to_position_id] = d + 1

    # Probability propagation
    for d, depth_list in enumerate(pos_by_depth):
        for pid in depth_list:
            p_reach = reach_probs.get(pid, 0.0)
            nexts = rep_moves_from.get(pid, [])
            if nexts:
                fen = id_to_fen.get(pid, "")
                parts = fen.split(" ")
                is_user = len(parts) > 1 and parts[1].lower() == user_turn_char
                p_next = p_reach if is_user else (p_reach / len(nexts))
                for m_obj in nexts:
                    if m_obj.to_position_id:
                        reach_probs[m_obj.to_position_id] = max(
                            reach_probs.get(m_obj.to_position_id, 0.0),
                            p_next
                        )

    results = []
    for d, depth_list in enumerate(pos_by_depth):
        if max_ply is not None and d > max_ply:
            break
        for pid in depth_list:
            if cancel_check and cancel_check():
                break
            if allowed_pids is not None and pid not in allowed_pids:
                continue
            fen = id_to_fen.get(pid)
            if not fen:
                continue
            clean_fen = " ".join(fen.split(" ")[:4])
            if clean_fen in exempt_fens:
                continue

            parts = clean_fen.split(" ")
            is_user = len(parts) > 1 and parts[1].lower() == user_turn_char
            if not is_user:
                continue

            rep_moves = rep_moves_from.get(pid, [])
            p_reach = reach_probs.get(pid, 0.0)

            if p_reach <= 0.0 or p_reach < threshold_val:
                continue

            if not rep_moves:
                inc_m = incoming_move_map.get(pid)
                last_san = inc_m.san if inc_m else "—"
                last_uci = inc_m.uci if inc_m else None
                from_pid = inc_m.from_position_id if inc_m else None
                from_fen = id_to_fen.get(from_pid, clean_fen) if from_pid else clean_fen

                item = {
                    "fen": clean_fen,
                    "from_fen": from_fen,
                    "move_san": last_san,
                    "last_move_san": last_san,
                    "move_uci": last_uci,
                    "last_move_uci": last_uci,
                    "is_user_turn": True,
                    "status_key": "our_move_missing",
                    "type": "unanswered_user",
                    "popularity": p_reach * 100,
                    "ply_depth": d,
                }
                results.append(item)

    # Sort results: by popularity descending
    results.sort(key=lambda x: x["popularity"], reverse=True)

    if item_callback:
        for it in results:
            if cancel_check and cancel_check():
                break
            item_callback(it)

    return results

def find_level_mismatches(session: Session, cancel_check: Optional[Callable[[], bool]] = None,
                          variation_filter=None, max_ply: Optional[int] = None):
    """
    Finds:
    1. Level Mismatches (Gaps): Positions reached at Path Level L where ALL user moves are Level > L.
    2. Orphaned Moves: Moves that are assigned a level < Path Level L (e.g., Level 1 move trapped behind Level 3).
    """
    if cancel_check and cancel_check():
        return []
    allowed_pids = _resolve_variation_allowed_pids(session, variation_filter)

    m = session.query(Metadata).filter_by(key="color").first()
    player_color = m.value[0].lower() if (m and m.value) else 'w'

    all_rep_moves = session.query(Move, RepertoireMove).join(
        RepertoireMove, Move.id == RepertoireMove.move_id
    ).filter(RepertoireMove.is_active == True).all()

    moves_from = collections.defaultdict(list)
    moves_to = collections.defaultdict(list)
    for move, rm in all_rep_moves:
        moves_from[move.from_position_id].append((move, rm))
        if move.to_position_id is not None:
            moves_to[move.to_position_id].append((move, rm))

    sp = session.query(Position.id).filter(
        Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
    ).first()
    if not sp:
        return []
    root_id = sp[0]

    id_to_fen = dict(session.query(Position.id, Position.fen).all())

    root_fen = id_to_fen.get(root_id)
    if not root_fen:
        return []
    root_norm = " ".join(root_fen.split(" ")[:4])

    # path_lvl[fen_norm] = the minimum required level to reach this exact board state
    path_lvl = {root_norm: 0}
    depth_map = {root_norm: 0}
    pq = [(0, 0, root_id)]

    while pq:
        if cancel_check and cancel_check():
            return []
        curr_lvl, curr_depth, curr_id = heapq.heappop(pq)
        curr_fen = id_to_fen.get(curr_id)
        if not curr_fen:
            continue
        curr_norm = " ".join(curr_fen.split(" ")[:4])
        if curr_lvl > path_lvl.get(curr_norm, float("inf")):
            continue

        for move, rm in moves_from.get(curr_id, []):
            tid = move.to_position_id
            if tid:
                tfen = id_to_fen.get(tid)
                if not tfen:
                    continue
                tnorm = " ".join(tfen.split(" ")[:4])

                eff_rm_lvl = rm.level if rm.level is not None else 1
                new_lvl = max(curr_lvl, eff_rm_lvl)
                new_depth = curr_depth + 1
                if tnorm not in depth_map or new_depth < depth_map[tnorm]:
                    depth_map[tnorm] = new_depth

                if tnorm not in path_lvl or new_lvl < path_lvl[tnorm]:
                    path_lvl[tnorm] = new_lvl
                    heapq.heappush(pq, (new_lvl, new_depth, tid))

    # Pre-compute parent_priority for each reachable position
    parent_priority_map = {}
    for pid, inc_list in moves_to.items():
        max_p = 0.0
        for in_m, _ in inc_list:
            p_fen = id_to_fen.get(in_m.from_position_id)
            if p_fen and " ".join(p_fen.split(" ")[:4]) in path_lvl:
                p_val = (in_m.priority_score or 0.0) * 100.0
                if p_val > max_p:
                    max_p = p_val
        parent_priority_map[pid] = max_p

    # Pre-identify all orphaned moves for entry-point & subtree counting
    orphaned_by_id = {}
    orphaned_from_pos = collections.defaultdict(list)
    orphaned_to_pos = collections.defaultdict(list)
    for curr_id, out_moves in moves_from.items():
        curr_fen = id_to_fen.get(curr_id)
        if not curr_fen:
            continue
        curr_norm = " ".join(curr_fen.split(" ")[:4])
        if curr_norm not in path_lvl:
            continue
        lvl = path_lvl[curr_norm]
        if lvl <= 0:
            continue
        for move, rm in out_moves:
            eff_rm_lvl = rm.level if rm.level is not None else 1
            if eff_rm_lvl < lvl:
                orphaned_by_id[move.id] = (curr_id, lvl, move, rm)
                orphaned_from_pos[curr_id].append(move)
                if move.to_position_id is not None:
                    orphaned_to_pos[move.to_position_id].append(move.id)

    def _count_orphaned_subtree(start_move):
        seen_mids = {start_move.id}
        seen_pids = set()
        if start_move.to_position_id is not None:
            seen_pids.add(start_move.to_position_id)
        q = collections.deque([start_move.to_position_id] if start_move.to_position_id is not None else [])
        while q:
            pid = q.popleft()
            for om in orphaned_from_pos.get(pid, ()):
                if om.id not in seen_mids:
                    seen_mids.add(om.id)
                    if om.to_position_id is not None and om.to_position_id not in seen_pids:
                        seen_pids.add(om.to_position_id)
                        q.append(om.to_position_id)
        return len(seen_mids)

    # 2. Check for mismatches
    mismatches = []
    seen_mismatches = set()  # (fen_norm, move_san, type)

    for curr_id, out_moves in moves_from.items():
        if cancel_check and cancel_check():
            return []
        curr_fen = id_to_fen.get(curr_id)
        if not curr_fen:
            continue
        curr_norm = " ".join(curr_fen.split(" ")[:4])

        # If position is completely unreachable from root, skip
        if curr_norm not in path_lvl:
            continue
        lvl = path_lvl[curr_norm]
        pos_depth = depth_map.get(curr_norm, 0)
        if max_ply is not None and (pos_depth + 1) > max_ply:
            continue

        parts = curr_fen.split(" ")
        is_user_turn = len(parts) > 1 and parts[1] == player_color
        p_prio = parent_priority_map.get(curr_id, 0.0)

        if is_user_turn:
            all_higher = True
            for move, rm in out_moves:
                eff_rm_lvl = rm.level if rm.level is not None else 1
                if eff_rm_lvl <= lvl or lvl == 0:
                    all_higher = False
                    break

            if all_higher:
                for move, rm in out_moves:
                    if allowed_pids is not None and curr_id not in allowed_pids and move.to_position_id not in allowed_pids:
                        continue
                    key = (curr_norm, move.san, "level_mismatch")
                    if key not in seen_mismatches:
                        seen_mismatches.add(key)
                        eff_rm_lvl = rm.level if rm.level is not None else 1
                        mismatches.append({
                            "fen": curr_norm,  # Return BEFORE position FEN
                            "move_san": move.san,
                            "move_uci": move.uci,
                            "move_id": move.id,
                            "from_position_id": curr_id,
                            "to_position_id": move.to_position_id,
                            "type": "level_mismatch",
                            "from_level": lvl,
                            "to_level": eff_rm_lvl,
                            "popularity": 0,
                            "ply_depth": pos_depth,
                            "is_entry_point": True,
                            "subtree_count": 1,
                            "parent_priority": p_prio,
                        })

        has_orphaned_parent = len(orphaned_to_pos.get(curr_id, ())) > 0
        for move, rm in out_moves:
            if allowed_pids is not None and curr_id not in allowed_pids and move.to_position_id not in allowed_pids:
                continue
            eff_rm_lvl = rm.level if rm.level is not None else 1
            if eff_rm_lvl < lvl and lvl > 0:
                key = (curr_norm, move.san, "orphaned_move")
                if key not in seen_mismatches:
                    seen_mismatches.add(key)
                    is_entry = not has_orphaned_parent
                    sub_cnt = _count_orphaned_subtree(move) if is_entry else 1
                    mismatches.append({
                        "fen": curr_norm,  # Return BEFORE position FEN
                        "move_san": move.san,
                        "move_uci": move.uci,
                        "move_id": move.id,
                        "from_position_id": curr_id,
                        "to_position_id": move.to_position_id,
                        "type": "orphaned_move",
                        "from_level": lvl,
                        "to_level": eff_rm_lvl,
                        "popularity": 0,
                        "ply_depth": pos_depth,
                        "is_entry_point": is_entry,
                        "subtree_count": sub_cnt,
                        "parent_priority": p_prio,
                    })

    exempt_fens = get_exempt_fens(session, "level_check")
    if exempt_fens:
        mismatches = [
            item for item in mismatches
            if " ".join((item.get("fen") or "").strip().split(" ")[:4]) not in exempt_fens
        ]

    mismatches.sort(
        key=lambda x: (
            x.get("ply_depth", 0),
            0 if x.get("type") == "level_mismatch" else 1,
            -x.get("subtree_count", 1),
            x.get("move_san", ""),
        )
    )
    return mismatches

def find_priority_mismatches(session: Session, level: int, threshold_pct: float, find_rare: bool = False, only_opponent: bool = True, cancel_check: Optional[Callable[[], bool]] = None,
                             variation_filter=None, max_ply: Optional[int] = None):
    """Ported logic from CreatorBackend.find_priority_mismatches with pre-simulated impact and cancellation check."""
    if cancel_check and cancel_check():
        return []

    threshold = threshold_pct / 100.0
    allowed_pids = _resolve_variation_allowed_pids(session, variation_filter)
    
    # Get Repertoire Color (level changes only occur on opponent moves)
    m = session.query(Metadata).filter_by(key="color").first()
    player_color = m.value[0].lower() if (m and m.value) else 'w'

    mismatches = []
    
    from sqlalchemy import or_
    from sqlalchemy.orm import joinedload
    # Selection criteria: >= threshold (too important) OR <= threshold (too rare, including 0/NULL priority)
    op = or_(Move.priority_score <= threshold, Move.priority_score == None) if find_rare else Move.priority_score >= threshold
    # Range filter:
    # - Promotion (find_rare=False): search `level` and all deeper levels (`RepertoireMove.level >= level`)
    #   and promote directly to the level above `level` (e.g. L2+ -> L1, L3+ -> L2).
    # - Demotion (find_rare=True): search `level` and all higher-priority levels (`RepertoireMove.level <= level`)
    #   and demote directly to the level below `level` (e.g. L1 -> L2, L1-2 -> L3).
    level_op = (RepertoireMove.level <= level) if find_rare else (RepertoireMove.level >= level)

    # Query for RepertoireMoves joined with Moves
    moves_with_rm = session.query(Move, RepertoireMove).join(
        RepertoireMove, Move.id == RepertoireMove.move_id
    ).options(joinedload(Move.from_position)).filter(
        RepertoireMove.is_active == True,
        level_op,
        op
    ).all()

    if cancel_check and cancel_check():
        return []

    # Target level calculation
    levels = session.query(RepertoireLevel).order_by(RepertoireLevel.order).all()
    orders = [lvl.order for lvl in levels]
    target_level = None
    if level in orders:
        idx = orders.index(level)
        if find_rare:
            target_level = orders[idx + 1] if idx < len(orders) - 1 else None
        else:
            target_level = orders[idx - 1] if idx > 0 else None

    # Pre-build in-memory graph for reachability filtering and downstream impact simulation
    sp = session.query(Position.id).filter(
        Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
    ).first()
    if not sp:
        return []
    root_id = sp[0]

    rep_moves = (
        session.query(Move.id, Move.from_position_id, Move.to_position_id, RepertoireMove.level)
        .join(RepertoireMove, Move.id == RepertoireMove.move_id)
        .filter(RepertoireMove.is_active == True)
        .all()
    )
    raw_outgoing = collections.defaultdict(list)
    for mid, from_id, to_id, _ in rep_moves:
        raw_outgoing[from_id].append((to_id, mid))

    # Only positions reachable from the starting position via active repertoire moves are active
    reachable_pos_ids = {root_id}
    bfs_queue = collections.deque([root_id])
    while bfs_queue:
        pid = bfs_queue.popleft()
        for to_id, _ in raw_outgoing.get(pid, []):
            if to_id and to_id not in reachable_pos_ids:
                reachable_pos_ids.add(to_id)
                bfs_queue.append(to_id)

    incoming = collections.defaultdict(list)
    outgoing = collections.defaultdict(list)
    move_levels = {}
    move_from_pos = {}
    move_to_pos = {}
    for mid, from_id, to_id, lvl in rep_moves:
        if from_id not in reachable_pos_ids:
            continue
        lvl_val = lvl if lvl is not None else 1
        move_levels[mid] = lvl_val
        move_from_pos[mid] = from_id
        move_to_pos[mid] = to_id
        incoming[to_id].append((from_id, mid))
        outgoing[from_id].append((to_id, mid))

    # Bottleneck active path level per position (used to detect ancestor promotion when promoting across levels)
    path_lvl = {root_id: 0}
    pq_pl = [(0, root_id)]
    while pq_pl:
        curr_pl, u_pid = heapq.heappop(pq_pl)
        if curr_pl > path_lvl.get(u_pid, float("inf")):
            continue
        for v_pid, emid in outgoing.get(u_pid, ()):
            if v_pid is None:
                continue
            n_pl = max(curr_pl, move_levels.get(emid, 1))
            if n_pl < path_lvl.get(v_pid, float("inf")):
                path_lvl[v_pid] = n_pl
                heapq.heappush(pq_pl, (n_pl, v_pid))

    # Pre-build in-memory parent map to construct path strings for UI context without query overhead
    # Prefer active reachable moves so inactive branches never hijack displayed move paths.
    parent_map = {}
    for m_id, from_pos_id, to_pos_id, san, prio in session.query(
        Move.id, Move.from_position_id, Move.to_position_id, Move.san, Move.priority_score
    ).all():
        prio_val = prio or 0.0
        is_act_reach = (m_id in move_levels) and (from_pos_id in reachable_pos_ids)
        existing = parent_map.get(to_pos_id)
        if not existing or (is_act_reach, prio_val) > (existing[3], existing[2]):
            parent_map[to_pos_id] = (from_pos_id, san, prio_val, is_act_reach, m_id)

    def simulate_move_impact(m_id, t_lvl):
        if t_lvl is None or m_id not in move_levels:
            return 0, 0
        orig_lvl = move_levels[m_id]
        if orig_lvl == t_lvl:
            return 0, 0
        sim_levels = {m_id: t_lvl}
        changed_mids = {m_id}

        # If promoting a move whose active lead-in path is deeper than t_lvl,
        # account for ancestor moves along the active lead-in path that will also be promoted.
        if t_lvl < orig_lvl:
            from_pid = move_from_pos.get(m_id)
            if from_pid is not None and path_lvl.get(from_pid, 0) > t_lvl:
                curr_anc = from_pid
                seen_anc = {curr_anc}
                while curr_anc != root_id:
                    p_info = parent_map.get(curr_anc)
                    if not p_info or not p_info[3]:
                        break
                    prev_pid, _, _, _, anc_mid = p_info
                    if move_levels.get(anc_mid, 1) > t_lvl:
                        sim_levels[anc_mid] = t_lvl
                        changed_mids.add(anc_mid)
                    if prev_pid in seen_anc:
                        break
                    seen_anc.add(prev_pid)
                    curr_anc = prev_pid

        visited_rec = set()
        stack = [move_to_pos[m_id]] if m_id in move_to_pos else []
        while stack:
            pos_id = stack.pop()
            if pos_id in visited_rec:
                continue
            visited_rec.add(pos_id)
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
        final_changed = {mid for mid in changed_mids if sim_levels.get(mid, move_levels[mid]) != move_levels[mid]}
        changed_pos = {move_to_pos[mid] for mid in final_changed if mid in move_to_pos}
        return max(1, len(changed_pos)), max(1, len(final_changed))

    # Build path strings in memory
    def get_path_to_pos(pid, visited=None):
        seen = set()
        sans = []
        curr = pid
        while curr and curr not in seen:
            seen.add(curr)
            parent_info = parent_map.get(curr)
            if not parent_info:
                break
            sans.append(parent_info[1])
            curr = parent_info[0]
        sans.reverse()
        return "Start" if not sans else "Start -> " + " -> ".join(sans)

    def get_depth_to_pos(pid, visited=None):
        seen = set()
        depth = 0
        curr = pid
        while curr and curr not in seen:
            seen.add(curr)
            parent_info = parent_map.get(curr)
            if not parent_info:
                break
            depth += 1
            curr = parent_info[0]
        return depth

    exempt_fens = get_exempt_fens(session, "level_down" if find_rare else "priority")
    for move, rm in moves_with_rm:
        if cancel_check and cancel_check():
            return []
        if move.from_position_id not in reachable_pos_ids:
            continue
        if exempt_fens and move.from_position and move.from_position.fen:
            clean_from = " ".join(move.from_position.fen.strip().split(" ")[:4])
            if clean_from in exempt_fens:
                continue
        if allowed_pids is not None and move.from_position_id not in allowed_pids and move.to_position_id not in allowed_pids:
            continue
        from_depth = get_depth_to_pos(move.from_position_id)
        if max_ply is not None and (from_depth + 1) > max_ply:
            continue
        if only_opponent:
            if not move.from_position or not move.from_position.fen:
                continue
            parts = move.from_position.fen.strip().split()
            move_turn = parts[1].lower() if len(parts) > 1 else 'w'
            if move_turn == player_color:
                continue  # Level changes only happen on opponent's moves

        pos_cnt, mov_cnt = simulate_move_impact(move.id, target_level) if target_level is not None else (0, 0)

        mismatches.append({
            "fen": move.from_position.fen if move.from_position else None,
            "move_san": move.san,
            "move_uci": move.uci,
            "move_id": move.id,
            "current_level": rm.level,
            "target_level": target_level,
            "impact": {
                "positions_changed": pos_cnt,
                "moves_changed": mov_cnt,
                "target_level": target_level,
            },
            "from_position_id": move.from_position_id,
            "to_position_id": move.to_position_id,
            "type": "priority_check",
            "popularity": (move.priority_score or 0.0) * 100,
            "path": get_path_to_pos(move.from_position_id),
            "ply_depth": from_depth,
        })
    
    return sorted(mismatches, key=lambda x: x['popularity'], reverse=True)


def find_repertoire_transpositions(session: Session, elo_range: str = "high",
                                   engine_path: str = None, threads_count: int = 1,
                                   item_callback = None, cancel_check = None,
                                   engine = None, max_transpositions: int = None,
                                   cache_service = None, depth: int = 25,
                                   progress_callback = None, only_1move: bool = False,
                                   recheck_unadded: bool = False, hash_size: Optional[int] = None):
    """
    Finds unlinked 1-move and 2-move transpositions across the entire active repertoire.
    Filters strictly for sound/good lines:
      - 2-Move transpositions: User move is verified with chess engine at depth 25 to ensure
        it is the #1 best move (PV1) punishing any opponent inaccuracy.
      - Classified as 'ausgezeichnet' (🟢) only if it is the best move.
      - Uses persistent global cache for depth 25 engine evaluations across scans.
      - Results can stream incrementally via item_callback.
    """
    def clean_fen(f):
        if not f:
            return ""
        return " ".join(f.strip().split()[:4])

    # 1. Metadata
    m = session.query(Metadata).filter_by(key="color").first()
    player_color = m.value if m else 'w'

    # 2. Pre-fetch positions and moves
    all_positions = session.query(Position).all()
    if not all_positions:
        return []

    fen_to_pos = {clean_fen(p.fen): p for p in all_positions if p.fen}
    id_to_clean_fen = {p.id: clean_fen(p.fen) for p in all_positions if p.fen}

    exempt_fens = get_exempt_fens(session, "transpositions")

    # Repertoire moves
    all_rep_moves = session.query(Move, RepertoireMove).join(
        RepertoireMove, Move.id == RepertoireMove.move_id
    ).all()

    rep_moves_from_id = collections.defaultdict(list)
    incoming_active_moves_by_pos = collections.defaultdict(list)
    rep_adj_fen = collections.defaultdict(set)
    inactive_adj_fen = collections.defaultdict(set)
    active_move_ids = set()
    for move, rm in all_rep_moves:
        f_fen = id_to_clean_fen.get(move.from_position_id)
        u = move.uci.strip().lower()
        alts = {u}
        if move.san in CASTLING_SANS:
            alt = CASTLING_ALT.get(u)
            if alt:
                alts.add(alt)

        if rm.is_active:
            active_move_ids.add(move.id)
            rep_moves_from_id[move.from_position_id].append(move)
            if move.to_position_id is not None:
                incoming_active_moves_by_pos[move.to_position_id].append(move)
            if f_fen:
                rep_adj_fen[f_fen].update(alts)
        else:
            if f_fen:
                inactive_adj_fen[f_fen].update(alts)

    # 3. BFS from Root to get reachable active repertoire positions and reach probabilities
    sp = session.query(Position.id, Position.fen).filter(
        Position.fen.like("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR%")
    ).first()
    if not sp:
        return []
    root_id, root_fen = sp
    root_norm = clean_fen(root_fen)

    # Pre-fetch Lichess data for elo_range
    lichess_cache = {}
    rows = session.query(LichessData).filter_by(elo_range=elo_range).all()
    if not rows:
        meta_elo = session.query(Metadata).filter(Metadata.key.in_(["elo", "lichess_elo"])).all()
        for m_e in meta_elo:
            if m_e.value and m_e.value.strip() != elo_range:
                rows = session.query(LichessData).filter_by(elo_range=m_e.value.strip()).all()
                if rows:
                    break
        if not rows:
            first_ld = session.query(LichessData.elo_range).first()
            if first_ld:
                rows = session.query(LichessData).filter_by(elo_range=first_ld[0]).all()

    _last_gil_yield = time.monotonic()

    def _maybe_yield_gil():
        nonlocal _last_gil_yield
        now = time.monotonic()
        if now - _last_gil_yield >= 0.012:
            time.sleep(0.001)
            _last_gil_yield = time.monotonic()

    for ld_idx, ld in enumerate(rows):
        if (ld_idx & 255) == 0:
            _maybe_yield_gil()
        clean = clean_fen(ld.fen)
        try:
            lichess_cache[clean] = json.loads(ld.moves_json)
        except Exception:
            pass

    def get_variation_name(pos):
        if not pos:
            return "Variante"
        return (
            pos.variation_1 or pos.cached_v1 or
            pos.variation_2 or pos.cached_v2 or
            pos.variation_3 or pos.cached_v3 or
            "Variante"
        )

    target_engine_depth = depth
    reachable_fens = {root_norm}
    reachable_depths = {root_norm: 0}
    reach_probs = {root_id: 1.0}
    reach_probs_fen = {root_norm: 1.0}
    bfs_queue = collections.deque([(root_id, root_norm, 0)])
    visited_ids = {root_id}

    while bfs_queue:
        curr_id, curr_norm, curr_ply = bfs_queue.popleft()
        p_curr = reach_probs.get(curr_id, 0.0)
        curr_is_user = (len(curr_norm.split()) > 1 and curr_norm.split()[1] == player_color)
        rep_moves = rep_moves_from_id.get(curr_id, [])

        if curr_is_user:
            if rep_moves:
                for move in rep_moves:
                    tid = move.to_position_id
                    if tid:
                        reach_probs[tid] = max(reach_probs.get(tid, 0.0), p_curr)
                        t_norm = id_to_clean_fen.get(tid)
                        if t_norm:
                            reach_probs_fen[t_norm] = reach_probs[tid]
        else:
            lichess_moves = lichess_cache.get(curr_norm, {})
            total_games = sum(v.get('total', 0) for v in lichess_moves.values())
            for move in rep_moves:
                tid = move.to_position_id
                if tid:
                    if move.priority_score and move.priority_score > 0:
                        p_move = move.priority_score
                    elif total_games > 0:
                        u = move.uci.strip().lower()
                        stats = lichess_moves.get(u) or lichess_moves.get(move.san)
                        if not stats and move.san in CASTLING_SANS:
                            alt = CASTLING_ALT.get(u)
                            if alt:
                                stats = lichess_moves.get(alt)
                        move_total = stats.get('total', 0) if stats else 0
                        p_move = p_curr * (move_total / total_games)
                    else:
                        p_move = p_curr / len(rep_moves) if rep_moves else 0.0
                    reach_probs[tid] = max(reach_probs.get(tid, 0.0), p_move)
                    t_norm = id_to_clean_fen.get(tid)
                    if t_norm:
                        reach_probs_fen[t_norm] = reach_probs[tid]

        for move in rep_moves:
            tid = move.to_position_id
            if tid and tid not in visited_ids:
                visited_ids.add(tid)
                t_norm = id_to_clean_fen.get(tid)
                if t_norm:
                    reachable_fens.add(t_norm)
                    reachable_depths[t_norm] = curr_ply + 1
                    bfs_queue.append((tid, t_norm, curr_ply + 1))

    # Helper to calculate potential prio score of an unadded opponent move
    def calculate_potential_prio(from_pos_id, from_fen, move_uci, move_san):
        if from_fen == root_norm:
            p_reach = 1.0
        else:
            p_reach = reach_probs.get(from_pos_id) or reach_probs_fen.get(from_fen, 0.0)
            if p_reach <= 0.0 and from_pos_id:
                inc_moves = incoming_active_moves_by_pos.get(from_pos_id)
                if inc_moves:
                    p_reach = max(
                        (
                            m.priority_score or 0.0
                            for m in inc_moves
                            if m.from_position_id in visited_ids
                        ),
                        default=0.0,
                    )
        
        if p_reach <= 0.0 and from_fen != root_norm:
            p_reach = 1.0

        lichess_moves = lichess_cache.get(from_fen, {})
        total_games = sum(v.get('total', 0) for v in lichess_moves.values())
        if total_games > 0:
            stats = lichess_moves.get(move_uci) or lichess_moves.get(move_san)
            if not stats and move_san in CASTLING_SANS:
                alt = CASTLING_ALT.get(move_uci)
                if alt:
                    stats = lichess_moves.get(alt)
            if stats and stats.get('total', 0) > 0:
                share = stats.get('total', 0) / total_games
                return p_reach * share, share
            else:
                share = min(1.0 / (total_games + 1), 0.00005)
                return p_reach * share, share
        min_share = 0.00005
        return p_reach * min_share, min_share

    # 4. Helpers to evaluate move soundness when offline / without live engine
    def evaluate_user_move(from_pos, from_fen, move_uci, target_pos, covered_from_inter=None):
        if covered_from_inter and move_uci in covered_from_inter:
            return True

        if from_pos and from_pos.good_moves:
            try:
                gm_list = json.loads(from_pos.good_moves)
                if move_uci in gm_list:
                    return True
            except Exception:
                pass

        if from_pos and from_pos.engine_eval is not None and target_pos and target_pos.engine_eval is not None:
            p_turn = from_fen.split()[1] if len(from_fen.split()) > 1 else 'w'
            score_diff = target_pos.engine_eval - from_pos.engine_eval
            user_loss = -score_diff if p_turn == 'w' else score_diff
            if user_loss <= 15:
                return True
            return False

        # Fallback when no live engine is supplied (e.g. offline unit testing)
        return True

    results = []
    seen_keys = set()

    # Fast bitboard transposition keys for 5x-6x faster lookups (compute once, reuse for reachable_keys)
    all_rep_keys = {}
    fen_to_key = {}
    for fk_idx, clean_f in enumerate(fen_to_pos):
        if (fk_idx & 63) == 0:
            _maybe_yield_gil()
        try:
            b = chess.Board(clean_f + " 0 1")
            tk = b._transposition_key()
            all_rep_keys[tk] = clean_f
            fen_to_key[clean_f] = tk
        except Exception:
            pass

    reachable_keys = {fen_to_key[clean_f] for clean_f in reachable_fens if clean_f in fen_to_key}
    inactive_adj_key = {
        fen_to_key[f]: moves_set
        for f, moves_set in inactive_adj_fen.items()
        if f in fen_to_key
    }

    # We only scan from positions where it is the OPPONENT's turn
    opponent_reachable_fens = [
        f for f in reachable_fens
        if len(f.split()) > 1 and f.split()[1] != player_color and f not in exempt_fens
    ]

    # Sort opponent-reachable positions so the most popular positions are searched first:
    # 1. Primary: Repertoire reach probability (reach_probs_fen / reach_probs / incoming move priority)
    # 2. Secondary: Total games in Lichess database for this position
    # 3. Tertiary: Shallower ply depth (closer to root)
    def get_position_reach_prob(f):
        if f == root_norm:
            return 1.0
        p_obj = fen_to_pos.get(f)
        pid = p_obj.id if p_obj else None
        prob = reach_probs_fen.get(f, 0.0)
        if prob <= 0.0 and pid:
            prob = reach_probs.get(pid, 0.0)
        if prob <= 0.0 and pid:
            inc_moves = incoming_active_moves_by_pos.get(pid)
            if inc_moves:
                prob = max(
                    (
                        m.priority_score or 0.0
                        for m in inc_moves
                        if m.from_position_id in visited_ids
                    ),
                    default=0.0,
                )
        return prob or 0.0

    def get_position_total_games(f):
        lm = lichess_cache.get(f, {})
        return sum(v.get('total', 0) for v in lm.values()) if lm else 0

    def position_popularity_key(f):
        p_reach = get_position_reach_prob(f)
        total_games = get_position_total_games(f)
        ply = reachable_depths.get(f, 999) or 999
        return (-p_reach, -total_games, ply)

    opponent_reachable_fens.sort(key=position_popularity_key)
    total_opp = len(opponent_reachable_fens)

    # Pass 1: 1-Move Opponent Transpositions (Opponent plays m1 directly into our repertoire, no badge)
    for idx1, f_orig in enumerate(opponent_reachable_fens):
        _maybe_yield_gil()
        if max_transpositions is not None and len(results) >= max_transpositions:
            break
        if cancel_check and cancel_check():
            break

        p_orig = fen_to_pos.get(f_orig)
        if not p_orig:
            continue

        orig_depth = reachable_depths.get(f_orig)
        covered_from_orig = rep_adj_fen.get(f_orig, set())
        inactive_from_orig = inactive_adj_fen.get(f_orig, set())

        try:
            board_1 = chess.Board(f_orig + " 0 1")
        except Exception:
            continue

        lichess_moves_1 = lichess_cache.get(f_orig, {})
        def m1_popularity_key(m):
            u = m.uci().strip().lower()
            st = lichess_moves_1.get(u)
            if not st:
                alt = CASTLING_ALT.get(u)
                if alt:
                    st = lichess_moves_1.get(alt)
            return st.get('total', 0) if st else 0

        if max_transpositions is None or only_1move:
            m1_iter = list(board_1.legal_moves)
        else:
            m1_iter = sorted(board_1.legal_moves, key=m1_popularity_key, reverse=True)

        for m1 in m1_iter:
            if max_transpositions is not None and len(results) >= max_transpositions:
                break
            if cancel_check and cancel_check():
                break
            u1 = m1.uci().strip().lower()
            if u1 in covered_from_orig or u1 in inactive_from_orig:
                continue

            # Filter out underpromotions on m1
            if m1.promotion is not None and m1.promotion != chess.QUEEN:
                continue

            board_1.push(m1)
            k1 = board_1._transposition_key()
            board_1.pop()

            if k1 in all_rep_keys:
                t1_fen = all_rep_keys[k1]
                if t1_fen != f_orig:
                    t1_depth = reachable_depths.get(t1_fen)
                    if orig_depth is not None and t1_depth is not None and t1_depth < orig_depth:
                        continue

                    p_target = fen_to_pos.get(t1_fen)
                    key = (f_orig, t1_fen, u1)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        try:
                            s1 = board_1.san(m1)
                        except Exception:
                            s1 = u1

                        prio_score, pos_prio = calculate_potential_prio(p_orig.id, f_orig, u1, s1)
                        res_item = {
                            "fen": f_orig,
                            "target_fen": t1_fen,
                            "move_san": s1,
                            "path_sans": [s1],
                            "path_ucis": [u1],
                            "depth": 1,
                            "type": "transposition_1",
                            "turn": "opponent",
                            "quality": "",
                            "quality_label": "—",
                            "priority_score": prio_score,
                            "pos_prio": pos_prio,
                            "popularity": prio_score * 100.0,
                            "ply_depth": orig_depth,
                        }
                        results.append(res_item)
                        if item_callback:
                            item_callback(res_item)

    if only_1move:
        return results

    # Pass 2: 2-Move Transpositions (Opponent plays m1, then WE play m2 to get back into repertoire)
    if max_transpositions is None or len(results) < max_transpositions:
        own_engine = False
        active_engine = engine
        if active_engine is None and engine_path and os.path.exists(engine_path):
            creationflags = 0
            if sys.platform == "win32":
                creationflags = subprocess.CREATE_NO_WINDOW | 0x00004000
            try:
                active_engine = chess.engine.SimpleEngine.popen_uci(
                    engine_path, creationflags=creationflags
                )
                disable_engine_power_throttling(active_engine)
                # Reserve 1 CPU thread for the OS / UI so the PC stays responsive.
                scan_threads = max(1, int(threads_count) - 1)
                eng_cfg = {}
                if "Threads" in active_engine.options:
                    eng_cfg["Threads"] = scan_threads
                if "Hash" in active_engine.options:
                    eng_cfg["Hash"] = clamp_engine_hash_to_available_ram(
                        hash_size if hash_size is not None else get_configured_engine_hash()
                    )
                if eng_cfg:
                    active_engine.configure(eng_cfg)
                own_engine = True
            except Exception:
                active_engine = None

        own_cache = cache_service is None and engine is None
        if own_cache:
            from opening_fenix.core.services.engine_cache_service import EngineCacheService
            cache_service = EngineCacheService()
        engine_eval_cache = {}
        last_prog_ts = 0.0

        try:
            for idx2, f_orig in enumerate(opponent_reachable_fens):
                _maybe_yield_gil()
                if max_transpositions is not None and len(results) >= max_transpositions:
                    break
                if cancel_check and cancel_check():
                    break

                if progress_callback:
                    now = time.monotonic()
                    if idx2 == 0 or (idx2 + 1) == total_opp or (now - last_prog_ts) >= 0.15:
                        last_prog_ts = now
                        progress_callback(idx2 + 1, total_opp, f"Pass 2: {idx2 + 1}/{total_opp}")

                p_orig = fen_to_pos.get(f_orig)
                if not p_orig:
                    continue

                orig_depth = reachable_depths.get(f_orig)
                covered_from_orig = rep_adj_fen.get(f_orig, set())
                inactive_from_orig = inactive_adj_fen.get(f_orig, set())

                try:
                    board_1 = chess.Board(f_orig + " 0 1")
                except Exception:
                    continue

                lichess_moves_1 = lichess_cache.get(f_orig, {})
                def m1_popularity_key(m):
                    u = m.uci().strip().lower()
                    st = lichess_moves_1.get(u)
                    if not st:
                        alt = CASTLING_ALT.get(u)
                        if alt:
                            st = lichess_moves_1.get(alt)
                    return st.get('total', 0) if st else 0

                for m1 in sorted(board_1.legal_moves, key=m1_popularity_key, reverse=True):
                    _maybe_yield_gil()
                    if max_transpositions is not None and len(results) >= max_transpositions:
                        break
                    if cancel_check and cancel_check():
                        break
                    u1 = m1.uci().strip().lower()
                    if u1 in covered_from_orig or u1 in inactive_from_orig:
                        continue

                    # Filter out underpromotions on m1
                    if m1.promotion is not None and m1.promotion != chess.QUEEN:
                        continue

                    board_1.push(m1)
                    k_inter = board_1._transposition_key()

                    # If m1 already lands on an active repertoire position, this was already
                    # detected as a 1-move transposition in Pass 1. Suggesting m1 + m2 from here
                    # would re-suggest our own move m2 that is already part of the repertoire.
                    if k_inter in reachable_keys:
                        board_1.pop()
                        continue

                    inactive_from_inter = inactive_adj_key.get(k_inter)
                    inter_fen = None
                    p_inter = None
                    covered_from_inter = None

                    try:
                        for m2 in list(board_1.legal_moves):
                            if max_transpositions is not None and len(results) >= max_transpositions:
                                break
                            if cancel_check and cancel_check():
                                break

                            # Filter out underpromotions on m2
                            if m2.promotion is not None and m2.promotion != chess.QUEEN:
                                continue

                            # Filter out transpositions where m1 was a promotion and m2 captures the promoted piece
                            # (since piece choice is irrelevant to the resulting position)
                            if m1.promotion is not None and m2.to_square == m1.to_square:
                                continue

                            if inactive_from_inter and m2.uci() in inactive_from_inter:
                                continue

                            board_1.push(m2)
                            k2 = board_1._transposition_key()
                            board_1.pop()

                            if k2 in all_rep_keys:
                                u2 = m2.uci()
                                if inter_fen is None:
                                    inter_fen = clean_fen(board_1.fen())
                                    p_inter = fen_to_pos.get(inter_fen)
                                    covered_from_inter = rep_adj_fen.get(inter_fen, set())
                                t2_fen = all_rep_keys[k2]
                                if t2_fen != f_orig and t2_fen != inter_fen:
                                    # Forward-only check (eliminate backward cycles / shallower depth)
                                    t2_depth = reachable_depths.get(t2_fen)
                                    if orig_depth is not None and t2_depth is not None and t2_depth < orig_depth:
                                        continue

                                    p_target = fen_to_pos.get(t2_fen)
                                    key = (f_orig, t2_fen, f"{u1}_{u2}")
                                    if key not in seen_keys:
                                        seen_keys.add(key)
                                        logger.info(f"[Transpos-2M] Candidate: from {f_orig} -> m1: {u1} -> m2: {u2} -> reaches {t2_fen}")

                                    # User plays m2: evaluate if user move is sound (within 10 cp of best move)
                                    is_best = False
                                    quality = "ausgezeichnet"
                                    quality_label = "🟢 Ausgezeichnet"

                                    eval_data = engine_eval_cache.get(inter_fen)
                                    if eval_data is None and cache_service:
                                        # 1. Check persistent global cache
                                        cached_eval = cache_service.get_eval_data(inter_fen, min_depth=target_engine_depth)
                                        if cached_eval is not None:
                                            eval_data = cached_eval
                                            engine_eval_cache[inter_fen] = eval_data

                                    need_engine_eval = False
                                    if eval_data is None:
                                        need_engine_eval = (active_engine is not None)
                                    elif recheck_unadded and active_engine is not None:
                                        if eval_data.get("best_score") is None:
                                            need_engine_eval = True
                                        elif u2 != eval_data.get("best_uci") and u2 not in eval_data.get("moves", {}):
                                            best_s = eval_data.get("best_score")
                                            moves_dict = eval_data.get("moves", {})
                                            worst_s = min(moves_dict.values()) if moves_dict else None
                                            # If the worst scored move so far is within 10 cp of best,
                                            # and we haven't already searched all legal moves or reached 10 moves,
                                            # widening the search could find u2 within 10 cp.
                                            # But if the worst move is already >10 cp below best,
                                            # u2 (ranked lower) cannot possibly be within 10 cp.
                                            if (
                                                best_s is not None
                                                and worst_s is not None
                                                and (best_s - worst_s) <= 10
                                                and len(moves_dict) < min(10, board_1.legal_moves.count())
                                            ):
                                                need_engine_eval = True

                                    if need_engine_eval and active_engine is not None:
                                        if cancel_check and cancel_check():
                                            break
                                        # Incremental MultiPV: start small, increase only if needed.
                                        # This ensures all move scores come from the same search context
                                        # (avoids root_moves hash-table interference that can misreport cp loss).
                                        eval_data = None
                                        for mpv_count in (3, 6, 10):
                                            if cancel_check and cancel_check():
                                                break
                                            try:
                                                eval_board = chess.Board(inter_fen + " 0 1")
                                                mpv_infos = active_engine.analyse(
                                                    eval_board,
                                                    chess.engine.Limit(depth=target_engine_depth),
                                                    multipv=mpv_count
                                                )
                                                if not isinstance(mpv_infos, list):
                                                    mpv_infos = [mpv_infos]

                                                best_uci = None
                                                best_score = None
                                                move_scores = {}
                                                worst_score = None
                                                for info_item in mpv_infos:
                                                    pv = info_item.get("pv", [])
                                                    if pv:
                                                        m_uci = pv[0].uci().lower()
                                                        s_obj = info_item.get("score")
                                                        s = s_obj.relative.score(mate_score=10000) if s_obj else None
                                                        # Always track the move; first PV = best by rank order
                                                        move_scores[m_uci] = s
                                                        if best_uci is None:
                                                            best_uci = m_uci
                                                        if s is not None:
                                                            if best_score is None or s > best_score:
                                                                best_score = s
                                                                best_uci = m_uci
                                                            worst_score = s  # last scored item is lowest-ranked

                                                eval_data = {
                                                    "best_uci": best_uci,
                                                    "best_score": best_score,
                                                    "moves": move_scores,
                                                }

                                                if best_uci and cache_service:
                                                    cache_service.set_eval_data(inter_fen, target_engine_depth, best_uci, eval_data)

                                                # Early exit conditions:
                                                # 1) Our move u2 is already in the scored moves → done
                                                if u2 in move_scores:
                                                    logger.info(f"[Transpos-2M] MultiPV={mpv_count}: found u2={u2} at score {move_scores[u2]} cp (best={best_score} cp)")
                                                    break
                                                # 2) The worst-ranked move in this batch is already >10 cp
                                                #    below best → u2 (ranked even lower) must be worse → done
                                                if best_score is not None and worst_score is not None and (best_score - worst_score) > 10:
                                                    logger.info(f"[Transpos-2M] MultiPV={mpv_count}: spread {best_score - worst_score} cp > 10 cp, u2={u2} not in top {mpv_count} → rejected")
                                                    break
                                                # Otherwise: u2 might still be within 10 cp → widen search
                                                logger.info(f"[Transpos-2M] MultiPV={mpv_count}: u2={u2} not found, spread {best_score - worst_score if (best_score is not None and worst_score is not None) else '?'} cp ≤ 10 cp → widening")

                                                # Yield to OS so the PC stays responsive between engine calls.
                                                time.sleep(0)
                                            except Exception as e:
                                                logger.warning(f"[Transpos-2M] Engine error analyzing {inter_fen} (MultiPV={mpv_count}): {e}")
                                                eval_data = None
                                                break

                                        engine_eval_cache[inter_fen] = eval_data

                                    if eval_data:
                                        best_uci = eval_data.get("best_uci")
                                        best_score = eval_data.get("best_score")

                                        if u2 == best_uci:
                                            is_best = True
                                            quality = "ausgezeichnet"
                                            quality_label = "🟢 Ausgezeichnet"
                                            logger.info(f"[Transpos-2M] ✓ m2={u2} is the #1 engine move from {inter_fen}")
                                        elif best_score is not None and u2 in eval_data.get("moves", {}):
                                            u2_score = eval_data["moves"][u2]
                                            if u2_score is not None:
                                                cp_loss = best_score - u2_score
                                                if cp_loss <= 10:
                                                    is_best = True
                                                    if cp_loss <= 0:
                                                        quality = "ausgezeichnet"
                                                        quality_label = "🟢 Ausgezeichnet"
                                                    else:
                                                        quality = "solide"
                                                        quality_label = f"🟡 Solide (-{cp_loss} cp)"
                                                    logger.info(f"[Transpos-2M] ✓ m2={u2} accepted: loss {cp_loss} cp <= 10 cp (best={best_uci} [{best_score} cp], m2=[{u2_score} cp])")
                                                else:
                                                    logger.info(f"[Transpos-2M] ✗ m2={u2} rejected: loss {cp_loss} cp > 10 cp (best={best_uci} [{best_score} cp], m2=[{u2_score} cp])")
                                            else:
                                                logger.info(f"[Transpos-2M] ✗ m2={u2} could not be evaluated by engine")
                                        elif best_score is not None:
                                            # u2 was not found in any MultiPV tier → it's worse than the spread threshold
                                            logger.info(f"[Transpos-2M] ✗ m2={u2} not in MultiPV results, beyond threshold (best={best_uci} [{best_score} cp])")
                                        else:
                                            # Fallback if best_score is None (e.g. mock engine or cached move without score)
                                            is_best = (u2 == best_uci)
                                            if not is_best:
                                                logger.info(f"[Transpos-2M] ✗ m2={u2} != best_uci={best_uci} (no engine scores available)")
                                    elif active_engine is None:
                                        # Offline fallback when no live engine is configured and not in cache
                                        is_best = evaluate_user_move(p_inter, inter_fen, u2, p_target, covered_from_inter)
                                        if is_best:
                                            logger.info(f"[Transpos-2M] ✓ m2={u2} accepted via offline heuristic")
                                        else:
                                            logger.info(f"[Transpos-2M] ✗ m2={u2} rejected via offline heuristic")

                                    if is_best:
                                        # Lazy SAN calculation
                                        board_1.pop()
                                        try:
                                            s1 = board_1.san(m1)
                                        except Exception:
                                            s1 = u1
                                        finally:
                                            board_1.push(m1)

                                        try:
                                            s2 = board_1.san(m2)
                                        except Exception:
                                            s2 = u2

                                        prio_score, pos_prio = calculate_potential_prio(p_orig.id, f_orig, u1, s1)
                                        seq_str = f"{s1}  {s2}"
                                        res_item = {
                                            "fen": f_orig,
                                            "target_fen": t2_fen,
                                            "move_san": seq_str,
                                            "path_sans": [s1, s2],
                                            "path_ucis": [u1, u2],
                                            "depth": 2,
                                            "type": "transposition_2",
                                            "turn": "user",
                                            "quality": quality,
                                            "quality_label": quality_label,
                                            "priority_score": prio_score,
                                            "pos_prio": pos_prio,
                                            "popularity": prio_score * 100.0,
                                            "ply_depth": orig_depth,
                                        }
                                        results.append(res_item)
                                        if item_callback:
                                            item_callback(res_item)
                    except Exception:
                        pass

                    board_1.pop()
        finally:
            if own_engine and active_engine:
                try:
                    active_engine.quit()
                except Exception:
                    pass
            if own_cache and cache_service is not None:
                try:
                    cache_service.close()
                except Exception:
                    pass

    def sort_key(item):
        d_val = item["depth"]
        q_val = 0 if item["quality"] == "ausgezeichnet" else (1 if item["quality"] == "solide" else 2)
        return (d_val, q_val, -item.get("popularity", 0))

    return sorted(results, key=sort_key)


def _build_active_edge_index(session: Session) -> Dict[str, set]:
    """Builds an in-memory map {clean_fen: set[normalized_uci]} of all active repertoire moves in 1 SQL query."""
    edges: Dict[str, set] = collections.defaultdict(set)
    rows = (
        session.query(Position.fen, Move.uci, Move.san)
        .join(Move, Move.from_position_id == Position.id)
        .join(RepertoireMove, RepertoireMove.move_id == Move.id)
        .filter(RepertoireMove.is_active == True)
        .all()
    )
    for pos_fen, m_uci, m_san in rows:
        if not pos_fen or not m_uci:
            continue
        clean_f = " ".join(pos_fen.strip().split()[:4])
        norm_u = m_uci.strip().lower()
        edge_set = edges[clean_f]
        edge_set.add(norm_u)
        edge_set.add(m_uci.strip())
        if m_san in CASTLING_SANS:
            alt = CASTLING_ALT.get(norm_u)
            if alt:
                edge_set.add(alt)
    return edges


def is_transposition_path_in_repertoire(
    session: Session,
    item: dict,
    active_edges: Optional[Dict[str, set]] = None,
) -> bool:
    """Returns True if all moves along the transposition path are already active in the repertoire."""
    if not item or not isinstance(item, dict):
        return False
    search_fen = item.get("fen") or item.get("search_fen")
    path_ucis = item.get("path_ucis") or ([item.get("move_uci")] if item.get("move_uci") else [])
    if not search_fen or not path_ucis:
        return False

    try:
        board = chess.Board(search_fen)
        for uci in path_ucis:
            if not uci:
                return False
            curr_fen = board.fen()
            clean_fen = " ".join(curr_fen.strip().split()[:4])
            norm_uci = uci.strip().lower()
            alt_uci = CASTLING_ALT.get(norm_uci)

            if active_edges is not None:
                edge_set = active_edges.get(clean_fen)
                if not edge_set:
                    return False
                if norm_uci not in edge_set and uci not in edge_set and (not alt_uci or alt_uci not in edge_set):
                    return False
            else:
                db_pos = session.query(Position).filter(Position.fen.op('GLOB')(clean_fen + "*")).first()
                if not db_pos:
                    return False
                check_ucis = [norm_uci, uci]
                if alt_uci:
                    check_ucis.append(alt_uci)
                rep = (
                    session.query(RepertoireMove)
                    .join(Move, RepertoireMove.move_id == Move.id)
                    .filter(
                        Move.from_position_id == db_pos.id,
                        Move.uci.in_(check_ucis),
                        RepertoireMove.is_active == True
                    )
                    .first()
                )
                if not rep:
                    return False
            m = chess.Move.from_uci(uci)
            if m not in board.legal_moves:
                return False
            board.push(m)
        return True
    except Exception:
        return False


def save_cached_transpositions(session: Session, items: list, merge: bool = True, validate: bool = True) -> int:
    """
    Saves unadded transposition items to repertoire metadata, pruning already-added moves.
    Returns the count of saved items.
    """
    try:
        from opening_fenix.core.db.meta_utils import get_meta, set_meta
        candidate_items = []
        if merge:
            raw = get_meta(session, "cached_unadded_transpositions")
            if raw:
                try:
                    existing = json.loads(raw)
                    if isinstance(existing, list):
                        candidate_items.extend(existing)
                except Exception:
                    pass
        if items:
            candidate_items.extend(items)

        should_validate = validate or merge
        active_edges = _build_active_edge_index(session) if (should_validate and candidate_items) else {}
        dedup = {}
        for h in candidate_items:
            if not isinstance(h, dict):
                continue
            if should_validate and is_transposition_path_in_repertoire(session, h, active_edges=active_edges):
                continue
            f = " ".join((h.get("fen") or h.get("search_fen") or "").strip().split()[:4])
            ucis = tuple(h.get("path_ucis") or ([h.get("move_uci")] if h.get("move_uci") else []))
            key = (f, ucis, h.get("target_fen", ""))
            dedup[key] = h

        valid_items = list(dedup.values())
        set_meta(session, "cached_unadded_transpositions", json.dumps(valid_items))
        commit_with_retry(session)
        return len(valid_items)
    except Exception as e:
        logger.warning(f"save_cached_transpositions error: {e}")
        return 0


def load_cached_transpositions(session: Session) -> list:
    """Loads saved unadded transpositions from repertoire metadata, pruning any already added."""
    try:
        from opening_fenix.core.db.meta_utils import get_meta, set_meta
        raw = get_meta(session, "cached_unadded_transpositions")
        if not raw:
            return []
        items = json.loads(raw)
        if not isinstance(items, list):
            return []

        active_edges = _build_active_edge_index(session) if items else {}
        exempt_fens = get_exempt_fens(session, "transpositions")
        valid_items = []
        pruned_count = 0
        for h in items:
            if isinstance(h, dict):
                h_fen = " ".join(str(h.get("search_fen") or h.get("fen") or "").strip().split()[:4])
                if h_fen and h_fen in exempt_fens:
                    continue
                if is_transposition_path_in_repertoire(session, h, active_edges=active_edges):
                    pruned_count += 1
                else:
                    valid_items.append(h)

        if pruned_count > 0:
            set_meta(session, "cached_unadded_transpositions", json.dumps(valid_items))
            session.commit()
        return valid_items
    except Exception as e:
        logger.warning(f"load_cached_transpositions error: {e}")
        return []




