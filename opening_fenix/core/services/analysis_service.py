import os
import sys
import time
import datetime
import json
import chess
import chess.engine
from typing import Tuple, Callable, Optional, List, Dict
from sqlalchemy import or_, func
from sqlalchemy.orm import Session

from opening_fenix.core.db.models import Position, Move, RepertoireMove
from opening_fenix.core.db.database import DatabaseManager, commit_with_retry
from opening_fenix.core.db.meta_utils import get_meta, set_meta
from opening_fenix.core.utils import get_user_dir, get_repertoire_db_path, get_configured_engine_hash, clamp_engine_hash_to_available_ram
from opening_fenix.core.engine import disable_engine_power_throttling
from opening_fenix.core.services.priority_service import calculate_local_priority_scores
from opening_fenix.core.services.lichess_service import ELO_MAPPING, LichessData
from opening_fenix.core.services.engine_cache_service import EngineCacheService
from opening_fenix.core.logger import logger
from opening_fenix.core.translation import tr_ui
import collections
import urllib.request
import urllib.parse

def order_positions_topologically(session: Session, positions: list) -> list:
    """
    Sorts positions in Breadth-First Search (BFS) / topological order starting from the root position(s).
    
    Analyzing positions closer to the root first seeds Stockfish's in-memory Transposition Table (TT)
    with evaluations of subtrees, maximizing hash hits and significantly speeding up subsequent searches
    deeper down the tree.
    """
    if len(positions) <= 1:
        return positions

    # Fetch move graph (from_pos -> to_pos)
    all_moves = session.query(Move.from_position_id, Move.to_position_id).all()
    graph = collections.defaultdict(list)
    has_incoming = set()
    all_from_ids = set()

    for f_id, t_id in all_moves:
        graph[f_id].append(t_id)
        has_incoming.add(t_id)
        all_from_ids.add(f_id)

    queue = collections.deque()
    seen = set()

    # 1. Look for standard starting FEN
    start_pos = session.query(Position.id).filter(
        Position.fen.startswith("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR")
    ).first()

    if start_pos:
        start_id = start_pos[0]
        queue.append(start_id)
        seen.add(start_id)

    # 2. Add any other root positions (in-degree 0) for non-standard or multi-root repertoires
    for f_id in sorted(all_from_ids):
        if f_id not in has_incoming and f_id not in seen:
            queue.append(f_id)
            seen.add(f_id)

    pos_id_order = {}
    order = 0
    while queue:
        curr = queue.popleft()
        pos_id_order[curr] = order
        order += 1
        for nxt in graph.get(curr, []):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)

    # Sort positions by BFS discovery order; unreached/orphan positions sort deterministically by id
    return sorted(positions, key=lambda p: (pos_id_order.get(p.id, 999999999), p.id))


def extract_score_val(score_obj, board_turn: chess.Color) -> int:
    """Extracts centipawn score relative to the moving player."""
    if hasattr(score_obj, 'relative') and hasattr(score_obj.relative, 'score'):
        try:
            rel_val = score_obj.relative.score(mate_score=100000)
            if isinstance(rel_val, (int, float)):
                return int(rel_val)
        except TypeError:
            try:
                rel_val = score_obj.relative.score(100000)
                if isinstance(rel_val, (int, float)):
                    return int(rel_val)
            except Exception:
                pass
        except Exception:
            pass

    if hasattr(score_obj, 'white') and hasattr(score_obj.white, 'score'):
        try:
            w_val = score_obj.white.score(mate_score=100000)
            if isinstance(w_val, (int, float)):
                return int(-w_val if board_turn == chess.BLACK else w_val)
        except TypeError:
            try:
                w_val = score_obj.white.score(100000)
                if isinstance(w_val, (int, float)):
                    return int(-w_val if board_turn == chess.BLACK else w_val)
            except Exception:
                pass
        except Exception:
            pass
    return 0


def evaluate_multipv_exhaustiveness(
    board: chess.Board,
    depth: int,
    lines_info: List[dict],
    repertoire_uci: Optional[str] = None
) -> Tuple[List[str], bool, Optional[str], Optional[int]]:
    """
    Evaluates a completed set of MultiPV lines for exhaustiveness and good moves.

    A MultiPV result is exhaustive if:
      1. len(lines_info) >= board.legal_moves.count() (all legal moves evaluated)
      OR
      2. The worst evaluated line drops > threshold below the best move
         (50 cp for depth <= 17, 30 cp for depth > 17).
         Because MultiPV lines are strictly sorted descending by score, all unevaluated lines
         are mathematically guaranteed to also be worse than the threshold.

    Returns:
        (good_moves, is_exhaustive, best_uci, best_score_white_cp)
    """
    legal_moves_count = board.legal_moves.count()
    if legal_moves_count == 0:
        return ([repertoire_uci] if repertoire_uci else [], True, None, None)

    valid_lines = [inf for inf in lines_info if inf and 'pv' in inf and inf['pv']]
    if not valid_lines:
        return ([repertoire_uci] if repertoire_uci else [], False, None, None)

    threshold = 50 if depth <= 17 else 30

    best_info = valid_lines[0]
    best_uci = best_info['pv'][0].uci() if ('pv' in best_info and best_info['pv']) else None
    best_rel = extract_score_val(best_info.get('score'), board.turn)

    best_score_white_cp = None
    if hasattr(best_info.get('score'), 'white') and hasattr(best_info['score'].white, 'score'):
        try:
            w_sc = best_info['score'].white().score(mate_score=100000)
            if isinstance(w_sc, (int, float)):
                best_score_white_cp = int(w_sc)
        except Exception:
            pass
    if best_score_white_cp is None:
        best_score_white_cp = -best_rel if board.turn == chess.BLACK else best_rel

    good_moves = []
    if repertoire_uci:
        good_moves.append(repertoire_uci)

    for info in valid_lines:
        cand_uci = info['pv'][0].uci()
        cand_rel = extract_score_val(info.get('score'), board.turn)
        loss = best_rel - cand_rel
        if loss <= threshold:
            if cand_uci not in good_moves:
                good_moves.append(cand_uci)

    evaluated_count = len(valid_lines)
    is_exhaustive = False

    if evaluated_count >= legal_moves_count:
        is_exhaustive = True
    elif evaluated_count > 0:
        worst_info = valid_lines[-1]
        worst_rel = extract_score_val(worst_info.get('score'), board.turn)
        worst_loss = best_rel - worst_rel
        if worst_loss > threshold:
            is_exhaustive = True

    return (good_moves, is_exhaustive, best_uci, best_score_white_cp)


