import copy
import json
import os
import tempfile
import threading
import time
from typing import Any, Dict, Optional

from opening_fenix.core.logger import logger

_CONFIG_LOCK = threading.RLock()
# Keyed by abspath(config_path) -> {"key": (config_path, mtime_ns, size), "data": dict}
_CONFIG_CACHE: Dict[str, Dict[str, Any]] = {}


def _clean_mojibake(text: str) -> str:
    if not isinstance(text, str) or text.isascii():
        return text
    for _ in range(3):
        try:
            fixed = text.encode("cp1252").decode("utf-8")
            if fixed != text:
                text = fixed
            else:
                break
        except (UnicodeEncodeError, UnicodeDecodeError):
            try:
                fixed = text.encode("latin1").decode("utf-8")
                if fixed != text:
                    text = fixed
                else:
                    break
            except (UnicodeEncodeError, UnicodeDecodeError):
                break
    return text


def _resolve_config_dir(user_dir: Optional[str] = None) -> str:
    if user_dir is not None:
        return user_dir
    from opening_fenix.core import utils as _utils
    return _utils.get_user_dir()


def _resolve_config_path(user_dir: Optional[str] = None) -> str:
    return os.path.join(_resolve_config_dir(user_dir=user_dir), "config.json")


def invalidate_config_cache() -> None:
    """Clears the in-memory config.json cache."""
    with _CONFIG_LOCK:
        _CONFIG_CACHE.clear()


def load_config(user_dir: Optional[str] = None) -> Dict[str, Any]:
    """Thread-safely loads config.json (or returns {} if missing/invalid), preserving all keys."""
    config_path = os.path.abspath(_resolve_config_path(user_dir=user_dir))
    try:
        st = os.stat(config_path)
        cache_key = (config_path, st.st_mtime_ns, st.st_size)
    except OSError:
        with _CONFIG_LOCK:
            _CONFIG_CACHE.pop(config_path, None)
        return {}

    with _CONFIG_LOCK:
        entry = _CONFIG_CACHE.get(config_path)
        if entry and entry.get("key") == cache_key and entry.get("data") is not None:
            return copy.deepcopy(entry["data"])

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            if "theme" in data and isinstance(data["theme"], str):
                data["theme"] = _clean_mojibake(data["theme"])
            if "highlight_color" in data and isinstance(data["highlight_color"], str):
                data["highlight_color"] = _clean_mojibake(data["highlight_color"])
            with _CONFIG_LOCK:
                _CONFIG_CACHE[config_path] = {
                    "key": cache_key,
                    "data": copy.deepcopy(data),
                }
            return data
    except Exception as e:
        logger.warning(f"Could not load config.json: {e}")
    return {}


def save_config(cfg: Dict[str, Any], user_dir: Optional[str] = None) -> None:
    """Thread-safely and atomically writes config.json, updating the cache."""
    config_dir = _resolve_config_dir(user_dir=user_dir)
    os.makedirs(config_dir, exist_ok=True)
    config_path = os.path.abspath(os.path.join(config_dir, "config.json"))
    tmp_path = None
    try:
        with _CONFIG_LOCK:
            fd, tmp_path = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=config_dir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, indent=4, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                for attempt in range(5):
                    try:
                        os.replace(tmp_path, config_path)
                        tmp_path = None
                        break
                    except PermissionError:
                        if attempt == 4:
                            raise
                        time.sleep(0.02 * (attempt + 1))
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
            try:
                st = os.stat(config_path)
                _CONFIG_CACHE[config_path] = {
                    "key": (config_path, st.st_mtime_ns, st.st_size),
                    "data": copy.deepcopy(cfg),
                }
            except OSError:
                _CONFIG_CACHE.pop(config_path, None)
    except Exception as e:
        logger.error(f"Could not write config.json: {e}")


def update_config(updates: Dict[str, Any], user_dir: Optional[str] = None) -> Dict[str, Any]:
    """Atomically reads config.json, merges updates without dropping legacy keys, and writes it back."""
    with _CONFIG_LOCK:
        cfg = load_config(user_dir=user_dir)
        cfg.update(updates)
        save_config(cfg, user_dir=user_dir)
        return cfg


def get_config_value(key: str, default: Any = None, user_dir: Optional[str] = None) -> Any:
    """Returns a single value from config.json with a default fallback."""
    return load_config(user_dir=user_dir).get(key, default)
