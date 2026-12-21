import faulthandler
import logging
from logging.handlers import RotatingFileHandler
import os
from opening_fenix.core.utils import get_user_dir

_CRASH_LOG_HANDLE = None


def setup_logger(name="OpeningFenix"):
    """Configures and returns a rotating logger for the application."""
    user_dir = get_user_dir()
    log_file = os.path.join(user_dir, "app.log")
    level = logging.DEBUG if os.environ.get("OPENING_FENIX_DEBUG") == "1" else logging.INFO

    logger = logging.getLogger(name)
    if not logger.handlers:
        logger.setLevel(level)

        # Console handler
        ch = logging.StreamHandler()
        ch.setLevel(level)

        # Formatter
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        ch.setFormatter(formatter)
        logger.addHandler(ch)

        # Rotating file handler (max 2 MB, keep 3 backups)
        try:
            fh = RotatingFileHandler(
                log_file,
                maxBytes=2 * 1024 * 1024,
                backupCount=3,
                encoding='utf-8',
            )
            fh.setLevel(level)
            fh.setFormatter(formatter)
            logger.addHandler(fh)
        except Exception as e:
            print(f"Warning: Could not create log file '{log_file}': {e}")

    return logger


def enable_crash_faulthandler(max_bytes: int = 512 * 1024) -> str | None:
    """
    Enables Python's faulthandler writing native crash tracebacks (e.g. 0xc0000005 /
    0xc0000409 inside PyQt6/sip/Qt6Core/MSVCP140) to <user_dir>/crash.log.
    Must be called from main.py startup (not at import time) so pytest stays isolated.
    """
    global _CRASH_LOG_HANDLE
    try:
        user_dir = get_user_dir()
        os.makedirs(user_dir, exist_ok=True)
        crash_log = os.path.join(user_dir, "crash.log")

        # Report if a previous session left a native crash traceback
        try:
            if os.path.isfile(crash_log) and os.path.getsize(crash_log) > 0:
                logger.warning(f"Previous native crash log detected at: {crash_log}")
                if os.path.getsize(crash_log) > max_bytes:
                    prev_log = crash_log + ".prev"
                    if os.path.exists(prev_log):
                        os.remove(prev_log)
                    os.replace(crash_log, prev_log)
        except OSError:
            pass

        if _CRASH_LOG_HANDLE is None or _CRASH_LOG_HANDLE.closed:
            _CRASH_LOG_HANDLE = open(crash_log, "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_CRASH_LOG_HANDLE, all_threads=True)
        return crash_log
    except Exception as e:
        logger.debug(f"Could not enable crash faulthandler: {e}")
        return None


# Create a default instance for easy access
logger = setup_logger()
