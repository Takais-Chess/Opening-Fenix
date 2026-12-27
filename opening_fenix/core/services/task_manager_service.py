import uuid
import time
import collections
import threading
from enum import Enum
from typing import Optional, List, Dict, Any, Tuple, Callable

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from opening_fenix.core.logger import logger
from opening_fenix.core.translation import tr_ui


class JobStatus(Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


class JobType(Enum):
    LICHESS = "lichess"
    ENGINE_SCAN = "engine_scan"
    COMBINED = "combined"
    BATCH_MAINTENANCE = "batch_maintenance"


class BackgroundJob:
    """Base class for all background tasks executed by BackgroundTaskManager."""

    def __init__(self, title: str, repo_name: str, job_type: JobType, details: Optional[Dict[str, Any]] = None):
        self.job_id: str = str(uuid.uuid4())
        self.title: str = title
        self.repo_name: str = repo_name
        self.job_type: JobType = job_type
        self.status: JobStatus = JobStatus.QUEUED
        self.progress: int = 0
        self.status_message: str = tr_ui("task_center.job_queued", "In Warteschlange...")
        self.details: Dict[str, Any] = details or {}
        self.created_at: float = time.time()
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.error_message: Optional[str] = None
        self._is_canceled: bool = False

    def cancel(self):
        self._is_canceled = True

    def is_canceled(self) -> bool:
        return self._is_canceled

    def execute(self, progress_cb: Callable[[int], None], status_cb: Callable[[str], None]) -> Tuple[bool, str]:
        raise NotImplementedError


class LichessJob(BackgroundJob):
    def __init__(self, repo_name: str, elo_category: str, reuse_other_courses: bool = True,
                 max_data_age_days: Optional[int] = 180, todo_item_id: Optional[str] = None):
        super().__init__(
            title=tr_ui("task_center.job_title_lichess", "Lichess-Import: {repo}", repo=repo_name),
            repo_name=repo_name,
            job_type=JobType.LICHESS,
            details={
                "elo_category": elo_category,
                "reuse_other_courses": reuse_other_courses,
                "max_data_age_days": max_data_age_days,
                "todo_item_id": todo_item_id,
            }
        )
        self.elo_category = elo_category
        self.reuse_other_courses = reuse_other_courses
        self.max_data_age_days = max_data_age_days
        self.todo_item_id = todo_item_id
        self.lichess_pct: int = 0
        self.lichess_status: str = ""

    def execute(self, progress_cb: Callable[[int], None], status_cb: Callable[[str], None]) -> Tuple[bool, str]:
        from opening_fenix.core.services.lichess_service import run_lichess_import_and_calculate_scores
        tm = get_task_manager()
        last_emit = [0.0]

        def on_prog(pct, *args):
            if self.is_canceled():
                return
            p = max(0, min(100, int(pct)))
            self.lichess_pct = p
            if len(args) >= 2 and isinstance(args[0], int) and isinstance(args[1], int):
                st = tr_ui("task_center.job_positions_fmt", "{cur}/{tot} Stellungen", cur=args[0], tot=args[1])
                self.lichess_status = st
            elif len(args) == 1 and isinstance(args[0], str):
                self.lichess_status = args[0]

            now = time.monotonic()
            if p >= 100 or p == 0 or (now - last_emit[0]) >= 0.15:
                last_emit[0] = now
                progress_cb(p)
                if args:
                    status_cb(self.lichess_status)
                tm.sub_progress.emit(self, "lichess", self.lichess_pct, self.lichess_status)

        return run_lichess_import_and_calculate_scores(
            repo_name=self.repo_name,
            elo_category=self.elo_category,
            progress_callback=on_prog,
            check_cancel=self.is_canceled,
            reuse_other_courses=self.reuse_other_courses,
            max_data_age_days=self.max_data_age_days
        )


class EngineScanJob(BackgroundJob):
    def __init__(self, repo_name: str, depth: int, threads: int, engine_path: str, reuse_other_courses: bool = True):
        super().__init__(
            title=tr_ui("task_center.job_title_engine", "Engine-Scan (T{depth}): {repo}", depth=depth, repo=repo_name),
            repo_name=repo_name,
            job_type=JobType.ENGINE_SCAN,
            details={"depth": depth, "threads": threads, "engine_path": engine_path, "reuse_other_courses": reuse_other_courses}
        )
        self.depth = depth
        self.threads = threads
        self.engine_path = engine_path
        self.reuse_other_courses = reuse_other_courses
        self.engine_pct: int = 0
        self.engine_status: str = ""

    def execute(self, progress_cb: Callable[[int], None], status_cb: Callable[[str], None]) -> Tuple[bool, str]:
        from opening_fenix.core.services.analysis_service import run_db_analysis
        tm = get_task_manager()
        last_emit = [0.0]

        def on_prog(pct, *args):
            if self.is_canceled():
                return
            p = max(0, min(100, int(pct)))
            self.engine_pct = p
            if len(args) >= 2 and isinstance(args[0], int) and isinstance(args[1], int):
                self.engine_status = tr_ui("task_center.job_positions_fmt", "{cur}/{tot} Stellungen", cur=args[0], tot=args[1])
            elif len(args) == 1 and isinstance(args[0], str):
                self.engine_status = args[0]

            now = time.monotonic()
            if p >= 100 or p == 0 or (now - last_emit[0]) >= 0.15:
                last_emit[0] = now
                progress_cb(p)
                if args:
                    status_cb(self.engine_status)
                tm.sub_progress.emit(self, "engine", self.engine_pct, self.engine_status)

        def on_st(st: str):
            if self.is_canceled():
                return
            self.engine_status = str(st)
            now = time.monotonic()
            if (now - last_emit[0]) >= 0.15:
                last_emit[0] = now
                status_cb(self.engine_status)
                tm.sub_progress.emit(self, "engine", self.engine_pct, self.engine_status)

        return run_db_analysis(
            repo_name=self.repo_name,
            engine_path=self.engine_path,
            depth=self.depth,
            threads=self.threads,
            progress_callback=on_prog,
            check_cancel=self.is_canceled,
            reuse_other_courses=self.reuse_other_courses,
            status_callback=on_st
        )


class CombinedSyncJob(BackgroundJob):
    def __init__(self, repo_name: str, elo_category: str, depth: int, threads: int, engine_path: str,
                 reuse_other_courses: bool = True, max_data_age_days: Optional[int] = 180):
        super().__init__(
            title=tr_ui("task_center.job_title_combined", "Vollständiger Sync: {repo}", repo=repo_name),
            repo_name=repo_name,
            job_type=JobType.COMBINED,
            details={
                "elo_category": elo_category, "depth": depth, "threads": threads,
                "engine_path": engine_path, "reuse_other_courses": reuse_other_courses,
                "max_data_age_days": max_data_age_days
            }
        )
        self.elo_category = elo_category
        self.depth = depth
        self.threads = threads
        self.engine_path = engine_path
        self.reuse_other_courses = reuse_other_courses
        self.max_data_age_days = max_data_age_days
        self.lichess_pct: int = 0
        self.lichess_status: str = ""
        self.engine_pct: int = 0
        self.engine_status: str = ""

    def execute(self, progress_cb: Callable[[int], None], status_cb: Callable[[str], None]) -> Tuple[bool, str]:
        import threading
        from opening_fenix.core.services.analysis_service import run_db_analysis
        from opening_fenix.core.services.lichess_service import run_lichess_import_and_calculate_scores
        tm = get_task_manager()

        lich_prog = [0]
        eng_prog = [0]
        lich_status = [tr_ui("task_center.job_started", "Gestartet...")]
        eng_status = [tr_ui("task_center.job_started", "Gestartet...")]
        results = {}
        lock = threading.Lock()
        last_emit = {"lichess": 0.0, "engine": 0.0, None: 0.0}

        def update_combined(stream_key: Optional[str] = None, force: bool = False):
            with lock:
                self.lichess_pct = lich_prog[0]
                self.lichess_status = lich_status[0]
                self.engine_pct = eng_prog[0]
                self.engine_status = eng_status[0]
                avg_pct = int((lich_prog[0] + eng_prog[0]) / 2)
                l_pct, l_st = lich_prog[0], lich_status[0]
                e_pct, e_st = eng_prog[0], eng_status[0]
                now = time.monotonic()
                if not force and stream_key is not None and (now - last_emit.get(stream_key, 0.0)) < 0.15:
                    return
                last_emit[stream_key] = now
            progress_cb(avg_pct)
            status_cb(f"🌐 Lichess {l_pct}% ({l_st})  |  🤖 Engine {e_pct}% ({e_st})")
            if stream_key in ("lichess", None):
                tm.sub_progress.emit(self, "lichess", l_pct, l_st)
            if stream_key in ("engine", None):
                tm.sub_progress.emit(self, "engine", e_pct, e_st)

        def run_lich():
            def on_lich_prog(pct, *args):
                if self.is_canceled():
                    return
                with lock:
                    p = max(0, min(100, pct))
                    lich_prog[0] = p
                    if args and isinstance(args[0], (str, int)):
                        if len(args) >= 2 and isinstance(args[0], int) and isinstance(args[1], int):
                            lich_status[0] = tr_ui("task_center.job_positions_fmt", "{cur}/{tot} Stellungen", cur=args[0], tot=args[1])
                        else:
                            lich_status[0] = str(args[0])
                update_combined("lichess", force=(p >= 100 or p == 0))

            try:
                succ, msg = run_lichess_import_and_calculate_scores(
                    repo_name=self.repo_name,
                    elo_category=self.elo_category,
                    progress_callback=on_lich_prog,
                    check_cancel=self.is_canceled,
                    reuse_other_courses=self.reuse_other_courses,
                    max_data_age_days=self.max_data_age_days
                )
            except Exception as e:
                succ, msg = False, str(e)

            with lock:
                results['lichess'] = (succ, msg)
                if succ:
                    lich_prog[0] = 100
                    lich_status[0] = tr_ui("task_center.indicator_finished", "Fertig!")
            update_combined("lichess", force=True)

        def run_eng():
            def on_eng_prog(pct, *args):
                if self.is_canceled():
                    return
                with lock:
                    p = max(0, min(100, pct))
                    eng_prog[0] = p
                    if args and isinstance(args[0], (str, int)):
                        if len(args) >= 2 and isinstance(args[0], int) and isinstance(args[1], int):
                            eng_status[0] = tr_ui("task_center.job_positions_fmt", "{cur}/{tot} Stellungen", cur=args[0], tot=args[1])
                        else:
                            eng_status[0] = str(args[0])
                update_combined("engine", force=(p >= 100 or p == 0))

            def on_eng_st(st):
                if self.is_canceled():
                    return
                with lock:
                    eng_status[0] = str(st)
                update_combined("engine")

            try:
                succ, msg = run_db_analysis(
                    repo_name=self.repo_name,
                    engine_path=self.engine_path,
                    depth=self.depth,
                    threads=self.threads,
                    progress_callback=on_eng_prog,
                    check_cancel=self.is_canceled,
                    reuse_other_courses=self.reuse_other_courses,
                    status_callback=on_eng_st
                )
            except Exception as e:
                succ, msg = False, str(e)

            with lock:
                results['engine'] = (succ, msg)
                if succ:
                    eng_prog[0] = 100
                    eng_status[0] = tr_ui("task_center.indicator_finished", "Fertig!")
            update_combined("engine", force=True)

        update_combined()
        t_lich = threading.Thread(target=run_lich, name=f"Parallel-Lichess-{self.repo_name}", daemon=True)
        t_eng = threading.Thread(target=run_eng, name=f"Parallel-Engine-{self.repo_name}", daemon=True)

        t_lich.start()
        t_eng.start()

        # Always wait for both child threads to finish cleanly (including on cancel)
        # so no background thread continues writing to SQLite or running Stockfish
        # after CombinedSyncJob.execute() returns.
        while t_lich.is_alive() or t_eng.is_alive():
            t_lich.join(timeout=0.1)
            t_eng.join(timeout=0.1)

        if self.is_canceled():
            return False, tr_ui("task_center.job_canceled", "Vom Benutzer abgebrochen.")

        l_succ, l_msg = results.get('lichess', (False, "Lichess-Import unvollständig"))
        e_succ, e_msg = results.get('engine', (False, "Engine-Scan unvollständig"))

        if l_succ and e_succ:
            progress_cb(100)
            return True, f"Paralleles Update für '{self.repo_name}' erfolgreich abgeschlossen."
        elif not l_succ and not e_succ:
            return False, f"Fehler bei beiden Aufgaben: Lichess ({l_msg}), Engine ({e_msg})"
        elif not l_succ:
            return False, f"Engine fertig, aber Lichess-Fehler: {l_msg}"
        else:
            return False, f"Lichess fertig, aber Engine-Fehler: {e_msg}"


class BatchMaintenanceJob(BackgroundJob):
    def __init__(self, repo_configs: List[Dict[str, Any]], tasks: Any, engine_settings: Optional[Dict[str, Any]] = None):
        super().__init__(
            title=tr_ui("task_center.job_title_batch", "Wartungs-Batch ({count} Repertoires)", count=len(repo_configs)),
            repo_name="Multi",
            job_type=JobType.BATCH_MAINTENANCE,
            details={"repo_count": len(repo_configs), "tasks": tasks, "engine_settings": engine_settings}
        )
        self.repo_configs = repo_configs
        self.tasks = tasks
        self.engine_settings = engine_settings or {}

        if isinstance(self.tasks, (list, tuple, set)):
            self.tasks_dict = {t: True for t in self.tasks}
        elif isinstance(self.tasks, dict):
            self.tasks_dict = dict(self.tasks)
        else:
            self.tasks_dict = {}

        self.active_tasks = [t for t in ['cleanup', 'lichess', 'stats', 'engine', 'transpositions'] if self.tasks_dict.get(t)]
        self.completed_tasks: Dict[str, set] = {cfg['name']: set() for cfg in self.repo_configs}
        self.repo_task_status: Dict[str, Dict[str, Tuple[int, str]]] = {
            cfg['name']: {t: (0, "Wartend") for t in self.active_tasks}
            for cfg in self.repo_configs
        }
        self.completed_repos_count: int = 0
        self.last_completed_repo: str = ""
        self.lichess_pct: int = 0
        self.lichess_status: str = ""
        self.engine_pct: int = 0
        self.engine_status: str = ""

    def execute(self, progress_cb: Callable[[int], None], status_cb: Callable[[str], None]) -> Tuple[bool, str]:
        from opening_fenix.core.services.maintenance_service import run_group_maintenance
        tm = get_task_manager()
        total_repos = max(1, len(self.repo_configs))
        num_tasks = max(1, len(self.active_tasks))
        total_units = total_repos * num_tasks
        lock = threading.Lock()

        def _recalc_overall_pct() -> int:
            total_sum = 0
            for r_name, t_map in self.repo_task_status.items():
                for t_key in self.active_tasks:
                    p_val, _ = t_map.get(t_key, (0, ""))
                    total_sum += max(0, min(100, p_val))
            return int(total_sum / max(1, total_units))

        def on_overall_prog(cur, tot, last_name):
            with lock:
                self.completed_repos_count = cur
                self.last_completed_repo = last_name
                overall_pct = max(self.progress, int((cur / max(1, tot)) * 100), _recalc_overall_pct())
                self.progress = overall_pct
            progress_cb(overall_pct)
            status_cb(f"Gesamtfortschritt ({cur}/{tot}): {last_name} ✓")
            tm.batch_overall_progress.emit(self, cur, tot, last_name)

        last_repo_emit: Dict[Tuple[str, str], float] = {}

        def on_repo_status(name, t_type, p, st):
            p_clamped = max(0, min(100, int(p)))
            should_emit = False
            with lock:
                if name in self.repo_task_status:
                    self.repo_task_status[name][t_type] = (p_clamped, str(st))
                if p_clamped >= 100 and t_type in self.active_tasks and name in self.completed_tasks:
                    self.completed_tasks[name].add(t_type)
                overall_pct = max(self.progress, _recalc_overall_pct())
                self.progress = overall_pct
                if t_type == "lichess":
                    self.lichess_pct = p_clamped
                    self.lichess_status = f"{name}: {st}"
                elif t_type in ("engine", "transpositions"):
                    self.engine_pct = p_clamped
                    self.engine_status = f"{name}: {st}"
                now = time.monotonic()
                t_key = (name, t_type)
                if p_clamped >= 100 or p_clamped == 0 or (now - last_repo_emit.get(t_key, 0.0)) >= 0.15:
                    last_repo_emit[t_key] = now
                    should_emit = True
            if not should_emit:
                return
            progress_cb(overall_pct)
            status_cb(f"[{name}] {t_type} ({p_clamped}%): {st}")
            tm.batch_repo_status.emit(self, name, t_type, p_clamped, str(st))
            if t_type == "lichess":
                tm.sub_progress.emit(self, "lichess", p_clamped, f"{name}: {st}")
            elif t_type in ("engine", "transpositions"):
                tm.sub_progress.emit(self, "engine", p_clamped, f"{name}: {st}")

        # Ensure engine_settings has 'path' if 'engine_path' was provided
        eng_settings = dict(self.engine_settings)
        if 'engine_path' in eng_settings and 'path' not in eng_settings:
            eng_settings['path'] = eng_settings['engine_path']

        return run_group_maintenance(
            repo_configs=self.repo_configs,
            tasks=self.tasks_dict,
            engine_settings=eng_settings,
            overall_progress_callback=on_overall_prog,
            repo_status_callback=on_repo_status,
            check_cancel=self.is_canceled
        )


class _WorkerThread(QThread):
    def __init__(self, manager: "BackgroundTaskManager"):
        super().__init__()
        self.manager = manager

    def run(self):
        while True:
            job = self.manager._get_next_job_or_finish()
            if not job:
                break

            self.manager._set_current_job(job)
            job.status = JobStatus.RUNNING
            job.started_at = time.time()
            job.status_message = tr_ui("task_center.job_started", "Gestartet...")
            self.manager.task_started.emit(job)

            def on_progress(pct: int):
                if job.is_canceled():
                    return
                job.progress = max(0, min(100, pct))
                self.manager.task_progress.emit(job, job.progress, job.status_message)

            def on_status(text: str):
                if job.is_canceled():
                    return
                job.status_message = text
                self.manager.task_progress.emit(job, job.progress, job.status_message)

            try:
                success, message = job.execute(on_progress, on_status)
                if job.is_canceled():
                    job.status = JobStatus.CANCELED
                    job.status_message = message if message and ("abgebrochen" in message.lower() or "cancel" in message.lower()) else tr_ui("task_center.job_canceled", "Vom Benutzer abgebrochen.")
                    success = False
                elif success:
                    job.status = JobStatus.COMPLETED
                    job.status_message = message or tr_ui("task_center.job_completed", "Erfolgreich abgeschlossen.")
                    job.progress = 100
                else:
                    job.status = JobStatus.FAILED
                    job.status_message = message or tr_ui("task_center.job_failed", "Fehlgeschlagen.")
                    job.error_message = message
            except Exception as e:
                logger.error(f"Error executing background task {job.title}: {e}", exc_info=True)
                job.status = JobStatus.FAILED
                job.status_message = str(e)
                job.error_message = str(e)
                success = False
                message = str(e)

            job.finished_at = time.time()
            self.manager._finish_current_job(job, success, message)


class BackgroundTaskManager(QObject):
    """
    Central, thread-safe background task queue and manager.
    Decoupled from dialog windows so that tasks continue running regardless
    of window closures or repertoire switching.
    """
    task_enqueued = pyqtSignal(object)
    task_started = pyqtSignal(object)
    task_canceling = pyqtSignal(object)
    task_progress = pyqtSignal(object, int, str)
    sub_progress = pyqtSignal(object, str, int, str)
    batch_repo_status = pyqtSignal(object, str, str, int, str)
    batch_overall_progress = pyqtSignal(object, int, int, str)
    task_finished = pyqtSignal(object, bool, str)
    queue_updated = pyqtSignal()
    all_completed = pyqtSignal()
    todo_list_updated = pyqtSignal()

    _instance = None
    _init_lock = threading.RLock()

    @classmethod
    def get_instance(cls) -> "BackgroundTaskManager":
        with cls._init_lock:
            need_new = cls._instance is None
            if not need_new:
                try:
                    from PyQt6 import sip
                    if sip.isdeleted(cls._instance):
                        need_new = True
                except Exception:
                    pass
            if need_new:
                cls._instance = BackgroundTaskManager()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._init_lock:
            cls._instance = None

    def __init__(self):
        super().__init__()
        self._queue: collections.deque[BackgroundJob] = collections.deque()
        self._history: List[BackgroundJob] = []
        self._current_job: Optional[BackgroundJob] = None
        self._worker: Optional[_WorkerThread] = None
        self._retired_workers: set = set()
        self._lock = threading.RLock()

    def enqueue(self, job: BackgroundJob) -> None:
        """Adds a job to the queue and starts the worker if idle."""
        with self._lock:
            self._queue.append(job)
            logger.info(f"[TaskManager] Enqueued job: {job.title} (ID: {job.job_id})")
            self._ensure_worker_running()
        self.task_enqueued.emit(job)
        self.queue_updated.emit()

    def cancel_current(self) -> None:
        """Requests cancellation of the currently executing job."""
        job_to_emit = None
        with self._lock:
            if self._current_job and self._current_job.status == JobStatus.RUNNING:
                if not self._current_job.is_canceled():
                    logger.info(f"[TaskManager] Canceling current job: {self._current_job.title}")
                    self._current_job.cancel()
                    job_to_emit = self._current_job
        if job_to_emit is not None:
            self.task_canceling.emit(job_to_emit)

    def cancel_task(self, job_id: str) -> None:
        """Cancels a specific job by ID (either current or in queue)."""
        should_emit = False
        cancel_current = False
        with self._lock:
            if self._current_job and self._current_job.job_id == job_id:
                cancel_current = True
            else:
                # Remove from queue if pending
                new_queue = collections.deque()
                for j in self._queue:
                    if j.job_id == job_id:
                        j.status = JobStatus.CANCELED
                        j.status_message = "Aus Warteschlange entfernt."
                        self._history.append(j)
                    else:
                        new_queue.append(j)
                if len(self._history) > 100:
                    del self._history[:-100]
                self._queue = new_queue
                should_emit = True
        if cancel_current:
            self.cancel_current()
            return
        if should_emit:
            self.queue_updated.emit()

    def notify_todo_list_updated(self) -> None:
        """Emits todo_list_updated so open UI views refresh from persisted To-Do storage."""
        self.todo_list_updated.emit()

    def cancel_pending_todo_jobs(self) -> int:
        """Removes queued jobs originated from the To-Do list without deleting persisted To-Do items."""
        removed = 0
        with self._lock:
            new_queue = collections.deque()
            for j in self._queue:
                if getattr(j, "todo_item_id", None) is not None:
                    j.status = JobStatus.CANCELED
                    j.status_message = "Aus Warteschlange entfernt."
                    self._history.append(j)
                    removed += 1
                else:
                    new_queue.append(j)
            if removed > 0:
                if len(self._history) > 100:
                    del self._history[:-100]
                self._queue = new_queue
        if removed > 0:
            self.queue_updated.emit()
        return removed

    def shutdown(self, timeout_ms: int = 3000) -> None:
        """Clears pending queue, cancels active job, and waits briefly for workers to finish cleanly."""
        self.clear_queue()
        self.cancel_current()
        with self._lock:
            workers = list(self._retired_workers)
            if self._worker is not None and self._worker not in workers:
                workers.append(self._worker)
        deadline = time.monotonic() + (max(0, timeout_ms) / 1000.0)
        for w in workers:
            try:
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                if w is not None and w.isRunning() and remaining_ms > 0:
                    w.wait(remaining_ms)
            except Exception:
                pass

    @classmethod
    def shutdown_if_initialized(cls, timeout_ms: int = 3000) -> None:
        """Shuts down the singleton manager only if it was already instantiated."""
        with cls._init_lock:
            inst = cls._instance
        if inst is None:
            return
        try:
            from PyQt6 import sip
            if sip.isdeleted(inst):
                return
        except Exception:
            pass
        inst.shutdown(timeout_ms=timeout_ms)

    def clear_queue(self) -> None:
        """Clears all pending jobs in the queue."""
        with self._lock:
            for j in self._queue:
                j.status = JobStatus.CANCELED
                j.status_message = "Aus Warteschlange entfernt."
                self._history.append(j)
            if len(self._history) > 100:
                del self._history[:-100]
            self._queue.clear()
        self.queue_updated.emit()

    def is_running(self) -> bool:
        with self._lock:
            return self._current_job is not None or len(self._queue) > 0

    def get_current_job(self) -> Optional[BackgroundJob]:
        with self._lock:
            return self._current_job

    def get_queue(self) -> List[BackgroundJob]:
        with self._lock:
            return list(self._queue)

    def get_history(self) -> List[BackgroundJob]:
        with self._lock:
            return list(self._history)

    def _ensure_worker_running(self):
        if self._worker is None or not self._worker.isRunning():
            worker = _WorkerThread(self)
            self._retired_workers.add(worker)
            worker.finished.connect(lambda w=worker: self._retired_workers.discard(w))
            self._worker = worker
            self._worker.start(QThread.Priority.LowPriority)

    def _get_next_job_or_finish(self) -> Optional[BackgroundJob]:
        emit_all_completed = False
        with self._lock:
            if self._queue:
                return self._queue.popleft()
            self._worker = None
            if self._current_job is None:
                emit_all_completed = True
        if emit_all_completed:
            self.all_completed.emit()
        return None

    def _get_next_job(self) -> Optional[BackgroundJob]:
        with self._lock:
            if self._queue:
                return self._queue.popleft()
            return None

    def _set_current_job(self, job: Optional[BackgroundJob]):
        with self._lock:
            self._current_job = job
        self.queue_updated.emit()

    def _finish_current_job(self, job: BackgroundJob, success: bool, message: str):
        with self._lock:
            self._history.append(job)
            if len(self._history) > 100:
                del self._history[:-100]
            self._current_job = None
            logger.info(f"[TaskManager] Finished job: {job.title} | Success: {success} | Msg: {message}")

        try:
            if success and job.status == JobStatus.COMPLETED:
                from opening_fenix.core.services.lichess_todo_service import remove_completed_todo_for_job
                if job.job_type == JobType.LICHESS:
                    remove_completed_todo_for_job(
                        job.repo_name,
                        getattr(job, "elo_category", ""),
                        getattr(job, "todo_item_id", None),
                    )
                elif job.job_type == JobType.COMBINED:
                    remove_completed_todo_for_job(
                        job.repo_name,
                        getattr(job, "elo_category", ""),
                        None,
                    )
                elif job.job_type == JobType.BATCH_MAINTENANCE and getattr(job, "tasks_dict", {}).get("lichess"):
                    completed_map = getattr(job, "completed_tasks", {})
                    for cfg in getattr(job, "repo_configs", []):
                        r_name = cfg.get("name", "")
                        if r_name and "lichess" in completed_map.get(r_name, set()):
                            remove_completed_todo_for_job(
                                r_name,
                                cfg.get("elos") or cfg.get("elo") or "",
                                None,
                            )
            elif not success and job.status == JobStatus.FAILED and getattr(job, "todo_item_id", None):
                if "401" in (message or ""):
                    logger.warning("[TaskManager] Lichess 401 detected on To-Do job; pausing remaining auto-queued To-Do jobs for this session.")
                    self.cancel_pending_todo_jobs()
        except Exception as e:
            logger.debug(f"[TaskManager] Could not sync Lichess To-Do state after job finish: {e}")

        self.task_finished.emit(job, success, message)
        self.queue_updated.emit()


def get_task_manager() -> BackgroundTaskManager:
    """Helper to retrieve the global BackgroundTaskManager singleton."""
    return BackgroundTaskManager.get_instance()