def evaluate_position_alternate_moves(
    analyse_func: Callable[[chess.Board, chess.engine.Limit, int], list],
    board: chess.Board,
    depth: int,
    repertoire_uci: Optional[str] = None,
    check_cancel: Optional[Callable[[], bool]] = None,
    max_engine_multipv: Optional[int] = None
) -> Tuple[List[str], bool, Optional[str], Optional[int]]:
    """
    Robust, uncapped adaptive MultiPV search to find all alternate good moves.
    
    Returns:
        (good_moves, is_exhaustive, best_uci, best_score_white_cp)
    """
    legal_moves_count = board.legal_moves.count()
    if legal_moves_count == 0:
        return ([repertoire_uci] if repertoire_uci else [], True, None, None)

    threshold = 50 if depth <= 17 else 30
    max_possible = min(legal_moves_count, max_engine_multipv or 500)
    current_mpv = min(3, max_possible)

    is_exhaustive = False
    best_uci = None
    best_score_white_cp = None
    good_moves = []
    if repertoire_uci:
        good_moves.append(repertoire_uci)

    while True:
        if check_cancel and check_cancel():
            break

        results = analyse_func(board, chess.engine.Limit(depth=depth), current_mpv)
        if check_cancel and check_cancel():
            break
        if not results:
            break

        # Best move and score
        best_info = results[0]
        if 'pv' in best_info and best_info['pv']:
            best_uci = best_info['pv'][0].uci()

        best_rel = extract_score_val(best_info.get('score'), board.turn)
        if hasattr(best_info.get('score'), 'white') and hasattr(best_info['score'].white, 'score'):
            try:
                w_sc = best_info['score'].white().score(mate_score=100000)
                if isinstance(w_sc, (int, float)):
                    best_score_white_cp = int(w_sc)
            except Exception:
                pass
        if best_score_white_cp is None:
            best_score_white_cp = -best_rel if board.turn == chess.BLACK else best_rel

        # Collect moves within threshold
        for info in results:
            if 'pv' not in info or not info['pv']:
                continue
            cand_uci = info['pv'][0].uci()
            cand_rel = extract_score_val(info.get('score'), board.turn)
            loss = best_rel - cand_rel
            if loss <= threshold:
                if cand_uci not in good_moves:
                    good_moves.append(cand_uci)

        evaluated_count = len(results)

        # If engine returned fewer lines than requested, it exhausted available moves (or mock finished)
        if evaluated_count < current_mpv:
            is_exhaustive = True
            break

        # If all legal moves of the position have been evaluated
        if evaluated_count >= legal_moves_count:
            is_exhaustive = True
            break

        # Check cutoff on the lowest-ranked evaluated line
        worst_info = results[-1]
        worst_rel = extract_score_val(worst_info.get('score'), board.turn)
        worst_loss = best_rel - worst_rel

        if worst_loss > threshold:
            # Cutoff achieved! All remaining moves must have loss >= worst_loss > threshold
            is_exhaustive = True
            break

        # If we reached the maximum allowable MultiPV
        if current_mpv >= max_possible:
            is_exhaustive = True
            break

        # Cutoff not reached: expand MultiPV (+3 lines) and continue
        current_mpv = min(current_mpv + 3, max_possible)

    return list(dict.fromkeys(good_moves)), is_exhaustive, best_uci, best_score_white_cp


def update_position_alternate_moves(
    pos: Position,
    depth: int,
    good_moves: List[str],
    is_exhaustive: bool,
    best_uci: Optional[str] = None,
    best_score_cp: Optional[int] = None,
    cache_service: Optional[EngineCacheService] = None
):
    """
    Safely updates Position.good_moves and analysis_depth:
      - Only replaces good_moves if is_exhaustive is True AND depth >= existing analysis_depth.
      - If non-exhaustive, merges new moves non-destructively without losing existing candidates.
      - Never downgrades analysis_depth.
      - Updates global EngineCacheService.
    """
    existing_moves = []
    if pos.good_moves:
        try:
            parsed = json.loads(pos.good_moves)
            if isinstance(parsed, list):
                existing_moves = parsed
        except Exception:
            pass

    current_depth = pos.analysis_depth or 0
    if is_exhaustive and depth >= current_depth:
        # Exhaustive search: safe to overwrite
        pos.good_moves = json.dumps(list(dict.fromkeys(good_moves)))
        pos.analysis_depth = depth
        if best_score_cp is not None:
            pos.engine_eval = best_score_cp
        if cache_service:
            cache_service.set_alternate_moves(pos.fen, depth, good_moves, is_exhaustive=True, best_uci=best_uci)
            if best_uci:
                cache_service.set_best_move(pos.fen, depth, best_uci)
    else:
        # Non-exhaustive or lower depth: merge non-destructively
        merged = list(dict.fromkeys(existing_moves + good_moves))
        pos.good_moves = json.dumps(merged)
        if pos.analysis_depth is None:
            pos.analysis_depth = depth
        if best_score_cp is not None and pos.engine_eval is None:
            pos.engine_eval = best_score_cp
        if cache_service:
            cache_service.set_alternate_moves(pos.fen, depth, merged, is_exhaustive=False, best_uci=best_uci)


