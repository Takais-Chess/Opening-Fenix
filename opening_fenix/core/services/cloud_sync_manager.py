import sys
import time
import threading
from typing import Optional, Dict, Any, Callable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, QThread

from opening_fenix.core.logger import logger
from opening_fenix.core.services.cloud_sync_service import (
    CloudSyncService,
    HEARTBEAT_INTERVAL_SECONDS,
    format_relative_time,
)
from opening_fenix.core.threads import CloudSyncThread

# If wall-clock jumps by more than heartbeat interval + this grace window, treat as wake from sleep
_WAKE_JUMP_GRACE_SECONDS = 45.0
# Default settle delay after wake so Google Drive / OneDrive finishes downloading before we check
DEFAULT_WAKE_SETTLE_MS = 12000


class CloudSyncManager(QObject):
    """
    Application-wide Qt coordinator for Cloud Sync:
    - Periodic session heartbeat (background daemon thread, never blocks GUI)
    - Detects cloud folder offline <-> online transitions and auto-syncs on reconnect
    - Debounced background push with max-wait cap so continuous training still uploads
    - Focus-loss / background flush & push (so forgotten open windows are already synced)
    - Sleep/wake awareness (disarm pushes on suspend; settle + read-only check on wake)
    - Session fencing (suspends automatic pushes if another device updated the cloud)
    - Publishes live status updates to top-bar status pills & Settings UI
    """

    sync_started = pyqtSignal(str)
    sync_progress = pyqtSignal(str, int, int)
    sync_finished = pyqtSignal(dict)
    status_changed = pyqtSignal(dict)
    conflicts_detected = pyqtSignal(list)
    remote_newer_detected = pyqtSignal(list)
    diverged_items_detected = pyqtSignal(list)
    _status_ready_signal = pyqtSignal(dict)
    _remote_check_ready_signal = pyqtSignal(dict)

    _instance: Optional["CloudSyncManager"] = None

    def __init__(self, parent=None):
        super().__init__(parent)
        self._status_ready_signal.connect(self.status_changed.emit)
        self._remote_check_ready_signal.connect(self._on_remote_check_result)
        self._worker: Optional[CloudSyncThread] = None
        self._pending_direction: Optional[str] = None
        self._pending_worker_scopes: Optional[set] = None
        self._pending_worker_full: bool = False
        self._debounced_scopes: Optional[set] = None
        self._debounced_full: bool = False
        self._was_offline: bool = CloudSyncService.is_offline()
        self._last_summary: Optional[Dict[str, Any]] = None
        self._last_errors: list = []

        # Session fencing & safety state
        self._session_id: Optional[str] = None
        self._baseline_generation: int = 0
        self._fenced: bool = False
        self._suspended: bool = False
        self._last_tick_wall: float = time.time()
        self._remote_check_running: bool = False
        self._dismissed_cloud_shas: Dict[str, str] = {}
        self._animation_guard: Optional[Callable[[], bool]] = None
        self._flush_hooks: list = []

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.timeout.connect(self._on_debounce_timeout)

        # Max-wait cap timer so continuous editing/training cannot starve uploads forever
        self._max_wait_timer = QTimer(self)
        self._max_wait_timer.setSingleShot(True)
        self._max_wait_timer.timeout.connect(self._on_debounce_timeout)

        # Wake settle timer (gives Google Drive / OneDrive time to finish downloading after wake)
        self._wake_settle_timer = QTimer(self)
        self._wake_settle_timer.setSingleShot(True)
        self._wake_settle_timer.timeout.connect(self._on_wake_settle_timeout)

        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.setInterval(HEARTBEAT_INTERVAL_SECONDS * 1000)
        self._heartbeat_timer.timeout.connect(self._on_heartbeat_tick)

    @classmethod
    def instance(cls) -> "CloudSyncManager":
        from PyQt6 import sip
        if cls._instance is None or sip.isdeleted(cls._instance):
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        from PyQt6 import sip
        if cls._instance is not None:
            if not sip.isdeleted(cls._instance):
                cls._instance.stop()
            cls._instance = None

    # ─── Session Fencing & Hooks ────────────────────────────────────────────

    def set_session_baseline(self, session_id: Optional[str] = None, generation: Optional[int] = None) -> None:
        """Records the session_id and manifest generation established at startup/sync."""
        if session_id is not None:
            self._session_id = session_id
        if generation is not None:
            self._baseline_generation = int(generation)
        elif CloudSyncService.is_enabled():
            try:
                self._baseline_generation = int(CloudSyncService.load_manifest().get("generation") or 0)
            except Exception:
                pass
        self._fenced = False

    def is_fenced(self) -> bool:
        return self._fenced

    def set_fenced(self, fenced: bool) -> None:
        if self._fenced != bool(fenced):
            self._fenced = bool(fenced)
            if self._fenced:
                self._debounce_timer.stop()
                self._max_wait_timer.stop()
                logger.warning("CloudSyncManager: Session fenced — automatic pushes paused until resolved.")
            self.refresh_status_async()

    def clear_dismissed_sha(self, key: str) -> None:
        self._dismissed_cloud_shas.pop(key, None)

    def dismiss_items(self, items: list) -> None:
        """Remembers items the user chose 'Later' on so we don't nag on the same cloud SHA."""
        for it in items or []:
            k = it.get("key")
            sha = it.get("cloud_sha")
            if k and sha:
                self._dismissed_cloud_shas[k] = sha

    def set_animation_guard(self, guard: Optional[Callable[[], bool]]) -> None:
        """Optional callback returning True while board animations are running."""
        self._animation_guard = guard

    def register_flush_hook(self, hook: Callable[[], None]) -> None:
        """Registers a callback that flushes pending local DB writes (e.g. trainer commits / creator save)."""
        if hook not in self._flush_hooks:
            self._flush_hooks.append(hook)

    def unregister_flush_hook(self, hook: Callable[[], None]) -> None:
        try:
            self._flush_hooks.remove(hook)
        except ValueError:
            pass

    def _run_flush_hooks(self) -> None:
        for hook in list(self._flush_hooks):
            try:
                hook()
            except Exception as e:
                logger.debug(f"CloudSyncManager flush hook error: {e}")

    # ─── Lifecycle ──────────────────────────────────────────────────────────

    def start_heartbeat(self) -> None:
        """Starts the periodic background heartbeat timer (skipped automatically under pytest)."""
        if "pytest" in sys.modules:
            return
        if not CloudSyncService.is_configured():
            self.refresh_status()
            return
        self._last_tick_wall = time.time()
        if not self._heartbeat_timer.isActive():
            self._heartbeat_timer.start()
        self.refresh_status()

    def stop(self) -> None:
        """Stops timers and waits briefly for any running background sync."""
        for t in (self._heartbeat_timer, self._debounce_timer, self._max_wait_timer, self._wake_settle_timer):
            if t.isActive():
                t.stop()
        self.wait_for_active_sync(1500)

    def wait_for_active_sync(self, timeout_ms: int = 2000) -> None:
        if self._worker is not None and self._worker.isRunning():
            try:
                self._worker.wait(timeout_ms)
            except Exception:
                pass

    def is_syncing(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    # ─── Debounced Background Push (with max-wait cap) ──────────────────────

    def schedule_background_push(
        self,
        delay_ms: int = 8000,
        scopes=None,
        max_wait_ms: Optional[int] = None,
    ) -> None:
        """
        Schedules a debounced background push (Local -> Cloud) after training/Creator writes.
        Repeated calls coalesce scopes. If `max_wait_ms` is set (or defaults for profiles/repertoires),
        continuous activity cannot starve uploads indefinitely.
        """
        if "pytest" in sys.modules:
            return
        if self._fenced or self._suspended:
            return
        if not CloudSyncService.is_configured():
            return
        if CloudSyncService.is_offline():
            self._was_offline = True
            self.refresh_status()
            return
        if scopes is None:
            self._debounced_full = True
            self._debounced_scopes = None
        elif not self._debounced_full:
            if self._debounced_scopes is None:
                self._debounced_scopes = set(scopes)
            else:
                self._debounced_scopes.update(scopes)
        self._debounce_timer.start(max(1000, int(delay_ms)))

        eff_max_wait = max_wait_ms
        if eff_max_wait is None:
            if scopes and set(scopes) == {"profiles"}:
                eff_max_wait = 120000
            elif scopes and set(scopes) == {"repertoires"}:
                eff_max_wait = 180000
        if eff_max_wait and eff_max_wait > delay_ms and not self._max_wait_timer.isActive():
            self._max_wait_timer.start(int(eff_max_wait))

    def _on_debounce_timeout(self) -> None:
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
        if self._max_wait_timer.isActive():
            self._max_wait_timer.stop()
        if self._fenced or self._suspended:
            return
        # Defer briefly if the chess board is mid-animation so frames stay smooth
        if self._animation_guard is not None:
            try:
                if self._animation_guard():
                    self._debounce_timer.start(500)
                    return
            except Exception:
                pass
        scopes_to_run = None if self._debounced_full else self._debounced_scopes
        self._debounced_scopes = None
        self._debounced_full = False
        if CloudSyncService.is_enabled():
            self.trigger_sync(direction="push", scopes=scopes_to_run)
        else:
            self.refresh_status()

    # ─── Background / Focus-Loss / Sleep / Wake Handlers ────────────────────

    def on_app_deactivated(self) -> None:
        """Called when the app loses focus (Alt-Tab / minimize): flush local DBs and push soon."""
        if "pytest" in sys.modules:
            return
        if self._suspended or self._fenced:
            return
        self._run_flush_hooks()
        if not CloudSyncService.is_configured():
            return
        if CloudSyncService.is_offline():
            self._was_offline = True
            return
        # Only fast-push if we already have pending changes scheduled
        if self._debounce_timer.isActive() or self._debounced_scopes or self._debounced_full:
            self._debounce_timer.start(2000)

    def on_app_activated(self) -> None:
        """Called when the app regains focus: check read-only whether cloud changed meanwhile."""
        if "pytest" in sys.modules:
            return
        if self._suspended or self._wake_settle_timer.isActive():
            return
        if CloudSyncService.is_enabled():
            self.check_remote_changes_async()

    def on_system_suspend(self) -> None:
        """Called on Windows PBT_APMSUSPEND (lid close / sleep): flush locally and disarm pushes."""
        logger.info("CloudSyncManager: System suspending — flushing local DBs and disarming push timers.")
        self._suspended = True
        self._debounce_timer.stop()
        self._max_wait_timer.stop()
        self._wake_settle_timer.stop()
        self._run_flush_hooks()

    def on_system_resume(self, settle_ms: int = DEFAULT_WAKE_SETTLE_MS) -> None:
        """Called on wake from sleep: wait for cloud client to download before checking read-only."""
        logger.info(
            f"CloudSyncManager: System resumed — waiting {settle_ms}ms for cloud client before read-only check."
        )
        self._suspended = False
        self._debounce_timer.stop()
        self._max_wait_timer.stop()
        self._last_tick_wall = time.time()
        self._wake_settle_timer.start(max(1000, int(settle_ms)))

    def _on_wake_settle_timeout(self) -> None:
        if CloudSyncService.is_enabled():
            self.check_remote_changes_async(force_notify=True)
        else:
            self._was_offline = CloudSyncService.is_offline()
            self.refresh_status_async()

    # ─── Read-Only Remote Change Check ──────────────────────────────────────

    def check_remote_changes_async(self, force_notify: bool = False) -> None:
        """Checks the cloud manifest read-only in a daemon thread; never writes anything."""
        if self._remote_check_running or not CloudSyncService.is_enabled():
            return
        self._remote_check_running = True

        def _bg_check():
            res: Dict[str, Any] = {"remote_newer": [], "diverged": [], "force_notify": force_notify}
            try:
                from opening_fenix.core.services import cloud_sync_safety as safety
                info = safety.classify_remote_changes()
                res.update(info)
                res["other_active_session"] = CloudSyncService.check_other_active_session()
            except Exception as e:
                logger.debug(f"CloudSyncManager remote check error: {e}")
            finally:
                self._remote_check_running = False
                self._remote_check_ready_signal.emit(res)

        threading.Thread(target=_bg_check, daemon=True, name="CloudSyncRemoteCheck").start()

    def _on_remote_check_result(self, res: dict) -> None:
        remote_newer = list(res.get("remote_newer") or [])
        diverged = list(res.get("diverged") or [])
        force_notify = bool(res.get("force_notify"))
        other_sess = res.get("other_active_session")

        if other_sess and not self._fenced:
            self.set_fenced(True)
        if diverged or remote_newer:
            self.set_fenced(True)
        elif self._fenced and not other_sess:
            self.set_fenced(False)

        def _filter_unnotified(items):
            if force_notify:
                return items
            return [
                it for it in items
                if self._dismissed_cloud_shas.get(it.get("key", "")) != it.get("cloud_sha")
            ]

        div_to_emit = _filter_unnotified(diverged)
        new_to_emit = _filter_unnotified(remote_newer)

        if div_to_emit:
            self.diverged_items_detected.emit(div_to_emit)
        elif new_to_emit:
            self.remote_newer_detected.emit(new_to_emit)

    # ─── Heartbeat Tick ─────────────────────────────────────────────────────

    def _on_heartbeat_tick(self) -> None:
        if not CloudSyncService.is_configured():
            self._heartbeat_timer.stop()
            self.refresh_status()
            return

        now_wall = time.time()
        elapsed = now_wall - self._last_tick_wall
        self._last_tick_wall = now_wall

        # Wall-clock jump detector (fallback if OS suspend notification wasn't delivered)
        if elapsed > (HEARTBEAT_INTERVAL_SECONDS + _WAKE_JUMP_GRACE_SECONDS):
            logger.info(
                f"CloudSyncManager: Detected sleep/wake gap ({elapsed:.0f}s) — deferring to safe wake check."
            )
            self.on_system_resume()
            return

        if self._suspended or self._wake_settle_timer.isActive():
            return

        currently_offline = CloudSyncService.is_offline()
        if currently_offline:
            if not self._was_offline:
                logger.warning("CloudSyncManager: Cloud folder went offline; continuing in local_workspace.")
            self._was_offline = True
            self.refresh_status()
            return

        # Reconnected after being offline -> safe read-only check first (never blind-push!)
        if self._was_offline and not currently_offline:
            self._was_offline = False
            logger.info("CloudSyncManager: Cloud folder reconnected! Checking cloud state safely...")
            self.on_system_resume(settle_ms=3000)
            return

        # Normal online tick: check remote changes read-only, then refresh heartbeat only if unfenced
        def _bg_hb():
            try:
                from opening_fenix.core.services import cloud_sync_safety as safety
                remote_info = safety.classify_remote_changes()
                has_remote = bool(remote_info.get("remote_newer") or remote_info.get("diverged"))
                if has_remote:
                    remote_info["force_notify"] = False
                    remote_info["other_active_session"] = CloudSyncService.check_other_active_session()
                    self._remote_check_ready_signal.emit(remote_info)
                elif not self._fenced:
                    ok = CloudSyncService.update_session_heartbeat(session_id=self._session_id)
                    if not ok:
                        remote_info["force_notify"] = False
                        remote_info["other_active_session"] = CloudSyncService.check_other_active_session()
                        self._remote_check_ready_signal.emit(remote_info)
                info = self.get_ui_status_snapshot()
                self._status_ready_signal.emit(info)
            except Exception as e:
                logger.debug(f"CloudSyncManager heartbeat error: {e}")

        threading.Thread(target=_bg_hb, daemon=True, name="CloudSyncHeartbeat").start()

    # ─── Sync Execution ─────────────────────────────────────────────────────

    def trigger_sync(self, direction: str = "both", scopes=None) -> bool:
        """Starts an asynchronous CloudSyncThread if enabled and not already running."""
        if not CloudSyncService.is_enabled():
            self.refresh_status()
            return False

        if self.is_syncing():
            if direction == "both" or self._pending_direction is None:
                self._pending_direction = direction
            if scopes is None:
                self._pending_worker_full = True
                self._pending_worker_scopes = None
            elif not self._pending_worker_full:
                if self._pending_worker_scopes is None:
                    self._pending_worker_scopes = set(scopes)
                else:
                    self._pending_worker_scopes.update(scopes)
            return True

        self._worker = CloudSyncThread(direction=direction, parent=self, scopes=scopes)
        self._worker.progress_signal.connect(self.sync_progress.emit)
        self._worker.finished_signal.connect(self._on_worker_finished)
        self.sync_started.emit(direction)
        self.refresh_status(syncing=True)
        self._worker.start(QThread.Priority.LowPriority)
        return True

    def _on_worker_finished(self, summary: dict) -> None:
        self._last_summary = summary
        self._last_errors = list(summary.get("errors") or [])
        self._worker = None
        self.sync_finished.emit(summary)

        diverged = list(summary.get("diverged_items") or [])
        remote_newer = list(summary.get("remote_newer_items") or [])
        if diverged or remote_newer:
            self.set_fenced(True)
            if diverged:
                self.diverged_items_detected.emit(diverged)
            elif remote_newer:
                self.remote_newer_detected.emit(remote_newer)
        else:
            # Update baseline generation after a clean sync
            if CloudSyncService.is_enabled():
                try:
                    self._baseline_generation = int(CloudSyncService.load_manifest().get("generation") or 0)
                except Exception:
                    pass

        self.refresh_status(syncing=False)

        conflicts = list(summary.get("conflicts") or [])
        provider_conflicts = list(summary.get("provider_conflict_files") or [])
        if conflicts or provider_conflicts:
            self.conflicts_detected.emit(conflicts)

        if self._pending_direction and not self._fenced:
            next_dir = self._pending_direction
            next_scopes = None if self._pending_worker_full else self._pending_worker_scopes
            self._pending_direction = None
            self._pending_worker_scopes = None
            self._pending_worker_full = False
            QTimer.singleShot(300, lambda d=next_dir, s=next_scopes: self.trigger_sync(direction=d, scopes=s))

    def get_ui_status_snapshot(self, syncing: Optional[bool] = None) -> Dict[str, Any]:
        """Builds a UI-ready status dictionary for status pills & banners."""
        is_syncing_now = self.is_syncing() if syncing is None else syncing
        st = CloudSyncService.get_sync_status()
        configured = st.get("configured", False)
        offline = st.get("offline", False)
        other_sess = st.get("other_active_session")
        provider_conflicts = st.get("provider_conflict_files") or []

        if not configured:
            state = "local_only"
        elif is_syncing_now:
            state = "syncing"
        elif offline:
            state = "offline"
        elif self._fenced or provider_conflicts or self._last_errors:
            state = "warning"
        elif other_sess:
            state = "other_device"
        else:
            state = "synced"

        last_sync_at = st.get("last_sync_at")
        return {
            "state": state,
            "configured": configured,
            "offline": offline,
            "enabled": st.get("enabled", False),
            "fenced": self._fenced,
            "cloud_dir": st.get("cloud_dir"),
            "local_dir": st.get("local_dir"),
            "last_sync_at": last_sync_at,
            "last_sync_rel": format_relative_time(last_sync_at) if last_sync_at else "",
            "last_sync_device": st.get("last_sync_device") or "",
            "other_active_session": other_sess,
            "provider_conflict_files": provider_conflicts,
            "last_errors": list(self._last_errors),
            "repertoire_count": st.get("repertoire_count", 0),
            "profile_count": st.get("profile_count", 0),
        }

    def refresh_status(self, syncing: Optional[bool] = None) -> Dict[str, Any]:
        info = self.get_ui_status_snapshot(syncing=syncing)
        self.status_changed.emit(info)
        return info

    def refresh_status_async(self, syncing: Optional[bool] = None) -> None:
        """Computes sync status off the GUI thread and emits status_changed via queued signal."""
        def _bg():
            try:
                info = self.get_ui_status_snapshot(syncing=syncing)
                self._status_ready_signal.emit(info)
            except Exception as e:
                logger.debug(f"CloudSyncManager async status error: {e}")

        threading.Thread(target=_bg, daemon=True, name="CloudSyncStatus").start()
