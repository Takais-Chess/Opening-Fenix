import logging
from logging.handlers import RotatingFileHandler
import os
from opening_fenix.core.utils import get_user_dir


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


# Create a default instance for easy access
logger = setup_logger()