def run_db_analysis(
    repo_name: str, 
    engine_path: str, 
    depth: int, 
    threads: int, 
    progress_callback: Optional[Callable[[int], None]] = None, 
    check_cancel: Optional[Callable[[], bool]] = None, 
    hash_size: Optional[int] = None,
    reuse_other_courses: bool = True,
    status_callback: Optional[Callable[[str], None]] = None
) -> Tuple[bool, str]:
    db_path = get_repertoire_db_path(repo_name)
    db = DatabaseManager(db_path)
    session = db.get_session()

    engine = None
    cache_service = None
    try:
        player_color = get_meta(session, "color", "w")
        turn_filter = Position.fen.like(f'% {player_color} %')

        reused_count = 0
        if reuse_other_courses:
            from opening_fenix.core.services.analysis_sync_service import sync_analysis_data_from_other_repertoires
            reused_count = sync_analysis_data_from_other_repertoires(
                target_session=session,
                current_repo_name=repo_name,
                target_depth=depth,
                player_color=player_color,
                check_cancel=check_cancel,
                status_callback=status_callback
            )
            if check_cancel and check_cancel():
                return False, "Analyse abgebrochen. Bisheriger Fortschritt wurde gespeichert."

        query = session.query(Position).filter(
            turn_filter,
            or_(Position.analysis_depth == None, Position.analysis_depth < depth)
        )
        
        positions_to_analyze = query.all()
        total_positions = len(positions_to_analyze)
        if total_positions == 0:
            if progress_callback:
                try:
                    progress_callback(100, 0, 0)
                except TypeError:
                    progress_callback(100)
            if reused_count > 0:
                return True, f"Erfolg: {reused_count} Positionen wurden aus anderen Kursen übernommen. Alle Positionen sind auf Tiefe {depth} oder tiefer analysiert."
            return True, f"Alle Positionen sind bereits auf Tiefe {depth} oder tiefer analysiert."

        if status_callback:
            if reused_count > 0:
                status_callback(f"{reused_count} Positionen aus anderen Kursen übernommen. Analysiere verbleibende {total_positions} Positionen...")
            else:
                status_callback(f"Keine passenden Analysen in anderen Kursen gefunden. Analysiere {total_positions} Positionen...")

        # Order positions in BFS / topological order to maximize Stockfish hash hits
        positions_to_analyze = order_positions_topologically(session, positions_to_analyze)

        # Pre-fetch repertoire moves and cached alternate moves BEFORE launching Stockfish
        rep_moves_map: Dict[int, str] = {}
        for from_pid, m_uci in session.query(Move.from_position_id, Move.uci).join(RepertoireMove).all():
            if from_pid is not None and from_pid not in rep_moves_map:
                rep_moves_map[from_pid] = m_uci

        cache_service = EngineCacheService()
        cached_alt_map = cache_service.get_alternate_moves_batch(
            (p.fen for p in positions_to_analyze if p.fen),
            min_depth=depth,
            require_exhaustive=True,
        )

        creationflags = 0
        if sys.platform == "win32":
            # CREATE_NO_WINDOW (0x08000000) | BELOW_NORMAL_PRIORITY_CLASS (0x00004000)
            creationflags = 0x08000000 | 0x00004000

        max_mpv_engine = 500

        effective_hash = clamp_engine_hash_to_available_ram(
            hash_size if hash_size is not None else get_configured_engine_hash()
        )

        def _ensure_engine_started():
            nonlocal engine, max_mpv_engine
            if engine is not None:
                return
            engine = chess.engine.SimpleEngine.popen_uci(engine_path, creationflags=creationflags)
            disable_engine_power_throttling(engine)
            engine.configure({"Threads": threads, "Hash": effective_hash})
            if hasattr(engine, "options") and isinstance(engine.options, dict) and "MultiPV" in engine.options:
                opt = engine.options["MultiPV"]
                if hasattr(opt, "max") and opt.max is not None:
                    max_mpv_engine = opt.max

        def analyse_with_cancel(board_to_analyse, limit, multipv=1):
            _ensure_engine_started()
            if isinstance(engine, chess.engine.SimpleEngine):
                results = {}
                try:
                    with engine.analysis(board_to_analyse, limit, multipv=multipv) as analysis:
                        for info in analysis:
                            if check_cancel and check_cancel():
                                break
                            pv_idx = info.get("multipv", 1) - 1
                            results[pv_idx] = info
                    return [results[k] for k in sorted(results.keys()) if "pv" in results[k] and results[k]["pv"]]
                except Exception:
                    if check_cancel and check_cancel():
                        return []
                    raise
            return engine.analyse(board_to_analyse, limit, multipv=multipv)

        last_ui_ts = 0.0
        for i, pos in enumerate(positions_to_analyze):
            if check_cancel and check_cancel():
                try:
                    commit_with_retry(session)
                except Exception:
                    session.rollback()
                return False, "Analyse abgebrochen. Bisheriger Fortschritt wurde gespeichert."
            
            # Refresh position state to avoid ObjectDeletedError/StaleDataError if modified or deleted in Creator
            current_pos = session.get(Position, pos.id)
            if current_pos is None:
                if progress_callback:
                    pct = int((i + 1) * 100 / total_positions)
                    now = time.monotonic()
                    if i == 0 or (i + 1) == total_positions or (now - last_ui_ts) >= 0.15:
                        last_ui_ts = now
                        try:
                            progress_callback(pct, i + 1, total_positions)
                        except TypeError:
                            progress_callback(pct)
                continue

            repertoire_uci = rep_moves_map.get(current_pos.id)

            # 1. Check global engine cache first for exhaustive alternate moves
            parts = current_pos.fen.strip().split(" ")
            clean_key = " ".join(parts[:4])
            cached_alt = cached_alt_map.get(clean_key)
            if cached_alt is None and not cached_alt_map:
                cached_alt = cache_service.get_alternate_moves(current_pos.fen, min_depth=depth, require_exhaustive=True)
            if cached_alt:
                c_moves = list(cached_alt["good_moves"])
                if repertoire_uci and repertoire_uci not in c_moves:
                    c_moves.append(repertoire_uci)
                current_pos.good_moves = json.dumps(list(dict.fromkeys(c_moves)))
                current_pos.analysis_depth = cached_alt["depth"]
            else:
                # 2. Start engine outside per-position exception handler so startup failures propagate cleanly
                _ensure_engine_started()
                try:
                    board = chess.Board(current_pos.fen)
                    good_moves, is_exhaustive, best_uci, best_score_cp = evaluate_position_alternate_moves(
                        analyse_func=analyse_with_cancel,
                        board=board,
                        depth=depth,
                        repertoire_uci=repertoire_uci,
                        check_cancel=check_cancel,
                        max_engine_multipv=max_mpv_engine
                    )

                    if check_cancel and check_cancel():
                        try:
                            commit_with_retry(session)
                        except Exception:
                            session.rollback()
                        return False, "Analyse abgebrochen. Bisheriger Fortschritt wurde gespeichert."

                    current_pos = session.get(Position, pos.id)
                    if current_pos is not None:
                        update_position_alternate_moves(
                            pos=current_pos,
                            depth=depth,
                            good_moves=good_moves,
                            is_exhaustive=is_exhaustive,
                            best_uci=best_uci,
                            best_score_cp=best_score_cp,
                            cache_service=cache_service
                        )

                except Exception as e:
                    logger.error(f"Error analyzing FEN {pos.fen}: {e}")
                    # Preserve existing good_moves on error without blanking out

            pct = int((i + 1) * 100 / total_positions)
            now = time.monotonic()
            if i == 0 or (i + 1) == total_positions or (now - last_ui_ts) >= 0.15:
                last_ui_ts = now
                if progress_callback:
                    try:
                        progress_callback(pct, i + 1, total_positions)
                    except TypeError:
                        progress_callback(pct)

                if status_callback:
                    if reused_count > 0:
                        status_callback(f"{reused_count} übernommen. Engine-Analyse: {i + 1}/{total_positions} ({pct}%)")
                    else:
                        status_callback(f"Engine-Analyse: {i + 1}/{total_positions} ({pct}%)")
            
            if (i + 1) % 10 == 0 or (i + 1) == total_positions:
                try:
                    commit_with_retry(session)
                except Exception as commit_err:
                    try:
                        session.rollback()
                    except Exception:
                        pass
                    try:
                        session.close()
                    except Exception:
                        pass
                    session = db.get_session()
                    logger.warning(f"Batch commit warning during analysis: {commit_err}")
        
        # Invalidate cache after successful analysis
        set_meta(session, "ana_cache_count", "-1")
        try:
            commit_with_retry(session)
        except Exception:
            session.rollback()
        
        return True, f"Analyse von {total_positions} Positionen abgeschlossen."

    except Exception as e:
        session.rollback()
        return False, f"Fehler bei der Analyse: {e}"
    finally:
        if cache_service:
            try:
                cache_service.close()
            except Exception:
                pass
        if engine:
            try:
                engine.quit()
            except Exception:
                pass
        if session:
            try:
                session.close()
            except Exception:
                pass
        if db:
            try:
                db.close()
            except Exception:
                pass

