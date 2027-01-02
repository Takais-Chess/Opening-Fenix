from PyQt6.QtCore import QThread, pyqtSignal
from typing import Optional
import time
from opening_fenix.core.services.analysis_service import run_db_analysis, enrich_position, fetch_single_position_lichess
from opening_fenix.core.services.priority_service import detect_islands
from opening_fenix.core.services.lichess_service import run_lichess_import_and_calculate_scores
from opening_fenix.core.services.import_service import import_pgn_to_db, import_pgn_drawings_only
from opening_fenix.core.services.hole_finder_service import run_hole_finder_task
from opening_fenix.core.services.repertoire_mistake_service import audit_repertoire_mistakes
from opening_fenix.core.utils import (
    get_configured_engine_hash,
    clamp_engine_hash_to_available_ram,
    AUX_INSTANT_MULTIPV_MAX_HASH_MB,
    AUX_PATH_QUALITY_MAX_HASH_MB,
)
from opening_fenix.core.engine import disable_engine_power_throttling
from opening_fenix.core.logger import logger


class AnalysisThread(QThread):
    progress_signal = pyqtSignal(int)
    status_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, repo_name, depth, threads, engine_path, reuse_other_courses: bool = True):
        super().__init__()
        self.repo_name = repo_name
        self.depth = depth
        self.threads = threads
        self.engine_path = engine_path
        self.reuse_other_courses = reuse_other_courses
        self._is_canceled = False

    def run(self):
        success, msg = run_db_analysis(
            self.repo_name, 
            self.engine_path, 
            self.depth, 
            self.threads, 
            progress_callback=self.progress_signal.emit,
            check_cancel=lambda: self._is_canceled,
            reuse_other_courses=self.reuse_other_courses,
            status_callback=self.status_signal.emit
        )
        self.finished_signal.emit(success, msg)

    def cancel(self):
        self._is_canceled = True

class LichessImportThread(QThread):
    progress_signal = pyqtSignal(int)
    status_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, repo_name, elo_category, reuse_other_courses: bool = False, max_data_age_days: Optional[int] = 180):
        super().__init__()
        self.repo_name = repo_name
        self.elo_category = elo_category
        self.reuse_other_courses = reuse_other_courses
        self.max_data_age_days = max_data_age_days
        self._is_canceled = False

    def run(self):
        def on_progress(pct, *args):
            self.progress_signal.emit(pct)
            if len(args) >= 2 and isinstance(args[0], int) and isinstance(args[1], int):
                cur, total = args[0], args[1]
                self.status_signal.emit(f"{cur}/{total}")
            elif len(args) == 1 and isinstance(args[0], str):
                self.status_signal.emit(args[0])

        success, msg = run_lichess_import_and_calculate_scores(
            self.repo_name, 
            self.elo_category, 
            progress_callback=on_progress,
            check_cancel=lambda: self._is_canceled,
            reuse_other_courses=self.reuse_other_courses,
            max_data_age_days=self.max_data_age_days
        )
        self.finished_signal.emit(success, msg)

    def cancel(self):
        self._is_canceled = True

class IslandDetectionThread(QThread):
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, repo_name):
        super().__init__()
        self.repo_name = repo_name

    def run(self):
        success, msg = detect_islands(self.repo_name)
        self.finished_signal.emit(success, msg)


class BackgroundEnrichmentThread(QThread):
    """
    Background thread to enrich a position with Lichess data, engine analysis,
    and local priority scores. Silently works in the background.
    """
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, repo_name, fen, elo_category, engine_path, depth=10):
        super().__init__()
        self.repo_name = repo_name
        self.fen = fen
        self.elo_category = elo_category
        self.engine_path = engine_path
        self.depth = depth

    def run(self):
        success, msg = enrich_position(
            self.repo_name,
            self.fen,
            self.elo_category,
            self.engine_path,
            self.depth
        )
        self.finished_signal.emit(success, msg)


class LichessPositionFetchThread(QThread):
    """
    Lightweight background thread to fetch Lichess Explorer data for a single
    position and Elo category (e.g., when switching DB dropdown or opening DB 2).
    """
    finished_signal = pyqtSignal(bool, str, str, str)

    def __init__(self, repo_name, fen, elo_category, token=None):
        super().__init__()
        self.repo_name = repo_name
        self.fen = fen
        self.elo_category = elo_category
        self.token = token

    def run(self):
        clean_fen = " ".join(self.fen.strip().split()[:4]) if self.fen else ""
        try:
            success, msg = fetch_single_position_lichess(
                self.repo_name,
                self.fen,
                self.elo_category,
                token=self.token,
            )
        except Exception as e:  # never let the worker die silently
            logger.warning(f"LichessPositionFetchThread failed: {e}")
            success, msg = False, "network"
        self.finished_signal.emit(success, msg, clean_fen, self.elo_category)

class PGNImportThread(QThread):
    progress_signal = pyqtSignal(int)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, pgn_path, repo_name, side, level_name, level_order, target_lang="de", subvariations_as_comments: bool = False, drawings_only: bool = False):
        super().__init__()
        self.pgn_path = pgn_path
        self.repo_name = repo_name
        self.side = side
        self.level_name = level_name
        self.level_order = level_order
        self.target_lang = target_lang
        self.subvariations_as_comments = subvariations_as_comments
        self.drawings_only = drawings_only

    def run(self):
        if self.drawings_only:
            success, msg = import_pgn_drawings_only(
                self.pgn_path,
                self.repo_name,
                progress_callback=self.progress_signal.emit,
            )
        else:
            success, msg = import_pgn_to_db(
                self.pgn_path,
                self.repo_name,
                self.side,
                self.level_name,
                self.level_order,
                progress_callback=self.progress_signal.emit,
                target_lang=self.target_lang,
                subvariations_as_comments=self.subvariations_as_comments
            )
        self.finished_signal.emit(success, msg)


