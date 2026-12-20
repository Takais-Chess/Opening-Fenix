"""
GUI wiring for Cloud Sync user-error safety:
- Windows sleep/wake native event filter (PBT_APMSUSPEND / PBT_APMRESUMEAUTOMATIC)
- QApplication focus-change listener (flush & fast push on background, read-only check on focus)
- Interactive handlers for `remote_newer_detected` (always ask before reloading) and
  `diverged_items_detected` (always show the 3-way decision dialog)
"""
import sys
from typing import Any, List, Optional

from PyQt6.QtCore import QAbstractNativeEventFilter, Qt, QTimer
from PyQt6.QtWidgets import QApplication

from opening_fenix.core.logger import logger
from opening_fenix.core.services import cloud_sync_safety as safety
from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager

_INSTALLED = False
_POWER_FILTER = None
_DIALOG_OPEN = False

if sys.platform == "win32":
    from ctypes import wintypes

    WM_POWERBROADCAST = 0x0218
    PBT_APMSUSPEND = 0x0004
    PBT_APMRESUMEAUTOMATIC = 0x0012
    PBT_APMRESUMESUSPEND = 0x0007

    class _PowerEventFilter(QAbstractNativeEventFilter):
        def nativeEventFilter(self, eventType, message):
            try:
                if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = wintypes.MSG.from_address(int(message))
                    if msg.message == WM_POWERBROADCAST:
                        mgr = CloudSyncManager.instance()
                        if msg.wParam == PBT_APMSUSPEND:
                            QTimer.singleShot(0, mgr.on_system_suspend)
                        elif msg.wParam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
                            QTimer.singleShot(0, mgr.on_system_resume)
            except Exception:
                pass
            return False, 0


def _active_parent():
    app = QApplication.instance()
    if app is None:
        return None
    w = app.activeWindow()
    return w


def _request_clean_restart() -> None:
    try:
        from opening_fenix.core.utils import request_app_restart
        from opening_fenix.gui.native_close_filter import close_all_windows_and_quit
        request_app_restart(True)
        close_all_windows_and_quit()
    except Exception as e:
        logger.warning(f"CloudSyncSafetyUI: Could not restart automatically: {e}")


def _on_remote_newer_detected(items: List[dict]) -> None:
    global _DIALOG_OPEN
    if _DIALOG_OPEN or not items or "pytest" in sys.modules:
        return
    if QApplication.activeModalWidget() is not None:
        QTimer.singleShot(1500, lambda its=items: _on_remote_newer_detected(its))
        return

    from opening_fenix.gui.widgets.cloud_sync_widgets import CloudSyncRemoteReloadDialog
    _DIALOG_OPEN = True
    try:
        dlg = CloudSyncRemoteReloadDialog(items=items, context="live", parent=_active_parent())
        dlg.exec()
        if dlg.reload_accepted:
            for it in items:
                safety.queue_pending_resolution(
                    it["kind"], it["name"], safety.RESOLUTION_CLOUD, it.get("cloud_sha")
                )
            _request_clean_restart()
        else:
            CloudSyncManager.instance().dismiss_items(items)
    finally:
        _DIALOG_OPEN = False


def _on_diverged_items_detected(items: List[dict]) -> None:
    global _DIALOG_OPEN
    if _DIALOG_OPEN or not items or "pytest" in sys.modules:
        return
    if QApplication.activeModalWidget() is not None:
        QTimer.singleShot(1500, lambda its=items: _on_diverged_items_detected(its))
        return

    from opening_fenix.gui.widgets.cloud_sync_widgets import CloudSyncDecisionDialog
    _DIALOG_OPEN = True
    try:
        dlg = CloudSyncDecisionDialog(items=items, context="live", parent=_active_parent())
        dlg.exec()
        if dlg.confirmed:
            for it in items:
                key = it.get("key") or safety.item_key(it["kind"], it["name"])
                choice = dlg.choices.get(key)
                if choice:
                    safety.queue_pending_resolution(
                        it["kind"], it["name"], choice, it.get("cloud_sha")
                    )
            _request_clean_restart()
        else:
            CloudSyncManager.instance().dismiss_items(items)
    finally:
        _DIALOG_OPEN = False