def _resolve_status(status_key: str) -> str:
    if not status_key:
        return ""
    if status_key == "repo_not_found":
        return tr_ui("analysis.repo_not_found", "Repertoire nicht gefunden")
    if status_key == "no_player_moves":
        return tr_ui("analysis.no_player_moves", "Keine Spielerzüge")
    if status_key == "not_analyzed":
        return tr_ui("analysis.not_analyzed", "Nicht analysiert")
    if status_key == "partially_analyzed":
        return tr_ui("analysis.partially_analyzed", "Teilweise analysiert")
    if status_key == "error_checking_status":
        return tr_ui("analysis.error_checking_status", "Fehler bei Statusprüfung")
    if status_key.startswith("depth:"):
        parts = status_key.split(":")
        depth_val = parts[1] if len(parts) > 1 else "-"
        return tr_ui("analysis.depth", "Tiefe: {depth}", depth=depth_val)
    if status_key.startswith("depth_range:"):
        parts = status_key.split(":")
        min_val = parts[1] if len(parts) > 1 else "-"
        max_val = parts[2] if len(parts) > 2 else "-"
        return tr_ui("analysis.depth_range", "Tiefe: Zwischen {min} und {max}", min=min_val, max=max_val)
    
    # Fallback to legacy string if it contains German words
    if status_key == "Keine Spielerzüge":
        return tr_ui("analysis.no_player_moves", "Keine Spielerzüge")
    if status_key == "Nicht analysiert":
        return tr_ui("analysis.not_analyzed", "Nicht analysiert")
    if status_key == "Teilweise analysiert":
        return tr_ui("analysis.partially_analyzed", "Teilweise analysiert")
    
    import re
    if "Tiefe: Zwischen" in status_key:
        m = re.search(r"Zwischen\s+(\d+)\s+und\s+(\d+)", status_key)
        if m:
            return tr_ui("analysis.depth_range", "Tiefe: Zwischen {min} und {max}", min=m.group(1), max=m.group(2))
    if "Tiefe:" in status_key:
        m = re.search(r"Tiefe:\s+(\d+)", status_key)
        if m:
            return tr_ui("analysis.depth", "Tiefe: {depth}", depth=m.group(1))
    return status_key