from opening_fenix.core.services.course_import_service import (
    CourseImportPlan,
    execute_course_import,
    analyze_course_pgns
)

class CourseAnalysisThread(QThread):
    progress_signal = pyqtSignal(int, str)
    finished_signal = pyqtSignal(bool, object, str)

    def __init__(self, pgn_paths):
        super().__init__()
        self.pgn_paths = pgn_paths
        self._is_canceled = False

    def run(self):
        try:
            def on_progress(games_scanned: int, total_files: int):
                if self._is_canceled:
                    return
                msg = f"Analysiere Kurs-PGN ({games_scanned:,} Partien eingelesen)...".replace(",", ".")
                self.progress_signal.emit(games_scanned, msg)

            res = analyze_course_pgns(self.pgn_paths, progress_callback=on_progress)
            if not self._is_canceled:
                self.finished_signal.emit(True, res, "")
        except Exception as e:
            if not self._is_canceled:
                self.finished_signal.emit(False, None, str(e))

    def cancel(self):
        self._is_canceled = True


class CourseImportThread(QThread):
    progress_signal = pyqtSignal(int, str)
    finished_signal = pyqtSignal(bool, str, object)

    def __init__(self, plan: CourseImportPlan):
        super().__init__()
        self.plan = plan

    def run(self):
        def on_progress(pct: int, msg: str):
            self.progress_signal.emit(pct, msg)

        res = execute_course_import(self.plan, progress_callback=on_progress)
        self.finished_signal.emit(res.success, res.message, res)



from opening_fenix.core.services.maintenance_service import run_group_maintenance

class MaintenanceThread(QThread):
    # Overall summary: (current_repo_index, total_repos, last_completed_name)
    overall_progress_signal = pyqtSignal(int, int, str)
    # Granular status: (repo_name, task_type, percentage, status_text)
    repo_status_signal = pyqtSignal(str, str, int, str)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, repo_configs, tasks, engine_settings=None):
        super().__init__()
        self.repo_configs = repo_configs
        self.tasks = tasks
        self.engine_settings = engine_settings
        self._is_canceled = False

    def run(self):
        success, msg = run_group_maintenance(
            self.repo_configs,
            self.tasks,
            self.engine_settings,
            overall_progress_callback=self.overall_progress_signal.emit,
            repo_status_callback=self.repo_status_signal.emit,
            check_cancel=lambda: self._is_canceled
        )
        self.finished_signal.emit(success, msg)

    def cancel(self):
        self._is_canceled = True

class RepertoireStatsWorker(QThread):
    stats_ready = pyqtSignal(int, str, float, str) # row_index, analysis_status, coverage_pct, elo
    finished = pyqtSignal()

    def __init__(self, repo_data_list):
        """
        repo_data_list: List of dicts {'row': int, 'name': str}
        """
        super().__init__()
        self.repo_data_list = repo_data_list
        self._is_stopped = False

    def stop(self):
        self._is_stopped = True
        self.requestInterruption()

    def cancel(self):
        self.stop()

    def run(self):
        from opening_fenix.core.services.repertoire_core_service import RepertoireService
        service = RepertoireService()
        try:
            for item in self.repo_data_list:
                if self._is_stopped or self.isInterruptionRequested():
                    break
                time.sleep(0)  # Yield GIL between repertoire stats queries without 15.6ms Windows timer sleep
                try:
                    service.set_active_repertoire(item['name'])
                    info = service.get_repertoire_info()
                    if self._is_stopped or self.isInterruptionRequested():
                        break
                    self.stats_ready.emit(item['row'], info.get('depth', 'Error'), info.get('coverage_pct', 0.0), info.get('elo', 'high'))
                except Exception as e:
                    print(f"DEBUG: StatsWorker Error for {item['name']}: {e}")
                    if not self._is_stopped and not self.isInterruptionRequested():
                        self.stats_ready.emit(item['row'], "Error", 0.0, "high")
                finally:
                    service.close()
        finally:
            service.close()
        self.finished.emit()

