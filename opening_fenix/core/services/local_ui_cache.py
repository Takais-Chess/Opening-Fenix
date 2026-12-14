import json
import os
import pathlib
import sqlite3
import threading
from typing import Any, Dict, Optional, Tuple

from opening_fenix.core.logger import logger
from opening_fenix.core.utils import get_user_dir

_CACHE_VERSION = 1
_CACHE_FILENAME = "repertoire_ui_cache.json"
_MAX_CACHE_ENTRIES = 256

_LOCK = threading.RLock()
_LOADED_CACHE_PATH: Optional[str] = None
_MEM_CACHE: Dict[str, Dict[str, Any]] = {}


def connect_sqlite_readonly(abs_db_path: str, timeout: float = 5.0) -> sqlite3.Connection:
    """
    Opens a SQLite database strictly in read-only mode so inspecting a repertoire
    can NEVER mutate the .db file, create WAL/SHM sidecars, or bump mtime.
    Falls back to immutable=1 when the directory itself is read-only.
    """
    uri_base = pathlib.Path(os.path.abspath(abs_db_path)).as_uri()
    try:
        return sqlite3.connect(f"{uri_base}?mode=ro", uri=True, timeout=timeout)
    except Exception:
        return sqlite3.connect(f"{uri_base}?immutable=1", uri=True, timeout=timeout)


def _get_cache_file_path() -> str:
    return os.path.join(get_user_dir(), "cache", _CACHE_FILENAME)


def _norm_db_key(abs_db_path: str) -> str:
    return os.path.normcase(os.path.abspath(abs_db_path))


def _ensure_loaded_locked() -> str:
    global _LOADED_CACHE_PATH, _MEM_CACHE
    cache_path = _get_cache_file_path()
    if _LOADED_CACHE_PATH == cache_path:
        return cache_path

    _LOADED_CACHE_PATH = cache_path
    _MEM_CACHE = {}
    if os.path.isfile(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and raw.get("version") == _CACHE_VERSION:
                entries = raw.get("entries")
                if isinstance(entries, dict):
                    _MEM_CACHE = {
                        str(k): dict(v)
                        for k, v in entries.items()
                        if isinstance(v, dict)
                    }
        except Exception as e:
            logger.debug(f"Could not read local repertoire UI cache: {e}")
    return cache_path


def _persist_locked(cache_path: str) -> None:
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        # Bound cache size to avoid unbounded growth over many deleted/temp DBs
        if len(_MEM_CACHE) > _MAX_CACHE_ENTRIES:
            excess = len(_MEM_CACHE) - _MAX_CACHE_ENTRIES
            for old_key in list(_MEM_CACHE.keys())[:excess]:
                _MEM_CACHE.pop(old_key, None)

        payload = {
            "version": _CACHE_VERSION,
            "entries": _MEM_CACHE,
        }
        tmp_path = f"{cache_path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"), ensure_ascii=False)
        try:
            os.replace(tmp_path, cache_path)
        except OSError:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
    except Exception as e:
        logger.debug(f"Could not persist local repertoire UI cache: {e}")


def get_local_ui_cache_section(
    abs_db_path: str,
    sig: Tuple[int, int, int, int],
    section: str,
) -> Optional[Any]:
    """
    Returns a cached UI section for abs_db_path if and only if the file signature
    (db_mtime_ns, db_size, wal_mtime_ns, wal_size) matches.
    """
    if not abs_db_path or sig == (0, 0, 0, 0):
        return None
    key = _norm_db_key(abs_db_path)
    sig_list = list(sig)
    with _LOCK:
        _ensure_loaded_locked()
        entry = _MEM_CACHE.get(key)
        if not entry or entry.get("sig") != sig_list:
            return None
        return entry.get(section)


def set_local_ui_cache_section(
    abs_db_path: str,
    sig: Tuple[int, int, int, int],
    section: str,
    value: Any,
) -> None:
    """
    Stores a derived UI cache section in the local-only cache file (never synced to cloud).
    """
    if not abs_db_path or sig == (0, 0, 0, 0):
        return
    key = _norm_db_key(abs_db_path)
    sig_list = list(sig)
    with _LOCK:
        cache_path = _ensure_loaded_locked()
        entry = _MEM_CACHE.get(key)
        if not isinstance(entry, dict) or entry.get("sig") != sig_list:
            entry = {"sig": sig_list}
        entry[section] = value
        _MEM_CACHE[key] = entry
        _persist_locked(cache_path)


def invalidate_local_ui_cache(
    abs_db_path: Optional[str] = None,
    repo_name: Optional[str] = None,
) -> None:
    """Clears local-only UI cache entries for a specific DB/repertoire or all entries."""
    with _LOCK:
        cache_path = _ensure_loaded_locked()
        changed = False
        if abs_db_path:
            key = _norm_db_key(abs_db_path)
            if key in _MEM_CACHE:
                _MEM_CACHE.pop(key, None)
                changed = True
        elif repo_name:
            needle = os.path.normcase(f"{repo_name}.db")
            for k in [k for k in _MEM_CACHE if k.endswith(needle)]:
                _MEM_CACHE.pop(k, None)
                changed = True
        else:
            if _MEM_CACHE:
                _MEM_CACHE.clear()
                changed = True
        if changed:
            _persist_locked(cache_path)