_ORIG_GET_META = get_meta
_ORIG_DATABASE_MANAGER = DatabaseManager


def get_repertoire_analysis_status(repo_name: str, session: Optional[Session] = None) -> str:
    from opening_fenix.core.services.local_ui_cache import (
        connect_sqlite_readonly,
        get_local_ui_cache_section,
        set_local_ui_cache_section,
    )

    db_path = get_repertoire_db_path(repo_name) if repo_name else ""
    abs_db_path = os.path.abspath(db_path) if db_path and os.path.exists(db_path) else ""

    def _sig_for(p: str):
        if not p:
            return (0, 0, 0, 0)
        try:
            st = os.stat(p)
            db_m, db_s = st.st_mtime_ns, st.st_size
        except OSError:
            return (0, 0, 0, 0)
        try:
            wst = os.stat(p + "-wal")
            wm, ws = wst.st_mtime_ns, wst.st_size
        except OSError:
            wm, ws = 0, 0
        return (db_m, db_s, wm, ws)

    sig = _sig_for(abs_db_path)

    if session is None and get_meta is _ORIG_GET_META and DatabaseManager is _ORIG_DATABASE_MANAGER:
        if not abs_db_path:
            return _resolve_status("repo_not_found")
        local_ana = get_local_ui_cache_section(abs_db_path, sig, "analysis_status")
        if isinstance(local_ana, dict) and local_ana.get("status_key"):
            return _resolve_status(str(local_ana["status_key"]))
        conn = None
        try:
            conn = connect_sqlite_readonly(abs_db_path, timeout=5)
            cur = conn.cursor()
            cur.execute("SELECT key, value FROM metadata WHERE key IN ('color', 'ana_cache_count', 'ana_cache_status')")
            meta = dict(cur.fetchall())
            player_color = meta.get("color", "w")
            total_p = cur.execute("SELECT COUNT(id) FROM positions").fetchone()[0] or 0
            cached_count = meta.get("ana_cache_count", "-1")
            cached_status = meta.get("ana_cache_status", "")
            if str(total_p) == str(cached_count) and cached_status:
                set_local_ui_cache_section(abs_db_path, sig, "analysis_status", {"total_pos": total_p, "status_key": cached_status})
                return _resolve_status(cached_status)

            stats = cur.execute(
                "SELECT COUNT(id), COUNT(analysis_depth), MIN(analysis_depth), MAX(analysis_depth) "
                "FROM positions WHERE fen LIKE ?",
                (f"% {player_color} %",),
            ).fetchone()
            total_player_pos, analyzed_count, min_depth, max_depth = stats
            if not total_player_pos or total_player_pos == 0:
                status_key = "no_player_moves"
            elif not analyzed_count or analyzed_count == 0:
                status_key = "not_analyzed"
            elif analyzed_count < total_player_pos:
                status_key = "partially_analyzed"
            elif min_depth == max_depth:
                status_key = f"depth:{min_depth}"
            else:
                status_key = f"depth_range:{min_depth}:{max_depth}"
            set_local_ui_cache_section(abs_db_path, sig, "analysis_status", {"total_pos": total_p, "status_key": status_key})
            return _resolve_status(status_key)
        except Exception as e:
            print(f"Error getting analysis status for {repo_name}: {e}")
            return _resolve_status("error_checking_status")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    db = None
    if session is None:
        if not abs_db_path:
            return _resolve_status("repo_not_found")
        db = DatabaseManager(abs_db_path, read_only=True)
        session = db.get_session()

    try:
        player_color = get_meta(session, "color", "w")
        turn_filter = Position.fen.like(f'% {player_color} %')

        # Performance check: Compare with local cache or existing DB cache
        total_p = session.query(func.count(Position.id)).scalar() or 0
        use_local_cache = (get_meta is _ORIG_GET_META)
        local_ana = get_local_ui_cache_section(abs_db_path, sig, "analysis_status") if (abs_db_path and use_local_cache) else None
        if (
            isinstance(local_ana, dict)
            and local_ana.get("total_pos") == total_p
            and local_ana.get("status_key")
        ):
            return _resolve_status(str(local_ana["status_key"]))

        cached_count = get_meta(session, "ana_cache_count", "-1")
        cached_status = get_meta(session, "ana_cache_status", "")

        if str(total_p) == str(cached_count) and cached_status:
            if abs_db_path and use_local_cache:
                set_local_ui_cache_section(abs_db_path, sig, "analysis_status", {"total_pos": total_p, "status_key": cached_status})
            return _resolve_status(cached_status)

        # If no valid cache, calculate with FAST SQL
        stats = session.query(
            func.count(Position.id),
            func.count(Position.analysis_depth),
            func.min(Position.analysis_depth),
            func.max(Position.analysis_depth)
        ).filter(turn_filter).first()

        total_player_pos, analyzed_count, min_depth, max_depth = stats

        status_key = ""
        if not total_player_pos or total_player_pos == 0:
            status_key = "no_player_moves"
        elif not analyzed_count or analyzed_count == 0:
            status_key = "not_analyzed"
        elif analyzed_count < total_player_pos:
            status_key = "partially_analyzed"
        elif min_depth == max_depth:
            status_key = f"depth:{min_depth}"
        else:
            status_key = f"depth_range:{min_depth}:{max_depth}"

        # Persist only in local UI cache so read-only inspection never mutates synced repertoire DBs
        if abs_db_path and use_local_cache:
            set_local_ui_cache_section(abs_db_path, sig, "analysis_status", {"total_pos": total_p, "status_key": status_key})
        return _resolve_status(status_key)

    except Exception as e:
        print(f"Error getting analysis status for {repo_name}: {e}")
        return _resolve_status("error_checking_status")
    finally:
        if db is not None:
            session.close()
            db.close()