class HoleFinderThread(QThread):
    finished_signal = pyqtSignal(list, str)
    initial_list_signal = pyqtSignal(list, str)
    item_found_signal = pyqtSignal(dict, str)
    progress_signal = pyqtSignal(int, int, str)
    
    def __init__(self, repo_name, is_test, threshold, elo_range, mode="holes", level=None, find_rare=False,
                 engine_path=None, threads_count=1, engine=None, depth=22, recheck_unadded: bool = False,
                 hash_size: Optional[int] = None, variation_filter=None, max_ply: Optional[int] = None,
                 max_results: Optional[int] = None, max_eval_count: Optional[int] = 5):
        super().__init__()
        self.repo_name = repo_name
        self.is_test = is_test
        self.threshold = threshold
        self.elo_range = elo_range
        self.mode = mode
        self.level = level
        self.find_rare = find_rare
        self.engine_path = engine_path
        self.threads_count = threads_count
        self.engine = engine
        self.depth = depth
        self.recheck_unadded = recheck_unadded
        self.hash_size = hash_size
        self.variation_filter = variation_filter
        self.max_ply = max_ply
        self.max_results = max_results
        self.max_eval_count = max_eval_count
        self._stop_requested = False

    def stop(self):
        self._stop_requested = True
        self.requestInterruption()

    def run(self):
        try:
            def on_item_found(item):
                if not self.isInterruptionRequested() and not self._stop_requested:
                    self.item_found_signal.emit(item, self.mode)

            def on_initial_list(items):
                if not self.isInterruptionRequested() and not self._stop_requested:
                    self.initial_list_signal.emit(items, self.mode)

            def on_progress(current, total, msg):
                if not self.isInterruptionRequested() and not self._stop_requested:
                    self.progress_signal.emit(current, total, msg)

            def check_cancel():
                return self.isInterruptionRequested() or self._stop_requested

            results = run_hole_finder_task(
                self.repo_name, 
                self.is_test, 
                self.threshold, 
                self.elo_range, 
                self.mode, 
                self.level,
                find_rare=self.find_rare,
                engine_path=self.engine_path,
                threads_count=self.threads_count,
                item_callback=on_item_found,
                cancel_check=check_cancel,
                engine=self.engine,
                depth=self.depth,
                progress_callback=on_progress,
                recheck_unadded=self.recheck_unadded,
                hash_size=self.hash_size,
                variation_filter=self.variation_filter,
                max_ply=self.max_ply,
                max_results=self.max_results,
                max_eval_count=self.max_eval_count,
                initial_list_callback=on_initial_list,
            )
            if not self.isInterruptionRequested() and not self._stop_requested:
                self.finished_signal.emit(results, self.mode)
        except Exception as e:
            print(f"DEBUG: HoleFinderThread Error: {e}")
            if not self.isInterruptionRequested() and not self._stop_requested:
                self.finished_signal.emit([], self.mode)


class HoleEvalQueueThread(QThread):
    """
    Lightweight on-demand / top-N refill evaluator for Hole Finder moves.
    Starts at most ONE Stockfish process lazily (only on cache misses) and exits
    immediately once the queue drains — zero idle CPU or RAM.
    """
    eval_done_signal = pyqtSignal(str, str, dict)  # (clean_fen, move_uci, result)

    def __init__(
        self,
        engine_path: str,
        depth: int = 22,
        threads_count: int = 1,
        hash_size: Optional[int] = None,
        parent=None,
    ):
        super().__init__(parent)
        import collections
        import threading

        self.engine_path = engine_path
        self.depth = depth
        self.threads_count = threads_count
        self.hash_size = hash_size
        self._lock = threading.Lock()
        self._queue = collections.deque()
        self._queued_keys = set()
        self._stop_requested = False

    def enqueue(self, fen: str, move_uci: str) -> bool:
        cf = " ".join(str(fen or "").strip().split(" ")[:4])
        mu = str(move_uci or "").strip().lower()
        if not cf or not mu:
            return False
        key = (cf, mu)
        with self._lock:
            if key in self._queued_keys:
                return False
            self._queued_keys.add(key)
            self._queue.append(key)
        return True

    def stop(self):
        self._stop_requested = True
        self.requestInterruption()
        with self._lock:
            self._queue.clear()
            self._queued_keys.clear()

    def run(self):
        import os
        import sys
        import chess.engine
        from opening_fenix.core.services.engine_cache_service import EngineCacheService
        from opening_fenix.core.services.hole_finder_service import evaluate_single_hole_move
        from opening_fenix.core.engine import disable_engine_power_throttling
        from opening_fenix.core.utils import clamp_engine_hash_to_available_ram, get_configured_engine_hash

        cache_service = EngineCacheService()
        parent_memo = {}
        engine = None
        creationflags = (0x08000000 | 0x00004000) if sys.platform == "win32" else 0

        try:
            while not self.isInterruptionRequested() and not self._stop_requested:
                with self._lock:
                    if not self._queue:
                        break
                    cf, mu = self._queue.popleft()
                    self._queued_keys.discard((cf, mu))

                # Check cache first without launching Stockfish
                res = evaluate_single_hole_move(
                    cf,
                    mu,
                    depth=self.depth,
                    engine_path=None,
                    threads_count=self.threads_count,
                    hash_size=self.hash_size,
                    engine=engine,
                    cache_service=cache_service,
                    parent_eval_memo=parent_memo,
                    cancel_check=lambda: self.isInterruptionRequested() or self._stop_requested,
                )

                if res.get("eval_loss") is None and engine is None and not self._stop_requested:
                    if self.engine_path and os.path.exists(self.engine_path):
                        try:
                            engine = chess.engine.SimpleEngine.popen_uci(
                                self.engine_path, creationflags=creationflags
                            )
                            disable_engine_power_throttling(engine)
                            eng_cfg = {}
                            if "Threads" in engine.options:
                                eng_cfg["Threads"] = self.threads_count
                            if "Hash" in engine.options:
                                eng_cfg["Hash"] = clamp_engine_hash_to_available_ram(
                                    self.hash_size if self.hash_size is not None else get_configured_engine_hash()
                                )
                            if eng_cfg:
                                engine.configure(eng_cfg)
                        except Exception:
                            engine = None

                if res.get("eval_loss") is None and engine is not None and not self._stop_requested:
                    res = evaluate_single_hole_move(
                        cf,
                        mu,
                        depth=self.depth,
                        engine_path=self.engine_path,
                        threads_count=self.threads_count,
                        hash_size=self.hash_size,
                        engine=engine,
                        cache_service=cache_service,
                        parent_eval_memo=parent_memo,
                        cancel_check=lambda: self.isInterruptionRequested() or self._stop_requested,
                    )

                if not self.isInterruptionRequested() and not self._stop_requested:
                    self.eval_done_signal.emit(cf, mu, res)
        finally:
            if engine is not None:
                try:
                    engine.quit()
                except Exception:
                    pass
            try:
                cache_service.close()
            except Exception:
                pass


