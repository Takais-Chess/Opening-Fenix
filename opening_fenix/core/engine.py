import chess
import chess.engine
import os
import subprocess
import sys
import time
import threading
from typing import Optional
from PyQt6.QtCore import QThread, pyqtSignal, QElapsedTimer
from opening_fenix.core.logger import logger
from opening_fenix.core.utils import resolve_engine_hash, clamp_engine_hash_to_available_ram

_ENGINE_ID_CACHE_LOCK = threading.Lock()
_ENGINE_ID_CACHE: dict = {}


def _engine_path_cache_key(engine_path: Optional[str]) -> Optional[tuple]:
    if not engine_path or not isinstance(engine_path, str):
        return None
    clean_path = engine_path.strip().strip('"\'')
    if not clean_path or not os.path.isfile(clean_path):
        return None
    try:
        st = os.stat(clean_path)
        return (os.path.normcase(os.path.abspath(clean_path)), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def invalidate_engine_id_cache() -> None:
    """Clears cached UCI engine identifier lookups."""
    with _ENGINE_ID_CACHE_LOCK:
        _ENGINE_ID_CACHE.clear()


def register_engine_identifier(engine_path: Optional[str], engine_id: Optional[str]) -> None:
    """Records a known UCI engine identifier for the given binary path and file metadata."""
    if not isinstance(engine_id, str) or not engine_id.strip():
        return
    key = _engine_path_cache_key(engine_path)
    if key is None:
        return
    with _ENGINE_ID_CACHE_LOCK:
        _ENGINE_ID_CACHE[key] = engine_id.strip()


def resolve_engine_identifier(engine_path: Optional[str]) -> Optional[str]:
    """
    Returns a cached UCI 'id name' identifier for the engine binary at engine_path.
    Probes the binary once per (path, mtime_ns, size), falling back to basename on probe failure.
    Returns None if engine_path is empty or does not exist on disk.
    """
    if not engine_path or not isinstance(engine_path, str):
        return None
    clean_path = engine_path.strip().strip('"\'')
    key = _engine_path_cache_key(clean_path)
    if key is None:
        return None

    with _ENGINE_ID_CACHE_LOCK:
        if key in _ENGINE_ID_CACHE:
            return _ENGINE_ID_CACHE[key]

    engine_id: Optional[str] = None
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            [clean_path],
            input="uci\nquit\n",
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=3,
            creationflags=creationflags,
        )
        for line in (proc.stdout or "").splitlines():
            stripped = line.strip()
            if stripped.lower().startswith("id name "):
                name = stripped[8:].strip()
                if name:
                    engine_id = name
                    break
    except Exception:
        pass

    if not engine_id:
        base = os.path.basename(clean_path).strip()
        engine_id = base if base else None

    with _ENGINE_ID_CACHE_LOCK:
        _ENGINE_ID_CACHE[key] = engine_id
    return engine_id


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
        kernel32.OpenProcess.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.BOOL, ctypes.wintypes.DWORD]
        kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE
        kernel32.SetProcessInformation.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.LPVOID,
            ctypes.wintypes.DWORD,
        ]
        kernel32.SetProcessInformation.restype = ctypes.wintypes.BOOL
        kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        kernel32.CloseHandle.restype = ctypes.wintypes.BOOL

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


def disable_engine_power_throttling(engine) -> bool:
    """Extracts the UCI engine transport PID and disables Windows EcoQoS power throttling."""
    try:
        transport = getattr(engine, "transport", None)
        pid = transport.get_pid() if transport is not None and hasattr(transport, "get_pid") else None
        if isinstance(pid, int) and pid > 0:
            return disable_windows_power_throttling(pid)
    except Exception:
        pass
    return False