def enrich_position(repo_name: str, fen: str, elo_category: str, engine_path: str, depth: int = 10, reuse_other_courses: bool = True) -> Tuple[bool, str]:
    db_path = get_repertoire_db_path(repo_name)
    from opening_fenix.core.logger import logger
    logger.info(f"enrich_position: Using DB at {db_path}")
    db = DatabaseManager(db_path)
    session = db.get_session()
    cache_service = None

    try:
        # ── Phase 1: Quick read-only inspection (release session before slow I/O) ──
        clean_fen = " ".join(fen.strip().split()[:4])
        pos = session.query(Position).filter_by(fen=clean_fen).first()
        if not pos:
            pos = session.query(Position).filter(
                Position.fen.between(clean_fen + " ", clean_fen + " ~")
            ).first()
            if not pos:
                return False, "Position not found in DB."

        pos_id = pos.id
        pos_fen = pos.fen
        pos_depth = pos.analysis_depth

        positions_to_check = [pos]
        parents = session.query(Position).join(Move, Move.from_position_id == Position.id).filter(Move.to_position_id == pos.id).all()
        positions_to_check.extend(parents)

        user_color = get_meta(session, "color", "w")

        candidate_clean_fens = list(dict.fromkeys(
            " ".join(p_obj.fen.split(" ")[:4]) for p_obj in positions_to_check if p_obj.fen
        ))
        existing_clean_fens = set()
        if candidate_clean_fens:
            existing_clean_fens = {
                row[0]
                for row in session.query(LichessData.fen)
                .filter(LichessData.elo_range == elo_category, LichessData.fen.in_(candidate_clean_fens))
                .all()
            }
        missing_lichess_fens: List[str] = [f for f in candidate_clean_fens if f not in existing_clean_fens]

        rep_moves_ucis = [
            rm.uci for rm in session.query(Move).join(RepertoireMove).filter(Move.from_position_id == pos_id).all()
        ]
        repertoire_uci = rep_moves_ucis[0] if rep_moves_ucis else None

        # Close read session before network and engine work so SQLite is never locked during I/O
        session.close()
        session = None

        # ── Phase 2: Lock-free external I/O & Engine evaluation ──
        lichess_token = os.environ.get("LICHESS_TOKEN")
        if not lichess_token:
            from opening_fenix.core import config_service
            conf = config_service.load_config(user_dir=get_user_dir())
            lichess_token = conf.get("lichess_token")

        fetched_lichess: List[Tuple[str, str]] = []
        for p_clean in missing_lichess_fens:
            ratings = ELO_MAPPING.get(elo_category, ['1800', '2000'])
            if elo_category == 'masters':
                url = f"https://explorer.lichess.org/masters?variant=standard&fen={urllib.parse.quote(p_clean)}"
            else:
                url = f"https://explorer.lichess.org/lichess?variant=standard&fen={urllib.parse.quote(p_clean)}&ratings={','.join(ratings)}&speeds=rapid,classical"

            try:
                headers = {'User-Agent': 'OpeningFenix/1.0'}
                if lichess_token and lichess_token != "YOUR_TOKEN_HERE":
                    headers['Authorization'] = f'Bearer {lichess_token}'

                req = urllib.request.Request(url, headers=headers)
                from opening_fenix.core.utils import safe_urlopen
                with safe_urlopen(req, timeout=10) as response:
                    data = json.loads(response.read().decode('utf-8'))
                    moves_data = data.get('moves', [])
                    if moves_data:
                        moves_dict = {
                            move['uci']: {
                                'white': move.get('white', 0),
                                'draws': move.get('draws', 0),
                                'black': move.get('black', 0),
                                'total': move.get('white', 0) + move.get('draws', 0) + move.get('black', 0)
                            } for move in moves_data if 'uci' in move
                        }
                        fetched_lichess.append((p_clean, json.dumps(moves_dict)))
            except Exception as e:
                print(f"Lichess fetch failed for enrichment of {p_clean}: {e}")

        cache_service = EngineCacheService()
        cached_alt = None
        cross_repo_alt = None
        engine_result = None

        if pos_depth is None or pos_depth < depth:
            # 1. Check global engine cache first (instant O(1))
            cached_alt = cache_service.get_alternate_moves(pos_fen, min_depth=depth, require_exhaustive=True)

            # 2. Check other courses via indexed O(1) lookup (without holding a target DB lock)
            if not cached_alt and reuse_other_courses:
                from opening_fenix.core.services.analysis_sync_service import find_position_analysis_in_other_repertoires
                cross_repo_alt = find_position_analysis_in_other_repertoires(
                    clean_fen=clean_fen,
                    current_repo_name=repo_name,
                    target_depth=depth
                )

            # 3. Run local engine outside DB transaction if still needed
            if not cached_alt and not cross_repo_alt and engine_path and os.path.exists(engine_path):
                engine = None
                try:
                    creationflags = 0
                    if sys.platform == "win32":
                        creationflags = 0x08000000 | 0x00004000
                    engine = chess.engine.SimpleEngine.popen_uci(engine_path, creationflags=creationflags)
                    engine.configure({"Threads": 1})
                    board = chess.Board(pos_fen)

                    max_engine_mpv = 500
                    if hasattr(engine, "options") and isinstance(engine.options, dict) and "MultiPV" in engine.options:
                        opt = engine.options["MultiPV"]
                        if hasattr(opt, "max") and opt.max is not None:
                            max_engine_mpv = opt.max

                    def analyse_wrapper(b, limit, mpv):
                        res = engine.analyse(b, limit, multipv=mpv)
                        return res if isinstance(res, list) else [res]

                    engine_result = evaluate_position_alternate_moves(
                        analyse_func=analyse_wrapper,
                        board=board,
                        depth=depth,
                        repertoire_uci=repertoire_uci,
                        max_engine_multipv=max_engine_mpv
                    )
                except Exception as e:
                    logger.error(f"Engine analysis failed for enrichment: {e}")
                finally:
                    if engine:
                        try:
                            engine.quit()
                        except Exception:
                            pass

        # ── Phase 3: Ultra-fast write transaction (~1ms) ──
        session = db.get_session()
        pos = session.get(Position, pos_id)
        if not pos:
            return False, "Position not found in DB."

        if fetched_lichess:
            fetched_clean_keys = [p_clean for p_clean, _ in fetched_lichess]
            already_present = {
                row[0]
                for row in session.query(LichessData.fen)
                .filter(LichessData.elo_range == elo_category, LichessData.fen.in_(fetched_clean_keys))
                .all()
            }
            for p_clean, moves_json_str in fetched_lichess:
                if p_clean not in already_present:
                    already_present.add(p_clean)
                    session.add(LichessData(fen=p_clean, elo_range=elo_category, moves_json=moves_json_str))
                    try:
                        session.flush()
                    except Exception:
                        session.rollback()
                        pos = session.get(Position, pos_id)
                        if not pos:
                            return False, "Position not found in DB."
                        logger.debug(f"Ignored Lichess data insert collision for {p_clean}")

        if pos.analysis_depth is None or pos.analysis_depth < depth:
            if cached_alt:
                c_moves = list(cached_alt["good_moves"])
                for r_uci in rep_moves_ucis:
                    if r_uci not in c_moves:
                        c_moves.append(r_uci)
                pos.good_moves = json.dumps(list(dict.fromkeys(c_moves)))
                pos.analysis_depth = cached_alt["depth"]
                session.flush()
            elif cross_repo_alt:
                best_depth, cand_moves, best_eval = cross_repo_alt
                merged_moves = list(cand_moves)
                for r_uci in rep_moves_ucis:
                    if r_uci not in merged_moves:
                        merged_moves.append(r_uci)
                pos.good_moves = json.dumps(list(dict.fromkeys(merged_moves)))
                pos.analysis_depth = best_depth
                if best_eval is not None:
                    pos.engine_eval = best_eval
                session.flush()
            elif engine_result:
                good_moves, is_exhaustive, best_uci, best_score_cp = engine_result
                update_position_alternate_moves(
                    pos=pos,
                    depth=depth,
                    good_moves=good_moves,
                    is_exhaustive=is_exhaustive,
                    best_uci=best_uci,
                    best_score_cp=best_score_cp,
                    cache_service=cache_service
                )
                session.flush()

        parent_moves = session.query(Move).filter_by(to_position_id=pos.id).all()
        if parent_moves:
            for pm in parent_moves:
                calculate_local_priority_scores(session, pm.from_position_id, elo_category)
        else:
            calculate_local_priority_scores(session, pos.id, elo_category)

        commit_with_retry(session)
        return True, "Enrichment complete."

    except Exception as e:
        if session:
            session.rollback()
        print(f"Enrichment error: {e}")
        return False, str(e)
    finally:
        if cache_service:
            try:
                cache_service.close()
            except Exception:
                pass
        if session:
            session.close()
        db.close()


