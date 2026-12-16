import threading
from typing import Any, Callable, List, Optional, Tuple


class AppLifecycleHooks:
    """
    Lightweight event/hook registry allowing `core/` to notify the GUI layer
    (e.g., releasing repertoire locks, cleaning in-memory sessions, or pausing
    running engines) without `core/` importing `PyQt6.QtWidgets` or GUI windows.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._release_repertoire_hooks: List[Callable[[str], None]] = []
        self._repertoire_deleted_hooks: List[Callable[[str], None]] = []
        self._release_engines_fn: Optional[Callable[[], List[Tuple[Any, bool]]]] = None
        self._apply_engine_path_fn: Optional[
            Callable[[str, Optional[List[Tuple[Any, bool]]]], None]
        ] = None

    def register_release_repertoire_hook(self, fn: Callable[[str], None]) -> None:
        with self._lock:
            if fn not in self._release_repertoire_hooks:
                self._release_repertoire_hooks.append(fn)

    def emit_release_repertoire_locks(self, repo_name: str) -> None:
        with self._lock:
            hooks = list(self._release_repertoire_hooks)
        for fn in hooks:
            fn(repo_name)

    def register_repertoire_deleted_hook(self, fn: Callable[[str], None]) -> None:
        with self._lock:
            if fn not in self._repertoire_deleted_hooks:
                self._repertoire_deleted_hooks.append(fn)

    def emit_repertoire_deleted(self, repo_name: str) -> None:
        with self._lock:
            hooks = list(self._repertoire_deleted_hooks)
        for fn in hooks:
            fn(repo_name)

    def register_engine_update_hooks(
        self,
        release_fn: Callable[[], List[Tuple[Any, bool]]],
        apply_fn: Callable[[str, Optional[List[Tuple[Any, bool]]]], None],
    ) -> None:
        with self._lock:
            self._release_engines_fn = release_fn
            self._apply_engine_path_fn = apply_fn

    def release_engines_for_update(self) -> List[Tuple[Any, bool]]:
        with self._lock:
            fn = self._release_engines_fn
        if fn is None:
            return []
        return fn()

    def apply_updated_engine_path(
        self,
        new_engine_path: str,
        released_windows: Optional[List[Tuple[Any, bool]]] = None,
    ) -> None:
        with self._lock:
            fn = self._apply_engine_path_fn
        if fn is not None:
            fn(new_engine_path, released_windows)


app_events = AppLifecycleHooks()
