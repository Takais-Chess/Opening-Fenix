import sys
import threading
from typing import Any, Iterable, List

from PyQt6 import sip

_REGISTRY_LOCK = threading.RLock()
_DETACHED_THREADS: List[Any] = []


def register_detached_thread(thread: Any) -> Any:
    """Registers a detached QThread for coordinated shutdown in main.py."""
    if thread is None:
        return None
    with _REGISTRY_LOCK:
        if thread not in _DETACHED_THREADS:
            _DETACHED_THREADS.append(thread)
    return thread


def unregister_detached_thread(thread: Any) -> None:
    """Removes a finished detached QThread from the registry."""
    with _REGISTRY_LOCK:
        try:
            _DETACHED_THREADS.remove(thread)
        except ValueError:
            pass


def _collect_legacy_pools() -> Iterable[Any]:
    """Fallback collection of legacy class/module detached thread pools if any."""
    pools = []
    mw_mod = sys.modules.get("opening_fenix.gui.main_window")
    if mw_mod is not None and hasattr(mw_mod, "MainWindow"):
        pools.append(getattr(mw_mod.MainWindow, "_detached_threads", None))
    cw_mod = sys.modules.get("opening_fenix.creator.creator_window")
    if cw_mod is not None and hasattr(cw_mod, "CreatorWindow"):
        pools.append(getattr(cw_mod.CreatorWindow, "_detached_threads", None))
    us_mod = sys.modules.get("opening_fenix.gui.dialogs.unified_settings_dialog")
    if us_mod is not None:
        pools.append(getattr(us_mod, "_detached_threads_keepalive", None))
    for pool in pools:
        if pool:
            for th in list(pool):
                yield th


def shutdown_all_detached_threads(timeout_ms: int = 3000) -> None:
    """Cooperatively stops and waits for all registered (and legacy) detached threads."""
    with _REGISTRY_LOCK:
        threads = list(_DETACHED_THREADS)
    seen = {id(th) for th in threads}
    for th in _collect_legacy_pools():
        if th is not None and id(th) not in seen:
            threads.append(th)
            seen.add(id(th))

    for th in threads:
        try:
            if (
                th is not None
                and not (isinstance(th, sip.simplewrapper) and sip.isdeleted(th))
                and th.isRunning()
            ):
                if hasattr(th, "stop"):
                    th.stop()
                if hasattr(th, "cancel"):
                    th.cancel()
                th.requestInterruption()
                th.wait(timeout_ms)
        except Exception:
            pass