def reset_repertoire_engine_analysis(repo_name: str) -> int:
    """
    Clears analysis_depth, good_moves, and engine_eval for all positions in the specified repertoire.
    Repertoire moves, variations, comments, and training progress remain 100% untouched.
    
    Returns the number of positions reset.
    """
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return 0
    db = DatabaseManager(db_path)
    session = db.get_session()
    try:
        updated = session.query(Position).filter(
            or_(
                Position.analysis_depth.isnot(None),
                Position.good_moves.isnot(None),
                Position.engine_eval.isnot(None)
            )
        ).update(
            {
                Position.analysis_depth: None,
                Position.good_moves: None,
                Position.engine_eval: None
            },
            synchronize_session=False
        )
        commit_with_retry(session)
        logger.info(f"Reset engine analysis for {updated} positions in '{repo_name}'.")
        return updated
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to reset engine analysis in '{repo_name}': {e}")
        raise
    finally:
        session.close()
        db.close()


def reset_all_repertoires_engine_analysis(clear_global_cache: bool = True) -> Tuple[int, Dict[str, int]]:
    """
    Clears analysis_depth, good_moves, and engine_eval across all repertoires in the active profile.
    Optionally clears alternate moves data from the global engine cache.
    
    Returns (total_positions_reset, {repo_name: count_reset}).
    """
    from opening_fenix.core.services.repertoire_service import RepertoireService
    repo_service = RepertoireService()
    all_repos = repo_service.get_all_repertoires()
    results = {}
    total = 0
    for r in all_repos:
        cnt = reset_repertoire_engine_analysis(r)
        results[r] = cnt
        total += cnt

    if clear_global_cache:
        cache = None
        try:
            cache = EngineCacheService()
            cache.clear_alternate_moves()
            logger.info("Cleared alternate moves data from global engine cache.")
        except Exception as e:
            logger.warning(f"Failed to clear alternate moves from global cache: {e}")
        finally:
            if cache:
                try:
                    cache.close()
                except Exception:
                    pass

    return total, results