class FenIndexBuilderThread(QThread):
    """
    Builds the in-memory FEN set, repertoire adjacency dict, and pre-computed
    min_reachable_level cache from the repertoire DB using its own sqlite3 connection
    — completely non-blocking.

    Emits (fen_set: set[str], repo_adjacency: dict[str, list[str]], min_reach_cache: dict[str, int])
    """
    ready = pyqtSignal(object, object, object)   # set[str], dict[str, list[str]], dict[str, int]

    def __init__(self, db_path, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self._stopped = False

    def stop(self):
        self._stopped = True
        self.requestInterruption()

    def _is_cancelled(self):
        return self._stopped or self.isInterruptionRequested()

    def run(self):
        import sqlite3
        import collections
        import heapq
        import chess
        con = None
        try:
            if self._is_cancelled():
                return
            con = sqlite3.connect(self.db_path)
            cur = con.cursor()

            # ── 1. All position FENs ──────────────────────────────────────────────
            if self._is_cancelled():
                return
            cur.execute("SELECT id, fen FROM positions")
            fen_set = set()
            id_to_fen = {}
            root_id = None
            clean_root = " ".join(chess.STARTING_FEN.split()[:4])
            while True:
                if self._is_cancelled():
                    return
                rows = cur.fetchmany(1000)
                if not rows:
                    break
                for pid, pfen in rows:
                    if pfen:
                        fn = " ".join(pfen.strip().split()[:4])
                        fen_set.add(fn)
                        id_to_fen[pid] = fn
                        if fn == clean_root:
                            root_id = pid

            # ── 2. Repertoire move adjacency & Dijkstra graph ─────────────────────
            repo_adj: dict = {}
            adj_for_dijkstra = collections.defaultdict(list)
            try:
                if self._is_cancelled():
                    return
                cur.execute("""
                    SELECT p.fen, m.uci, m.from_position_id, m.to_position_id, COALESCE(rm.level, 1)
                    FROM moves m
                    JOIN positions p ON m.from_position_id = p.id
                    INNER JOIN repertoire_moves rm ON rm.move_id = m.id
                    WHERE rm.is_active = 1
                """)
                while True:
                    if self._is_cancelled():
                        return
                    rows = cur.fetchmany(1000)
                    if not rows:
                        break
                    for fen, uci, from_pid, to_pid, lvl in rows:
                        fn = " ".join(fen.strip().split()[:4])
                        repo_adj.setdefault(fn, []).append(uci)
                        adj_for_dijkstra[from_pid].append((to_pid, lvl))
            except Exception as exc:
                import logging
                logging.debug(f"FenIndexBuilderThread move query skipped: {exc}")

            # ── 3. Dijkstra Reachable Level Pre-computation ───────────────────────
            min_reach_cache = {clean_root: 1}
            try:
                if not self._is_cancelled() and root_id is not None:
                    dist = {root_id: 1}
                    pq = [(1, root_id)]
                    pop_count = 0
                    while pq:
                        pop_count += 1
                        if pop_count % 2048 == 0 and self._is_cancelled():
                            return
                        curr_lvl, u = heapq.heappop(pq)
                        if curr_lvl > dist.get(u, float('inf')):
                            continue
                        for v, edge_lvl in adj_for_dijkstra.get(u, []):
                            path_lvl = max(curr_lvl, edge_lvl)
                            if path_lvl < dist.get(v, float('inf')):
                                dist[v] = path_lvl
                                heapq.heappush(pq, (path_lvl, v))

                    for pid, lvl in dist.items():
                        fn = id_to_fen.get(pid)
                        if fn:
                            min_reach_cache[fn] = lvl
            except Exception as exc:
                import logging
                logging.warning(f"FenIndexBuilderThread Dijkstra failed: {exc}")

            if self._is_cancelled():
                return
            self.ready.emit(fen_set, repo_adj, min_reach_cache)
        except Exception as e:
            import logging
            logging.error(f"FenIndexBuilderThread error: {e}")
            if not self._is_cancelled():
                self.ready.emit(set(), {}, {})
        finally:
            if con:
                try:
                    con.close()
                except Exception:
                    pass


class BfsTranspositionThread(QThread):
    """
    BFS over the legal move tree from a starting FEN.
    Checks each reached position against the in-memory FEN index.
    Emits depth_complete after each depth level with ALL results found so far.

    repo_adjacency: dict[fen_norm, list[uci]] built by FenIndexBuilderThread.
    At thread start, a quick in-memory BFS over repo_adjacency identifies FENs
    already reachable via existing repertoire moves — those are silently excluded
    from results so we never show already-connected positions as transpositions.
    (No DB queries inside the thread — zero main-thread contention.)
    """
    depth_complete = pyqtSignal(int, list, bool)   # Emitted when target_depth is reached OR limit hit
    progress_update = pyqtSignal(int)        # Emitted for each intermediate depth

    def __init__(self, start_fen, fen_index, target_depth, repo_adjacency=None, parent=None):
        super().__init__(parent)
        self.start_fen = start_fen
        self.fen_index = fen_index
        self.target_depth = target_depth
        self.repo_adjacency = repo_adjacency or {}
        self._stop = False
        self.MAX_NODES = 500_000

    def stop(self):
        self._stop = True

    # ── helpers ──────────────────────────────────────────────────────────────────

    def _is_repertoire_path(self, path_ucis):
        """Checks if the entire move path is already an existing sequence in the repertoire from start_fen."""
        import chess

        def norm(f):
            return " ".join(f.strip().split()[:4])

        curr_norm = norm(self.start_fen)
        for uci in path_ucis:
            moves = self.repo_adjacency.get(curr_norm, [])
            if uci not in moves:
                return False
            try:
                board = chess.Board(curr_norm + " 0 1")
                board.push(chess.Move.from_uci(uci))
                curr_norm = norm(board.fen())
            except Exception:
                return False
        return True

    # ── main BFS ─────────────────────────────────────────────────────────────────

    def run(self):
        import chess

        def norm(f):
            return " ".join(f.strip().split()[:4])

        start_norm = norm(self.start_fen)
        repo_adj_sets = {k: set(v) for k, v in self.repo_adjacency.items()} if self.repo_adjacency else {}

        # Frontier: list of (full_fen_str, path_ucis, still_in_repo_path)
        frontier = [(self.start_fen, [], True)]
        expanded = {start_norm}          # FENs already expanded — prevents BFS cycles
        all_results = []
        seen_targets = set()             # target FENs already reported
        nodes_explored = 0
        last_yield_ts = time.monotonic()

        for depth in range(1, self.target_depth + 1):
            if self._stop:
                break
            
            self.progress_update.emit(depth)
            next_frontier = []

            for base_fen, path_ucis, still_in_repo in frontier:
                if self._stop or nodes_explored > self.MAX_NODES:
                    break
                
                try:
                    board = chess.Board(base_fen)
                except Exception:
                    continue

                base_norm = norm(base_fen) if still_in_repo else ""
                adj_moves = repo_adj_sets.get(base_norm, ()) if still_in_repo else ()

                # Hoist previous promotion check outside legal_moves loop (~35x fewer Move.from_uci calls)
                prev_promo_sq = None
                if path_ucis:
                    prev_move = chess.Move.from_uci(path_ucis[-1])
                    if prev_move.promotion is not None:
                        prev_promo_sq = prev_move.to_square

                for move in board.legal_moves:
                    if self._stop:
                        break

                    # Filter out underpromotions
                    if move.promotion is not None and move.promotion != chess.QUEEN:
                        continue

                    # If previous move was a promotion and this move captures on the promotion square,
                    # piece choice does not matter to the resulting position — filter out.
                    if prev_promo_sq is not None and move.to_square == prev_promo_sq:
                        continue
                    
                    nodes_explored += 1
                    # Time-sliced GIL yield so the UI thread stays responsive during deep BFS
                    if nodes_explored % 500 == 0:
                        now_ts = time.monotonic()
                        if now_ts - last_yield_ts >= 0.012:
                            time.sleep(0.001)
                            last_yield_ts = time.monotonic()
                    
                    if nodes_explored > self.MAX_NODES:
                        break

                    uci = move.uci()
                    board.push(move)
                    new_fen = board.fen()
                    new_norm = norm(new_fen)
                    board.pop()

                    new_ucis = path_ucis + [uci]
                    next_in_repo = still_in_repo and (uci in adj_moves)

                    # Report if in repertoire, not start position, not yet reported, and not an already connected path
                    if (not next_in_repo
                            and new_norm in self.fen_index
                            and new_norm != start_norm
                            and new_norm not in seen_targets):
                        seen_targets.add(new_norm)
                        # Compute SAN sequence lazily only for matching transposition hits
                        sans = []
                        try:
                            san_board = chess.Board(self.start_fen)
                            for u in new_ucis:
                                m_obj = chess.Move.from_uci(u)
                                sans.append(san_board.san(m_obj))
                                san_board.push(m_obj)
                        except Exception:
                            sans = list(new_ucis)
                        all_results.append({
                            "path_ucis": new_ucis,
                            "path_sans": sans,
                            "target_fen": new_norm,
                            "depth": depth,
                        })

                    # Expand for next depth level if not yet visited
                    if new_norm not in expanded and depth < self.target_depth:
                        expanded.add(new_norm)
                        next_frontier.append((new_fen, new_ucis, next_in_repo))

            frontier = next_frontier
            if nodes_explored > self.MAX_NODES:
                limit_reached = True
                break
        else:
            limit_reached = False

        if not self._stop:
            self.depth_complete.emit(self.target_depth, list(all_results), limit_reached)


class InstantMultiPVThread(QThread):
    """
    Runs MultiPV engine analysis on the CURRENT position (before the transposition move)
    to determine how the transposition move ranks against all other options.
    Emits a dict mapping each transposition UCI to its ranking info.
    """
    finished = pyqtSignal(dict)  # {move_uci: {"rank": int, "delta": float, "best_san": str}}

    def __init__(self, current_fen, transposition_ucis, engine_path, threads_count=1, hash_size: Optional[int] = None, parent=None):
        super().__init__(parent)
        self.current_fen = current_fen
        self.transposition_ucis = list(transposition_ucis)
        self.engine_path = engine_path
        self.threads_count = threads_count
        self.hash_size = hash_size

    def run(self):
        import chess
        import chess.engine
        import subprocess
        import sys
        import time

        results = {}
        engine = None
        try:
            if self.isInterruptionRequested():
                return

            creationflags = 0
            if sys.platform == "win32":
                creationflags = subprocess.CREATE_NO_WINDOW

            from opening_fenix.core.engine import disable_windows_power_throttling

            engine = chess.engine.SimpleEngine.popen_uci(
                self.engine_path, creationflags=creationflags
            )
            transport = getattr(engine, "transport", None)
            pid = transport.get_pid() if transport is not None and hasattr(transport, "get_pid") else None
            if isinstance(pid, int) and pid > 0:
                disable_windows_power_throttling(pid)
            eng_cfg = {}
            if "Threads" in engine.options:
                eng_cfg["Threads"] = self.threads_count
            if "Hash" in engine.options:
                resolved_hash = clamp_engine_hash_to_available_ram(
                    self.hash_size if self.hash_size is not None else get_configured_engine_hash()
                )
                eng_cfg["Hash"] = min(resolved_hash, AUX_INSTANT_MULTIPV_MAX_HASH_MB)
            if eng_cfg:
                engine.configure(eng_cfg)

            board = chess.Board(self.current_fen)
            multipv = max(10, len(self.transposition_ucis) + 5)

            best_info_per_multipv = {}
            if not self.isInterruptionRequested():
                with engine.analysis(board, multipv=multipv) as analysis:
                    start_time = time.time()
                    for info in analysis:
                        if self.isInterruptionRequested() or (time.time() - start_time > 1.5):
                            break
                        if "multipv" in info:
                            best_info_per_multipv[info["multipv"]] = info
                        elif "pv" in info:
                            best_info_per_multipv[1] = info

            # Build ranked list: [(rank, uci, score_cp)]
            ranked = []
            best_score = None
            if not self.isInterruptionRequested() and best_info_per_multipv:
                sorted_infos = [best_info_per_multipv[k] for k in sorted(best_info_per_multipv.keys())]
                for i, info in enumerate(sorted_infos):
                    if "pv" in info and info["pv"]:
                        m_uci = info["pv"][0].uci()
                        score_obj = info.get("score")
                        s = score_obj.white().score(mate_score=10000) if score_obj else 0
                        if best_score is None:
                            best_score = s
                        ranked.append((i + 1, m_uci, s))

            best_san = ""
            if ranked:
                try:
                    best_san = board.san(chess.Move.from_uci(ranked[0][1]))
                except Exception:
                    best_san = ranked[0][1]

            uci_to_rank = {uci: (rank, score) for rank, uci, score in ranked}

            for t_uci in self.transposition_ucis:
                if t_uci in uci_to_rank:
                    rank, score = uci_to_rank[t_uci]
                    delta = (score - best_score) / 100.0 if best_score is not None else 0.0
                else:
                    rank = multipv + 1
                    delta = -99.0
                results[t_uci] = {"rank": rank, "delta": delta, "best_san": best_san}

        except Exception as e:
            import logging
            logging.error(f"InstantMultiPVThread error: {e}")
        finally:
            if engine:
                try:
                    engine.quit()
                except Exception:
                    try:
                        engine.close()
                    except Exception:
                        pass
            if not self.isInterruptionRequested():
                self.finished.emit(results)


class PathQualityEvalThread(QThread):
    """
    Evaluates quality of BFS transposition paths by analysing every intermediate
    position along each path with a shallow MultiPV (depth 10).

    For each move in a path the move is compared to the engine's best:
      - Threshold 0.5 pawns (50 cp) for BOTH the player's moves and the opponent's moves.

    Classification:
      🟡 Möglich   — every move in the path is within 0.5 cp of the engine's best
      🔴 mit Fehlern — at least one move deviates by more than 0.5 cp

    Results are sorted: 🟡 first (ascending depth), 🔴 last (ascending depth).
    """
    finished = pyqtSignal(list)   # classified and sorted path dicts
    progress = pyqtSignal(int, int) # (evaluated_count, total_count)

    THRESHOLD_CP = 50   # 0.5 pawns

    def __init__(self, raw_paths, start_fen, engine_path, threads_count=1, hash_size: Optional[int] = None, parent=None):
        super().__init__(parent)
        self.raw_paths = raw_paths
        self.start_fen = start_fen
        self.engine_path = engine_path
        self.threads_count = threads_count
        self.hash_size = hash_size
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        import chess
        import chess.engine
        import subprocess
        import sys

        def norm(f):
            return " ".join(f.strip().split()[:4])

        engine = None
        classified = []
        MAX_EVAL_POSITIONS = 100
        if not self.raw_paths:
            self.finished.emit([])
            return
        try:
            # ── Step 1: Collect unique (full_fen, move_uci) pairs & pre-record path steps ──
            fen_to_ucis: dict = {}
            fen_norm_to_full: dict = {}
            path_steps_list = []

            for path in self.raw_paths:
                if self._stop:
                    break
                board = chess.Board(self.start_fen)
                steps = []
                valid_path = True
                for uci in path["path_ucis"]:
                    full = board.fen()
                    fn = norm(full)
                    if fn not in fen_to_ucis:
                        fen_to_ucis[fn] = set()
                        fen_norm_to_full[fn] = full
                    fen_to_ucis[fn].add(uci)
                    steps.append((fn, uci))
                    try:
                        board.push(chess.Move.from_uci(uci))
                    except Exception:
                        valid_path = False
                        break
                path_steps_list.append((path, steps, valid_path))

            if self._stop or not fen_to_ucis:
                return

            creationflags = 0
            if sys.platform == "win32":
                # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS (0x00004000)
                creationflags = subprocess.CREATE_NO_WINDOW | 0x00004000

            engine = chess.engine.SimpleEngine.popen_uci(
                self.engine_path, creationflags=creationflags
            )
            disable_engine_power_throttling(engine)
            eng_cfg = {}
            if "Threads" in engine.options:
                eng_cfg["Threads"] = self.threads_count
            if "Hash" in engine.options:
                resolved_hash = clamp_engine_hash_to_available_ram(
                    self.hash_size if self.hash_size is not None else get_configured_engine_hash()
                )
                eng_cfg["Hash"] = min(resolved_hash, AUX_PATH_QUALITY_MAX_HASH_MB)
            if eng_cfg:
                engine.configure(eng_cfg)

            # ── Step 2: Evaluate each unique intermediate FEN once ──
            # (fen_norm, uci) → bool: True = within threshold
            move_ok: dict = {}
            total = len(fen_to_ucis)
            current = 0

            for fn, ucis_needed in fen_to_ucis.items():
                if self._stop or self.isInterruptionRequested():
                    break
                if current >= MAX_EVAL_POSITIONS:
                    # Skip engine analysis if we hit the cap to prevent freezing
                    for uci in ucis_needed:
                        move_ok[(fn, uci)] = True # Assume OK if not evaluated
                    current += 1
                    continue

                if current % 5 == 0:
                    self.progress.emit(current, total)
                current += 1
                
                full_fen = fen_norm_to_full[fn]
                try:
                    board = chess.Board(full_fen)
                    n_pv = max(len(ucis_needed) + 5, 10)
                    info_list = engine.analyse(
                        board,
                        chess.engine.Limit(depth=10),
                        multipv=n_pv,
                    )
                except Exception:
                    # On error mark all moves at this position as OK (don't penalise)
                    for uci in ucis_needed:
                        move_ok[(fn, uci)] = True
                    continue

                best_score = None
                uci_scores: dict = {}
                for info in info_list:
                    if "pv" in info and info["pv"]:
                        m_uci = info["pv"][0].uci()
                        score_obj = info.get("score")
                        if score_obj:
                            s = score_obj.relative.score(mate_score=10000)
                            if best_score is None or s > best_score:
                                best_score = s
                            uci_scores[m_uci] = s

                for uci in ucis_needed:
                    if best_score is None or uci not in uci_scores:
                        move_ok[(fn, uci)] = False   # not in top-N → likely worse than threshold
                    else:
                        delta = best_score - uci_scores[uci]
                        move_ok[(fn, uci)] = delta <= self.THRESHOLD_CP

            # ── Step 3: Classify each path using pre-recorded steps ──
            for path, steps, valid_path in path_steps_list:
                if self._stop:
                    break
                all_ok = valid_path and all(move_ok.get(step, True) for step in steps)

                quality = "möglich" if all_ok else "fehler"
                classified.append({
                    **path,
                    "quality": quality,
                    "quality_label": "🟡 Möglich" if all_ok else "🔴 mit Fehlern",
                })

        except Exception as e:
            import logging
            logging.error(f"PathQualityEvalThread error: {e}")
            # Fallback: return unclassified paths marked as Möglich
            classified = [
                {**p, "quality": "möglich", "quality_label": "🟡 Möglich"}
                for p in self.raw_paths
            ]
        finally:
            if engine:
                try:
                    engine.quit()
                except Exception:
                    try:
                        engine.close()
                    except Exception:
                        pass
            # Sort: 🟡 Möglich first (depth ascending), then 🔴 mit Fehlern (depth ascending)
            classified.sort(key=lambda x: (0 if x["quality"] == "möglich" else 1, x["depth"]))
            self.finished.emit(classified)


class AutoBackupThread(QThread):
    """
    Background worker thread that iterates through all user repertoires on application startup,
    runs checksum deduplication, and creates daily backup snapshots silently.
    """
    def __init__(self, parent=None):
        super().__init__(parent)

    def run(self):
        from opening_fenix.core.services.maintenance_service import list_all_repertoires
        from opening_fenix.core.services.backup_service import create_repertoire_backup
        from opening_fenix.core.logger import logger

        try:
            repos = list_all_repertoires()
            for r in repos:
                repo_name = r["name"] if isinstance(r, dict) and "name" in r else r
                if not repo_name or not isinstance(repo_name, str):
                    continue
                if self.isInterruptionRequested():
                    break
                self.msleep(20)  # Yield GIL before CPU/DB hashing
                if self.isInterruptionRequested():
                    break
                try:
                    create_repertoire_backup(repo_name, trigger_type="auto")
                except Exception as e:
                    logger.warning(f"AutoBackupThread error for repertoire '{repo_name}': {e}")
                if self.isInterruptionRequested():
                    break
                for _ in range(5):
                    if self.isInterruptionRequested():
                        break
                    self.msleep(20)  # Yield GIL to keep GUI animation butter-smooth
        except Exception as ex:
            logger.error(f"AutoBackupThread main error: {ex}")


class CloudSyncThread(QThread):
    """
    Background worker thread for non-blocking CloudSyncService synchronization
    (e.g., startup/shutdown sync, manual 'Sync Now' in Settings, or debounced push after training/editing).
    """
    progress_signal = pyqtSignal(str, int, int)
    finished_signal = pyqtSignal(dict)

    def __init__(self, direction: str = "both", parent=None, scopes=None):
        super().__init__(parent)
        self.direction = direction
        self.scopes = set(scopes) if scopes is not None else None

    def run(self):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        from opening_fenix.core.logger import logger
        try:
            if self.scopes is None and CloudSyncService.is_enabled():
                CloudSyncService.update_session_heartbeat()
            summary = CloudSyncService.sync_now(
                direction=self.direction,
                progress_callback=lambda msg, cur, tot: self.progress_signal.emit(msg, cur, tot),
                scopes=self.scopes,
            )
            self.finished_signal.emit(summary)
        except Exception as e:
            logger.error(f"CloudSyncThread error: {e}")
            self.finished_signal.emit({"enabled": CloudSyncService.is_enabled(), "errors": [str(e)]})


class RepertoireMistakeScanThread(QThread):
    """
    Background worker thread to scan and audit repertoire positions for tactical/strategic mistakes
    where the pawn loss exceeds a specified threshold compared to engine evaluations.
    """
    progress_signal = pyqtSignal(int, int, int)
    mistake_found_signal = pyqtSignal(dict)
    finished_signal = pyqtSignal(bool, str, list)

    def __init__(self, repo_name: str, depth: int, threads: int, engine_path: str, hash_size: Optional[int] = None, threshold_pawns: float = 0.5, parent=None):
        super().__init__(parent)
        self.repo_name = repo_name
        self.depth = depth
        self.threads = threads
        self.engine_path = engine_path
        self.hash_size = hash_size
        self.threshold_pawns = threshold_pawns
        self._is_canceled = False

    def run(self):
        success, msg, mistakes = audit_repertoire_mistakes(
            self.repo_name,
            self.engine_path,
            depth=self.depth,
            threads=self.threads,
            hash_size=self.hash_size,
            threshold_pawns=self.threshold_pawns,
            progress_callback=self.progress_signal.emit,
            mistake_callback=self.mistake_found_signal.emit,
            check_cancel=lambda: self._is_canceled
        )
        self.finished_signal.emit(success, msg, mistakes)

    def cancel(self):
        self._is_canceled = True



class BookExportThread(QThread):
    progress_signal = pyqtSignal(int, str)
    success_signal = pyqtSignal(str)
    error_signal = pyqtSignal(str)

    def __init__(self, db_path: str, output_path: str, output_format: str = "pdf", level: Optional[int] = None, language: str = "de"):
        super().__init__()
        self.db_path = db_path
        self.output_path = output_path
        self.output_format = output_format
        self.level = level
        self.language = language
        self._is_canceled = False

    def run(self):
        try:
            from opening_fenix.core.services.book_export_service import export_repertoire_book

            def cb(pct, total, msg):
                self.progress_signal.emit(pct, msg)
                return self._is_canceled

            final_file = export_repertoire_book(
                db_path=self.db_path,
                output_path=self.output_path,
                output_format=self.output_format,
                level=self.level,
                language=self.language,
                progress_callback=cb
            )
            if self._is_canceled:
                return
            self.success_signal.emit(final_file)
        except Exception as e:
            import traceback
            try:
                logger.error("BookExportThread failed: %s", traceback.format_exc())
            except Exception:
                pass
            if not getattr(self, "_is_canceled", False):
                try:
                    self.error_signal.emit(str(e))
                except Exception:
                    pass

    def cancel(self):
        self._is_canceled = True


class GameSyncThread(QThread):
    """Background worker that fetches completed Lichess/Chess.com games and matches deviations."""
    progress_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(dict)
    failed_signal = pyqtSignal(str)

    def __init__(
        self,
        profile_name: str,
        settings: dict,
        config: Optional[dict] = None,
        force_rescan_since: bool = False,
        max_games_per_account: Optional[int] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.profile_name = profile_name
        self.settings = dict(settings or {})
        self.config = dict(config or {})
        self.force_rescan_since = bool(force_rescan_since)
        self.max_games_per_account = int(max_games_per_account) if max_games_per_account is not None else None
        self._is_canceled = False

    def cancel(self):
        self._is_canceled = True
        self.requestInterruption()

    def _check_cancel(self) -> bool:
        return self._is_canceled or self.isInterruptionRequested()

    def run(self):
        try:
            skip_lichess = False
            token = self.config.get("lichess_token")
            if self.config.get("lichess_lockout_enabled", False):
                try:
                    from opening_fenix.core.services.lichess_lockout_service import (
                        check_players_in_game,
                        get_monitored_usernames,
                    )
                    monitored = get_monitored_usernames(self.config)
                    if monitored:
                        is_playing, _, _ = check_players_in_game(monitored, token=token)
                        if is_playing:
                            skip_lichess = True
                except Exception as e:
                    logger.debug(f"Lockout check before game sync skipped: {e}")

            from opening_fenix.core.services.game_deviation_service import sync_online_games_for_profile

            summary = sync_online_games_for_profile(
                profile_name=self.profile_name,
                settings=self.settings,
                lichess_token=token,
                force_rescan_since=self.force_rescan_since,
                skip_lichess=skip_lichess,
                max_games_per_account=self.max_games_per_account,
                check_cancel=self._check_cancel,
                progress_callback=self.progress_signal.emit,
            )
            if not self._check_cancel():
                self.finished_signal.emit(summary)
        except Exception as e:
            logger.warning(f"GameSyncThread failed: {e}")
            if not self._check_cancel():
                self.failed_signal.emit(str(e))