class EngineThread(QThread):
    info_signal = pyqtSignal(object) # Can be list of strings (status) or list of dicts (analysis)
    db_update_signal = pyqtSignal(str, int, int) # fen, depth, eval (cp)
    analysis_finished_signal = pyqtSignal(str, int, list) # fen, depth, lines_data
    cache_snapshot_signal = pyqtSignal(str, int, list) # fen, depth, lines_data

    def __init__(self, engine_path, threads=4, depth=20, use_depth_limit=True, multipv=3, hash_size=None):
        super().__init__()
        self.engine_path = engine_path
        self.threads = threads
        self.target_depth = depth
        self.use_depth_limit = use_depth_limit
        self.multipv = multipv
        self.hash_size = resolve_engine_hash(hash_size)
        self.engine = None
        self.engine_id: Optional[str] = None
        self.board = None
        self.running = False
        self.is_active = False
        self.lines_cache = {} # Stores latest info for each multipv index
        
        # MultiPV Iteration synchronization state
        self.current_iter_depth = 0
        self.current_iter_lines = {}
        self._pending_depth_lines = {}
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
        self._position_infinite = False
        self._effective_use_depth_limit = use_depth_limit
        self._last_snapshot_depth = 0
        self._is_analyzing = False
        self._active_analysis = None
        self._config_dirty = False
        self._force_restart = False
        self._applied_threads = None
        self._applied_hash = None

        # Smart ucinewgame state (prevents stale TT / 32-search generation8 wraparound)
        self._game_token = object()
        self._searches_since_reset = 0
        self._max_searches_before_reset = 24
        self._last_analyzed_board = None
        self._last_hashfull = 0
        self._force_new_game = False

        # Idle & background RAM release state
        self._idle_shutdown_seconds = 45.0
        self._finished_idle_shutdown_seconds = 60.0
        self._background_idle_shutdown_seconds = 10.0
        self._is_background = False
        self._release_when_idle = False
        self._idle_since = None
        
        # Throttling
        self._throttle_timer = QElapsedTimer()
        self._throttle_timer.start()
        self._emit_interval = 40  # ms

    def reset_game_state(self):
        """Marks the next search to issue ucinewgame (e.g. on repertoire switch)."""
        with self._lock:
            self._force_new_game = True
            self._last_hashfull = 0

    def set_background_mode(self, is_background: bool, release_immediately_if_idle: bool = False):
        """Notifies the engine thread whether the app is in the background or minimized."""
        with self._lock:
            self._is_background = bool(is_background)
            if self._is_background:
                if release_immediately_if_idle:
                    self._release_when_idle = True
                if self._idle_since is None and not self._is_analyzing and self.engine is not None:
                    self._idle_since = time.monotonic()
            else:
                self._release_when_idle = False
            self._wake_cond.notify_all()

    @staticmethod
    def _should_reset_game(prev_board, new_board, searches_since_reset: int, last_hashfull: int, max_searches: int = 24) -> bool:
        """
        Determines whether ucinewgame should be sent before analyzing new_board.
        Preserves warm TT across single-line navigation, while resetting on unrelated
        jumps, after max_searches searches (avoiding Stockfish's 32-search generation8
        wraparound), or when TT is saturated on a non-direct jump.
        """
        if prev_board is None or new_board is None:
            return False
        if searches_since_reset >= max_searches:
            return True
        if prev_board.board_fen() == new_board.board_fen() and prev_board.turn == new_board.turn:
            return False

        prev_map = prev_board.piece_map()
        new_map = new_board.piece_map()
        piece_count_delta = abs(len(prev_map) - len(new_map))
        diff_squares = sum(1 for sq in (set(prev_map) | set(new_map)) if prev_map.get(sq) != new_map.get(sq))

        is_direct_continuation = (diff_squares <= 4 and piece_count_delta <= 1)
        is_nearby_line = (diff_squares <= 8 and piece_count_delta <= 3)

        if not is_nearby_line:
            return True
        if last_hashfull >= 950 and not is_direct_continuation:
            return True
        return False

    def _get_idle_timeout_seconds(self) -> float:
        """Returns the active idle shutdown threshold in seconds (must be called under self._lock)."""
        if self._is_background and self._release_when_idle:
            return 0.0
        if self._is_background:
            return float(self._background_idle_shutdown_seconds)
        if self.is_active:
            return float(self._finished_idle_shutdown_seconds)
        return float(self._idle_shutdown_seconds)

    def start_engine(self):
        if not self.engine:
            try:
                # Prevent console window from appearing on Windows
                creationflags = 0
                if sys.platform == "win32":
                    creationflags = subprocess.CREATE_NO_WINDOW

                self.engine = chess.engine.SimpleEngine.popen_uci(self.engine_path, creationflags=creationflags)
                raw_id = (getattr(self.engine, "id", None) or {}).get("name")
                if isinstance(raw_id, str) and raw_id.strip():
                    self.engine_id = raw_id.strip()
                    register_engine_identifier(self.engine_path, self.engine_id)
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
                        config["Hash"] = clamp_engine_hash_to_available_ram(hash_val)
                        
                    if config:
                        self.engine.configure(config)
                    with self._lock:
                        self._applied_threads = threads_val
                        self._applied_hash = hash_val
                        if self.threads == threads_val and self.hash_size == hash_val:
                            self._config_dirty = False
                        self._searches_since_reset = 0
                        self._last_analyzed_board = None
                        self._last_hashfull = 0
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
            self._applied_threads = None
            self._applied_hash = None
            self._searches_since_reset = 0
            self._last_analyzed_board = None
            self._last_hashfull = 0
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

    def set_position(self, fen, force_restart=False, infinite=False):
        inf_flag = bool(infinite)
        with self._lock:
            if self._target_fen == fen and self._position_infinite == inf_flag and not force_restart:
                return
            infinite_changed = (self._position_infinite != inf_flag)
            self._target_fen = fen
            self._position_infinite = inf_flag
            self.board = chess.Board(fen)
            if force_restart or infinite_changed:
                self._force_restart = True
            self._wake_cond.notify_all()
        self._interrupt_active_analysis()

    def clear_position(self):
        """Clears the active target position so Stockfish stays idle without disabling is_active."""
        with self._lock:
            self._target_fen = None
            self.board = None
            self._position_infinite = False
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
            resolved_hash = resolve_engine_hash(hash_size) if hash_size is not None else None
            opts_changed = (self.threads != threads) or (resolved_hash is not None and self.hash_size != resolved_hash)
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
            if resolved_hash is not None:
                self.hash_size = resolved_hash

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
                    config["Hash"] = clamp_engine_hash_to_available_ram(hash_val)

                if config:
                    eng.configure(config)
                with self._lock:
                    self._applied_threads = threads_val
                    self._applied_hash = hash_val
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
        current_position_infinite = None
        current_threads = None
        current_hash_size = None
        info_flags = chess.engine.INFO_BASIC | chess.engine.INFO_SCORE | chess.engine.INFO_PV
        
        while self.running:
            if self.is_active and self.board:
                # Check if we need to start a new analysis BEFORE lazily spawning Stockfish
                with self._lock:
                    settings_changed = (
                        (self.multipv != current_multipv)
                        or (self.target_depth != current_depth)
                        or (self.use_depth_limit != current_use_depth_limit)
                        or (self._position_infinite != current_position_infinite)
                        or (self.threads != current_threads)
                        or (self.hash_size != current_hash_size)
                        or self._config_dirty
                    )
                    position_changed = (self._target_fen != current_board_fen)
                    force_restart = self._force_restart
                    needs_search = position_changed or settings_changed or force_restart
                    if needs_search:
                        self._idle_since = None
                        self._force_restart = False
                    target_fen = self._target_fen
                    target_multipv = self.multipv
                    target_depth = self.target_depth
                    target_use_depth_limit = self.use_depth_limit
                    target_position_infinite = self._position_infinite
                    target_threads = self.threads
                    target_hash = self.hash_size
                    config_dirty = self._config_dirty
                    board_snapshot = self.board.copy() if self.board else None
                
                if needs_search:
                    # LAZY START: Only start the process when a search is actually needed
                    if not self.engine:
                        self.start_engine()
                    
                    if not self.engine: # Failed to start
                        with self._lock:
                            self._wake_cond.wait(timeout=1.0)
                        continue

                    if config_dirty or (
                        self._applied_threads is not None
                        and (target_threads != self._applied_threads or target_hash != self._applied_hash)
                    ):
                        try:
                            cfg = {}
                            opts = getattr(self.engine, "options", None)
                            if opts is not None:
                                if "Threads" in opts:
                                    cfg["Threads"] = target_threads
                                if "Hash" in opts:
                                    cfg["Hash"] = clamp_engine_hash_to_available_ram(target_hash)
                            if cfg:
                                self.engine.configure(cfg)
                            with self._lock:
                                self._applied_threads = target_threads
                                self._applied_hash = target_hash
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
                    current_position_infinite = target_position_infinite
                    current_threads = target_threads
                    current_hash_size = target_hash
                    effective_use_depth_limit = target_use_depth_limit and not target_position_infinite
                    self._effective_use_depth_limit = effective_use_depth_limit
                    self._last_snapshot_depth = 0
                    self.lines_cache = {}
                    self.current_iter_depth = 0
                    self.current_iter_lines = {}
                    self._pending_depth_lines = {}
                    self.completed_lines = {}
                    self._completed_depth = 0
                    self._last_emitted_depth = 0
                    self._force_first_emit = True
                    self._last_emit_time.restart()
                    self._throttle_timer.restart()
                    
                    limit = chess.engine.Limit(depth=target_depth) if effective_use_depth_limit else None
                    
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

                    # Smart ucinewgame decision: keep warm TT on nearby moves, reset on jumps or >=24 searches
                    with self._lock:
                        should_reset = self._force_new_game or self._should_reset_game(
                            self._last_analyzed_board,
                            board_snapshot,
                            self._searches_since_reset,
                            self._last_hashfull,
                            self._max_searches_before_reset,
                        )
                        if should_reset:
                            self._game_token = object()
                            self._searches_since_reset = 0
                            self._force_new_game = False
                            self._last_hashfull = 0
                        game_token = self._game_token
                    
                    try:
                        with self._lock:
                            self._is_analyzing = True
                        with self.engine.analysis(
                            board_snapshot,
                            limit,
                            multipv=actual_multipv,
                            info=info_flags,
                            game=game_token,
                        ) as analysis:
                            with self._lock:
                                self._active_analysis = analysis
                                if (
                                    not self.running
                                    or not self.is_active
                                    or self._target_fen != current_board_fen
                                    or self._force_restart
                                    or self.multipv != current_multipv
                                    or self.target_depth != current_depth
                                    or self.use_depth_limit != current_use_depth_limit
                                    or self._position_infinite != current_position_infinite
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
                                if self._target_fen != current_board_fen or self._force_restart:
                                    break
                                if (
                                    self.multipv != current_multipv
                                    or self.target_depth != current_depth
                                    or self.use_depth_limit != current_use_depth_limit
                                    or self._position_infinite != current_position_infinite
                                    or self.threads != current_threads
                                    or self.hash_size != current_hash_size
                                    or self._config_dirty
                                ):
                                    break
                                
                                # Process the info packet directly
                                self.process_info(info, board_snapshot, actual_multipv=actual_multipv)

                        with self._lock:
                            self._searches_since_reset += 1
                            self._last_analyzed_board = board_snapshot

                        # Emit final cache snapshot for any completed depth >= 16 (even if aborted)
                        if (
                            self._completed_depth >= 16
                            and self._completed_depth > self._last_snapshot_depth
                            and self.completed_lines
                        ):
                            snapshot_lines = [
                                self.completed_lines[k].copy()
                                for k in sorted(self.completed_lines.keys())
                                if k <= actual_multipv and self.completed_lines[k].get("pv")
                            ]
                            if snapshot_lines:
                                self._last_snapshot_depth = self._completed_depth
                                self.cache_snapshot_signal.emit(current_board_fen, self._completed_depth, snapshot_lines)
                                
                        # One final flush to ensure the UI gets the very last evaluation
                        if self._target_fen == current_board_fen and self.is_active and not self._force_restart:
                            if self.completed_lines:
                                self.lines_cache.update(self.completed_lines)
                            if self._completed_depth > self._last_emitted_depth or self._last_emitted_depth == 0:
                                self._emit_current_cache(board_snapshot)
                                if self._completed_depth > self._last_emitted_depth:
                                    self._last_emitted_depth = self._completed_depth

                        # If analysis reached target_depth without being aborted by moves or settings changes:
                        if (self._target_fen == current_board_fen and 
                            not self._force_restart and
                            self.running and self.is_active and 
                            self.multipv == current_multipv and 
                            self.target_depth == current_depth and
                            self.use_depth_limit == current_use_depth_limit and
                            self._position_infinite == current_position_infinite and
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
                        
                    except Exception as e:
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
                            self._is_analyzing = False
                else:
                    # Active, already finished target_depth on current_board_fen and sitting idle.
                    # Release Hash RAM after foreground/background idle grace period without clearing
                    # current_board_fen so we do not re-analyze the already-finished position.
                    should_release = False
                    if self.engine is not None:
                        with self._lock:
                            now = time.monotonic()
                            if self._idle_since is None:
                                self._idle_since = now
                            idle_limit = self._get_idle_timeout_seconds()
                            should_release = (now - self._idle_since) >= idle_limit
                    if should_release:
                        self._close_engine_process()
                        with self._lock:
                            self._idle_since = None

                    with self._lock:
                        if (
                            self.running
                            and self.is_active
                            and self._target_fen == current_board_fen
                            and not self._force_restart
                            and self.multipv == current_multipv
                            and self.target_depth == current_depth
                            and self.use_depth_limit == current_use_depth_limit
                            and self._position_infinite == current_position_infinite
                            and self.threads == current_threads
                            and self.hash_size == current_hash_size
                            and not self._config_dirty
                            and not (self.engine is not None and self._is_background and self._release_when_idle)
                        ):
                            self._wake_cond.wait(timeout=0.2)
            else:
                current_board_fen = None 
                # Keep warm briefly across quick Stop/Start toggles; release RAM faster in background.
                should_release = False
                if self.engine is not None:
                    with self._lock:
                        now = time.monotonic()
                        if self._idle_since is None:
                            self._idle_since = now
                        idle_limit = self._get_idle_timeout_seconds()
                        should_release = (now - self._idle_since) >= idle_limit
                if should_release:
                    self._close_engine_process()
                    with self._lock:
                        self._idle_since = None
                    current_multipv = None
                    current_depth = None
                    current_use_depth_limit = None
                    current_threads = None
                    current_hash_size = None
                with self._lock:
                    if (
                        self.running
                        and not (self.is_active and self.board)
                        and not (self.engine is not None and self._is_background and self._release_when_idle)
                    ):
                        self._wake_cond.wait(timeout=0.5)
                
        self.stop_engine()

    def process_info(self, info, board, actual_multipv=None):
        if actual_multipv is None:
            actual_multipv = self.multipv

        hashfull = info.get("hashfull")
        if isinstance(hashfull, int):
            self._last_hashfull = hashfull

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

            if depth > self._completed_depth:
                bucket = self._pending_depth_lines.setdefault(depth, {})
                bucket[idx] = info_snap
                # When all active MultiPV lines have reached this depth iteration:
                if len(bucket) >= actual_multipv:
                    self.completed_lines = dict(bucket)
                    self._completed_depth = depth
                    self._pending_depth_lines = {
                        d: b for d, b in self._pending_depth_lines.items() if d > depth
                    }
                    if (
                        not self._effective_use_depth_limit
                        and depth >= 20
                        and depth > self._last_snapshot_depth
                    ):
                        snapshot_lines = [
                            self.completed_lines[k].copy()
                            for k in sorted(self.completed_lines.keys())
                            if k <= actual_multipv and self.completed_lines[k].get("pv")
                        ]
                        if snapshot_lines:
                            self._last_snapshot_depth = depth
                            self.cache_snapshot_signal.emit(board.fen(), depth, snapshot_lines)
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
