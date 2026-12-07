import chess
import chess.engine
import ctypes
import subprocess
import sys
import time
import threading
from PyQt6.QtCore import QThread, pyqtSignal, QElapsedTimer
from opening_fenix.core.logger import logger


def disable_windows_power_throttling(pid: int) -> bool:
    """
    Opts a child process out of Windows 11 EcoQoS / execution-speed power throttling
    so CPU-bound engines spawned with CREATE_NO_WINDOW stay on Performance cores.
    """
    if sys.platform != "win32" or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        import ctypes.wintypes

        class _PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
            _fields_ = [
                ("Version", ctypes.wintypes.ULONG),
                ("ControlMask", ctypes.wintypes.ULONG),
                ("StateMask", ctypes.wintypes.ULONG),
            ]

        PROCESS_SET_INFORMATION = 0x0200
        PROCESS_POWER_THROTTLING = 4
        PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_SET_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            state = _PROCESS_POWER_THROTTLING_STATE(
                1,
                PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
                0,
            )
            return bool(
                kernel32.SetProcessInformation(
                    handle,
                    PROCESS_POWER_THROTTLING,
                    ctypes.byref(state),
                    ctypes.sizeof(state),
                )
            )
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


class EngineThread(QThread):
    info_signal = pyqtSignal(object) # Can be list of strings (status) or list of dicts (analysis)
    db_update_signal = pyqtSignal(str, int, int) # fen, depth, eval (cp)
    analysis_finished_signal = pyqtSignal(str, int, list) # fen, depth, lines_data

    def __init__(self, engine_path, threads=4, depth=20, use_depth_limit=True, multipv=3, hash_size=256):
        super().__init__()
        self.engine_path = engine_path
        self.threads = threads
        self.target_depth = depth
        self.use_depth_limit = use_depth_limit
        self.multipv = multipv
        self.hash_size = hash_size
        self.engine = None
        self.board = None
        self.running = False
        self.is_active = False
        self.lines_cache = {} # Stores latest info for each multipv index
        
        # MultiPV Iteration synchronization state
        self.current_iter_depth = 0
        self.current_iter_lines = {}
        self.completed_lines = {}
        self._completed_depth = 0
        self._last_emitted_depth = 0
        self._force_first_emit = False
        self._last_emit_time = QElapsedTimer()
        self._last_emit_time.start()
        
        # Thread synchronization
        self._lock = threading.Lock()
        self._wake_cond = threading.Condition(self._lock)
        
        # Performance state
        self._target_fen = None
        self._is_analyzing = False
        self._active_analysis = None
        self._config_dirty = False
        self._idle_shutdown_seconds = 120.0
        self._idle_since = None
        
        # Throttling
        self._throttle_timer = QElapsedTimer()
        self._throttle_timer.start()
        self._emit_interval = 40  # ms

    def start_engine(self):
        if not self.engine:
            try:
                # Prevent console window from appearing on Windows
                creationflags = 0
                if sys.platform == "win32":
                    creationflags = subprocess.CREATE_NO_WINDOW

                self.engine = chess.engine.SimpleEngine.popen_uci(self.engine_path, creationflags=creationflags)
                transport = getattr(self.engine, "transport", None)
                pid = transport.get_pid() if transport is not None and hasattr(transport, "get_pid") else None
                if isinstance(pid, int) and pid > 0:
                    disable_windows_power_throttling(pid)
                try:
                    with self._lock:
                        threads_val = self.threads
                        hash_val = self.hash_size
                    config = {}
                    # Check if options are supported before setting them
                    if "Threads" in self.engine.options:
                        config["Threads"] = threads_val
                    if "Hash" in self.engine.options:
                        config["Hash"] = hash_val
                        
                    if config:
                        self.engine.configure(config)
                except Exception as e:
                    logger.warning(f"Engine configuration warning: {e}")
                    self.info_signal.emit([f"Config Warning: {e}"])
                self.running = True
                self.info_signal.emit(["Engine bereit."])
            except Exception as e:
                logger.error(f"Failed to start engine: {e}")
                self.info_signal.emit([f"Engine Fehler: {e}"])

    def _close_engine_process(self):
        with self._lock:
            eng = self.engine
            self.engine = None
        if eng:
            try:
                eng.quit()
            except Exception:
                try:
                    eng.close()
                except Exception:
                    pass

    def _interrupt_active_analysis(self):
        with self._lock:
            analysis = self._active_analysis
        if analysis is not None:
            try:
                analysis.stop()
            except Exception:
                pass

    def release_engine(self):
        """Immediately interrupts any search and closes the engine process to free RAM."""
        with self._lock:
            self.is_active = False
            self._idle_since = None
            self._wake_cond.notify_all()
        self._interrupt_active_analysis()
        self._close_engine_process()

    def stop_engine(self):
        with self._lock:
            self.running = False
            self.is_active = False
            self._idle_since = None
            self._wake_cond.notify_all()
        self._interrupt_active_analysis()
        self._close_engine_process()

    def set_position(self, fen, force_restart=False):
        with self._lock:
            if self._target_fen == fen and not force_restart:
                return
                
            self._target_fen = fen
            self.board = chess.Board(fen)
            self._wake_cond.notify_all()
        self._interrupt_active_analysis()

    def toggle_analysis(self, active):
        should_interrupt = False
        with self._lock:
            if self.is_active == active:
                return
                
            self.is_active = active
            if active:
                self._idle_since = None
                if self._target_fen:
                    self.board = chess.Board(self._target_fen)
            else:
                should_interrupt = True
            self._wake_cond.notify_all()
        if should_interrupt:
            self._interrupt_active_analysis()

    def update_config(self, threads, depth, use_depth_limit, multipv, hash_size=None):
        with self._lock:
            opts_changed = (self.threads != threads) or (hash_size is not None and self.hash_size != hash_size)
            search_changed = (
                opts_changed
                or (self.multipv != multipv)
                or (self.target_depth != depth)
                or (self.use_depth_limit != use_depth_limit)
            )
                
            self.threads = threads
            self.target_depth = depth
            self.use_depth_limit = use_depth_limit
            self.multipv = multipv
            if hash_size is not None:
                self.hash_size = hash_size

            eng = self.engine
            is_analyzing_now = self._active_analysis is not None
            threads_val = self.threads
            hash_val = self.hash_size
            if opts_changed and is_analyzing_now:
                self._config_dirty = True
            self._wake_cond.notify_all()

        if search_changed and is_analyzing_now:
            self._interrupt_active_analysis()

        if opts_changed and eng and not is_analyzing_now:
            try:
                config = {}
                if "Threads" in eng.options:
                    config["Threads"] = threads_val
                if "Hash" in eng.options:
                    config["Hash"] = hash_val

                if config:
                    eng.configure(config)
            except Exception as e:
                logger.warning(f"Error updating engine configuration: {e}")
                self.info_signal.emit([f"Update Config Error: {e}"])

    def run(self):
        self.info_signal.emit(["Engine-Thread gestartet."])
        self.start_engine()

        current_board_fen = None
        current_multipv = None
        current_depth = None
        current_use_depth_limit = None
        current_threads = None
        current_hash_size = None
        info_flags = chess.engine.INFO_BASIC | chess.engine.INFO_SCORE | chess.engine.INFO_PV
        
        while self.running:
            if self.is_active and self.board:
                self._idle_since = None
                # LAZY START: Only start the process when actually analyzing
                if not self.engine:
                    self.start_engine()
                    current_threads = None
                    current_hash_size = None
                
                if not self.engine: # Failed to start
                    with self._lock:
                        self._wake_cond.wait(timeout=1.0)
                    continue

                # Check if we need to start a new analysis
                with self._lock:
                    settings_changed = (
                        (self.multipv != current_multipv)
                        or (self.target_depth != current_depth)
                        or (self.use_depth_limit != current_use_depth_limit)
                        or (self.threads != current_threads)
                        or (self.hash_size != current_hash_size)
                        or self._config_dirty
                    )
                    position_changed = (self._target_fen != current_board_fen)
                    target_fen = self._target_fen
                    target_multipv = self.multipv
                    target_depth = self.target_depth
                    target_use_depth_limit = self.use_depth_limit
                    target_threads = self.threads
                    target_hash = self.hash_size
                    config_dirty = self._config_dirty
                    board_snapshot = self.board.copy() if self.board else None
                
                if position_changed or settings_changed:
                    if config_dirty or (
                        current_threads is not None
                        and (target_threads != current_threads or target_hash != current_hash_size)
                    ):
                        try:
                            cfg = {}
                            opts = getattr(self.engine, "options", None)
                            if opts is not None:
                                if "Threads" in opts:
                                    cfg["Threads"] = target_threads
                                if "Hash" in opts:
                                    cfg["Hash"] = target_hash
                            if cfg:
                                self.engine.configure(cfg)
                        except Exception as cfg_err:
                            logger.warning(f"Error updating engine configuration: {cfg_err}")
                            self.info_signal.emit([f"Update Config Error: {cfg_err}"])
                        with self._lock:
                            if self.threads == target_threads and self.hash_size == target_hash:
                                self._config_dirty = False

                    current_board_fen = target_fen
                    current_multipv = target_multipv
                    current_depth = target_depth
                    current_use_depth_limit = target_use_depth_limit
                    current_threads = target_threads
                    current_hash_size = target_hash
                    self.lines_cache = {}
                    self.current_iter_depth = 0
                    self.current_iter_lines = {}
                    self.completed_lines = {}
                    self._completed_depth = 0
                    self._last_emitted_depth = 0
                    self._force_first_emit = True
                    self._last_emit_time.restart()
                    self._throttle_timer.restart()
                    
                    limit = chess.engine.Limit(depth=target_depth) if target_use_depth_limit else None
                    
                    if not board_snapshot:
                        with self._lock:
                            self._wake_cond.wait(timeout=0.05)
                        continue

                    legal_moves_count = board_snapshot.legal_moves.count()
                    if legal_moves_count == 0:
                        self.info_signal.emit(["Partieende / Keine legalen Züge"])
                        with self._lock:
                            self._wake_cond.wait(timeout=0.1)
                        continue
                        
                    actual_multipv = max(1, min(target_multipv, legal_moves_count))
                    
                    try:
                        self._is_analyzing = True
                        with self.engine.analysis(board_snapshot, limit, multipv=actual_multipv, info=info_flags) as analysis:
                            with self._lock:
                                self._active_analysis = analysis
                                if (
                                    not self.running
                                    or not self.is_active
                                    or self._target_fen != current_board_fen
                                    or self.multipv != current_multipv
                                    or self.target_depth != current_depth
                                    or self.use_depth_limit != current_use_depth_limit
                                    or self.threads != current_threads
                                    or self.hash_size != current_hash_size
                                    or self._config_dirty
                                ):
                                    try:
                                        analysis.stop()
                                    except Exception:
                                        pass
                            for info in analysis:
                                # FAST ABORT CHECKS
                                if not self.running or not self.is_active:
                                    break
                                if self._target_fen != current_board_fen:
                                    break
                                if (
                                    self.multipv != current_multipv
                                    or self.target_depth != current_depth
                                    or self.use_depth_limit != current_use_depth_limit
                                    or self.threads != current_threads
                                    or self.hash_size != current_hash_size
                                    or self._config_dirty
                                ):
                                    break
                                
                                # Process the info packet directly
                                self.process_info(info, board_snapshot, actual_multipv=actual_multipv)
                                
                        # One final flush to ensure the UI gets the very last evaluation
                        if self._target_fen == current_board_fen and self.is_active:
                            if self.completed_lines:
                                self.lines_cache.update(self.completed_lines)
                            if self._completed_depth > self._last_emitted_depth or self._last_emitted_depth == 0:
                                self._emit_current_cache(board_snapshot)
                                if self._completed_depth > self._last_emitted_depth:
                                    self._last_emitted_depth = self._completed_depth

                        # If analysis reached target_depth without being aborted by moves or settings changes:
                        if (self._target_fen == current_board_fen and 
                            self.running and self.is_active and 
                            self.multipv == current_multipv and 
                            self.target_depth == current_depth and
                            self.use_depth_limit == current_use_depth_limit and
                            self.threads == current_threads and
                            self.hash_size == current_hash_size and
                            not self._config_dirty):
                            src_lines = self.completed_lines if self.completed_lines else self.lines_cache
                            final_lines = [
                                src_lines[k].copy() 
                                for k in sorted(src_lines.keys()) 
                                if k <= actual_multipv and src_lines[k].get("pv")
                            ]
                            if final_lines:
                                self.analysis_finished_signal.emit(current_board_fen, current_depth, final_lines)

                        self._is_analyzing = False
                        
                    except Exception as e:
                        self._is_analyzing = False
                        logger.error(f"Analysis error at {current_board_fen}: {e}")
                        self.info_signal.emit([f"Analysis Error: {e}"])
                        
                        self._close_engine_process()
                        self.start_engine()
                        
                        current_board_fen = None # Force restart on next loop
                        current_threads = None
                        current_hash_size = None
                        with self._lock:
                            self._wake_cond.wait(timeout=1.0)
                    finally:
                        with self._lock:
                            self._active_analysis = None
                else:
                    with self._lock:
                        if (
                            self.running
                            and self.is_active
                            and self._target_fen == current_board_fen
                            and self.multipv == current_multipv
                            and self.target_depth == current_depth
                            and self.use_depth_limit == current_use_depth_limit
                            and self.threads == current_threads
                            and self.hash_size == current_hash_size
                            and not self._config_dirty
                        ):
                            self._wake_cond.wait(timeout=0.2)
            else:
                current_board_fen = None 
                # Keep warm for _idle_shutdown_seconds across quick Stop/Start toggles;
                # release RAM once idle grace period expires.
                if self.engine:
                    now = time.monotonic()
                    if self._idle_since is None:
                        self._idle_since = now
                    elif (now - self._idle_since) >= self._idle_shutdown_seconds:
                        self._close_engine_process()
                        self._idle_since = None
                        current_multipv = None
                        current_depth = None
                        current_use_depth_limit = None
                        current_threads = None
                        current_hash_size = None
                with self._lock:
                    if self.running and not (self.is_active and self.board):
                        self._wake_cond.wait(timeout=0.5)
                
        self.stop_engine()

    def process_info(self, info, board, actual_multipv=None):
        if actual_multipv is None:
            actual_multipv = self.multipv

        is_bound = bool(info.get("upperbound") or info.get("lowerbound"))
        # Only cache the raw data quickly (one shallow snapshot per info packet)
        idx = info.get("multipv")
        if idx is None and "pv" in info:
            idx = 1

        if idx is not None:
            if is_bound and self.completed_lines:
                return
            info_snap = info.copy()
            self.lines_cache[idx] = info_snap
            depth = info_snap.get("depth", 0)
            if depth > self.current_iter_depth:
                self.current_iter_depth = depth
                self.current_iter_lines = {idx: info_snap}
            elif depth == self.current_iter_depth:
                self.current_iter_lines[idx] = info_snap

            # When all active MultiPV lines have reached the current depth iteration:
            if len(self.current_iter_lines) >= actual_multipv:
                self.completed_lines = dict(self.current_iter_lines)
                self._completed_depth = depth
                if (
                    self._force_first_emit
                    or (depth >= 18 and depth > self._last_emitted_depth)
                    or self._throttle_timer.hasExpired(self._emit_interval)
                ):
                    self.lines_cache.update(self.completed_lines)
                    self._emit_current_cache(board)
                    self._last_emitted_depth = depth
                    self._force_first_emit = False
                    self._throttle_timer.restart()
                    self._last_emit_time.restart()
                    return

        # Fallback: flush an un-emitted completed depth, or partial pre-completion lines
        if self._throttle_timer.hasExpired(self._emit_interval):
            if self._completed_depth > self._last_emitted_depth and self.completed_lines:
                self.lines_cache.update(self.completed_lines)
                self._emit_current_cache(board)
                self._last_emitted_depth = self._completed_depth
                self._force_first_emit = False
                self._throttle_timer.restart()
                self._last_emit_time.restart()
            elif not self.completed_lines:
                self._emit_current_cache(board)
                self._force_first_emit = False
                self._throttle_timer.restart()
                self._last_emit_time.restart()

    def _emit_current_cache(self, board):
        """Builds strings and emits to UI. Separated from process_info to allow throttling."""
        if not self.lines_cache:
            return
        
        # Calculate synchronized depth to prevent lines showing mismatched depths (e.g. 19 vs 20)
        valid_depths = [self.lines_cache[k].get("depth", 0) for k in sorted(self.lines_cache.keys()) if k <= self.multipv and self.lines_cache[k].get("depth", 0) > 0]
        sync_depth = min(valid_depths) if valid_depths else 0
        
        structured_lines = []
        best_eval_cp = None
        best_depth = 0

        # Process the cached lines
        for idx in sorted(self.lines_cache.keys()):
            if idx > self.multipv:
                continue
                
            line_data = self.lines_cache[idx]
            extracted = self._extract_line_data(line_data, board)
            if extracted:
                if sync_depth > 0:
                    extracted['depth'] = sync_depth
                structured_lines.append(extracted)
                if idx == 1:
                    best_eval_cp = extracted['cp_val']
                    best_depth = extracted['depth']

        if structured_lines:
            self.info_signal.emit(structured_lines)
            if best_eval_cp is not None and best_depth > 0:
                self.db_update_signal.emit(board.fen(), best_depth, best_eval_cp)

    @staticmethod
    def _extract_line_data(line_info, board):
        score = line_info.get("score")
        score_str = "..."
        cp_val = None
        
        if score:
            if score.is_mate():
                mate = score.white().mate()
                score_str = f"M{mate:+d}"
                cp_val = 10000 if mate > 0 else -10000
            else:
                cp = score.white().score()
                if cp is not None:
                    score_str = f"{cp/100:+.2f}"
                    cp_val = cp
        
        pv = line_info.get("pv", [])
        first_uci = pv[0].uci() if (pv and len(pv) > 0) else None
        
        # Optimization: Only push moves we actually intend to show (max 6)
        temp_board = board.copy()
        pv_san = []
        for m in pv[:6]:
            try:
                pv_san.append(temp_board.san(m))
                temp_board.push(m)
            except Exception:
                break
        pv_str = " ".join(pv_san)
        
        depth = line_info.get("depth", 0)
        
        return {
            "score": score_str,
            "depth": depth,
            "pv": pv_str,
            "cp_val": cp_val,
            "first_uci": first_uci
        }