def _on_app_state_changed(state: Qt.ApplicationState) -> None:
    mgr = CloudSyncManager.instance()
    if state == Qt.ApplicationState.ApplicationInactive:
        mgr.on_app_deactivated()
    elif state == Qt.ApplicationState.ApplicationActive:
        mgr.on_app_activated()


def install_cloud_sync_safety_ui(app: Optional[QApplication] = None) -> None:
    """Installs power/focus listeners and remote-change dialog handlers once per process."""
    global _INSTALLED, _POWER_FILTER
    if _INSTALLED or "pytest" in sys.modules:
        return
    if app is None:
        app = QApplication.instance()
    if app is None:
        return

    mgr = CloudSyncManager.instance()
    mgr.remote_newer_detected.connect(_on_remote_newer_detected)
    mgr.diverged_items_detected.connect(_on_diverged_items_detected)
    app.applicationStateChanged.connect(_on_app_state_changed)

    if sys.platform == "win32":
        try:
            _POWER_FILTER = _PowerEventFilter()
            app.installNativeEventFilter(_POWER_FILTER)
        except Exception as e:
            logger.debug(f"CloudSyncSafetyUI: Could not install power event filter: {e}")

    _INSTALLED = True


def handle_shutdown_cloud_sync(app: Optional[Any] = None) -> None:
    """
    Safe shutdown cloud sync sequence (called from main.py after DBs are closed):
    1. Classifies remote changes read-only (never overwrites newer cloud data!)
    2. If `diverged` items exist: always show the 3-way CloudSyncDecisionDialog.
    3. Else if `remote_newer` items exist: always ask via CloudSyncRemoteReloadDialog before pulling.
    4. Runs a CAS-guarded push only for items NOT fenced / NOT blocked.
    """
    from opening_fenix.core.services.cloud_sync_service import CloudSyncService
    from opening_fenix.core.translation import tr_ui
    from opening_fenix.gui.widgets.cloud_sync_widgets import (
        CloudSyncDecisionDialog,
        CloudSyncRemoteReloadDialog,
        run_sync_with_progress,
    )

    if not CloudSyncService.is_enabled():
        return

    has_ui = app is not None and QApplication.instance() is not None
    remote_info = safety.classify_remote_changes()
    diverged = list(remote_info.get("diverged") or [])
    remote_newer = list(remote_info.get("remote_newer") or [])

    if has_ui:
        if diverged:
            dlg = CloudSyncDecisionDialog(items=diverged, context="shutdown")
            dlg.exec()
            if dlg.confirmed:
                for it in diverged:
                    key = it.get("key") or safety.item_key(it["kind"], it["name"])
                    choice = dlg.choices.get(key)
                    if choice:
                        safety.resolve_diverged_item(it["kind"], it["name"], choice)
        if remote_newer:
            dlg_r = CloudSyncRemoteReloadDialog(items=remote_newer, context="shutdown")
            dlg_r.exec()
            if dlg_r.reload_accepted:
                for it in remote_newer:
                    CloudSyncService.force_pull_item(it["kind"], it["name"])

    # Push only safe (CAS-verified) local changes — never overwrites newer cloud items!
    if has_ui:
        sync_res = run_sync_with_progress(
            direction="push",
            title=tr_ui("cloud_sync.shutdown_title", "☁️ Cloud-Synchronisation"),
            subtitle=tr_ui("cloud_sync.shutdown_subtitle", "Sichere Änderungen in deinen Cloud-Ordner..."),
        )
    else:
        sync_res = CloudSyncService.sync_now(direction="push")

    logger.info(
        f"Shutdown CloudSync finished: pushed_repos={len(sync_res.get('pushed_repertoires', []))}, "
        f"pushed_profiles={len(sync_res.get('pushed_profiles', []))}, "
        f"blocked_remote_newer={len(sync_res.get('remote_newer_items', []))}, "
        f"blocked_diverged={len(sync_res.get('diverged_items', []))}"
    )
    CloudSyncService.release_session_lock()