# Status codes returned by fetch_single_position_lichess() on failure
LICHESS_FETCH_NO_TOKEN = "no_token"
LICHESS_FETCH_UNAUTHORIZED = "unauthorized"
LICHESS_FETCH_RATE_LIMITED = "rate_limited"
LICHESS_FETCH_NETWORK = "network"


def fetch_single_position_lichess(
    repo_name: str,
    fen: str,
    elo_category: str,
    token: Optional[str] = None,
) -> Tuple[bool, str]:
    """
    Lightweight, lock-free single-position Lichess Explorer fetch.
    Checks the local LichessData cache first; if missing or empty, queries the
    Lichess Explorer API (masters or rated rapid/classical) and upserts the result.

    The Lichess Explorer requires an API token. On failure the message is one of
    the LICHESS_FETCH_* status codes so the UI can show a helpful hint.
    On success the message is "cached" or "fetched".
    """
    clean_fen = " ".join(fen.strip().split()[:4]) if fen else ""
    if not repo_name or not clean_fen or not elo_category:
        return False, "Invalid parameters."

    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return False, "Repertoire DB not found."

    db = DatabaseManager(db_path)
    session = db.get_session()
    try:
        # Phase 1: Quick cache check before releasing session
        existing = session.query(LichessData).filter_by(fen=clean_fen, elo_range=elo_category).first()
        if existing and existing.moves_json and existing.moves_json.strip() not in ("", "{}"):
            return True, "cached"
    except Exception as e:
        logger.debug(f"fetch_single_position_lichess cache check failed: {e}")
    finally:
        session.close()
        session = None

    # Resolve token (explicit > environment > config.json). The explorer rejects anonymous requests.
    from opening_fenix.core.services.lichess_service import clean_lichess_token
    lichess_token = clean_lichess_token(token) if token is not None else ""
    if not lichess_token:
        lichess_token = clean_lichess_token(os.environ.get("LICHESS_TOKEN"))
    if not lichess_token:
        try:
            from opening_fenix.core import config_service
            conf = config_service.load_config(user_dir=get_user_dir())
            lichess_token = clean_lichess_token(conf.get("lichess_token"))
        except Exception:
            lichess_token = ""
    if not lichess_token:
        db.close()
        return False, LICHESS_FETCH_NO_TOKEN

    # Phase 2: Lock-free network I/O
    import urllib.error
    try:
        if elo_category == "masters":
            url = f"https://explorer.lichess.org/masters?variant=standard&fen={urllib.parse.quote(clean_fen)}"
        else:
            ratings = ELO_MAPPING.get(elo_category, ["1800", "2000"])
            url = (
                f"https://explorer.lichess.org/lichess?variant=standard"
                f"&fen={urllib.parse.quote(clean_fen)}"
                f"&ratings={','.join(ratings)}&speeds=rapid,classical"
            )

        headers = {
            "User-Agent": "OpeningFenix/1.0",
            "Authorization": f"Bearer {lichess_token}",
        }

        req = urllib.request.Request(url, headers=headers)
        from opening_fenix.core.utils import safe_urlopen
        with safe_urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))
            moves_data = data.get("moves", [])
            if moves_data:
                moves_dict = {
                    move["uci"]: {
                        "white": move.get("white", 0),
                        "draws": move.get("draws", 0),
                        "black": move.get("black", 0),
                        "total": move.get("white", 0) + move.get("draws", 0) + move.get("black", 0),
                    }
                    for move in moves_data
                    if "uci" in move
                }
                moves_json_str = json.dumps(moves_dict)
            else:
                moves_json_str = "{}"
    except urllib.error.HTTPError as e:
        logger.info(f"fetch_single_position_lichess HTTP {e.code} for {clean_fen} ({elo_category})")
        db.close()
        if e.code in (401, 403):
            return False, LICHESS_FETCH_UNAUTHORIZED
        if e.code == 429:
            return False, LICHESS_FETCH_RATE_LIMITED
        return False, LICHESS_FETCH_NETWORK
    except Exception as e:
        logger.info(f"fetch_single_position_lichess network fetch failed for {clean_fen} ({elo_category}): {e}")
        db.close()
        return False, LICHESS_FETCH_NETWORK

    # Phase 3: Upsert result
    session = db.get_session()
    try:
        existing = session.query(LichessData).filter_by(fen=clean_fen, elo_range=elo_category).first()
        now = datetime.datetime.now()
        if existing:
            existing.moves_json = moves_json_str
            existing.fetched_at = now
        else:
            session.add(
                LichessData(
                    fen=clean_fen,
                    elo_range=elo_category,
                    moves_json=moves_json_str,
                    fetched_at=now,
                )
            )
        commit_with_retry(session)
        return True, "fetched"
    except Exception as e:
        session.rollback()
        logger.debug(f"fetch_single_position_lichess DB upsert failed for {clean_fen} ({elo_category}): {e}")
        return False, str(e)
    finally:
        session.close()
        db.close()


