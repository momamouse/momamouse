import logging
import logging.handlers
import sys
import os

DEFAULT_LOG_MAX_MB = 10
DEFAULT_LOG_BACKUPS = 5

# One file handler per log file so only one of them rotates it
_file_handlers: dict[str, logging.Handler] = {}

FORMATTER = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')

# The Log Level setting, applied to every logger made by setup_logger
LEVELS = {"debug": logging.DEBUG, "info": logging.INFO}
_level = LEVELS.get(os.getenv("LOG_LEVEL", "").strip().lower(), logging.INFO)
_names: set[str] = set()


def set_log_level(value) -> bool:
    """Applies the Log Level setting ("info" or "debug") to all loggers, False if it isn't one"""
    global _level
    level = LEVELS.get(str(value or "").strip().lower())
    if level is None:
        return False
    _level = level
    for name in _names:
        logging.getLogger(name).setLevel(level)
    return True


def default_log_file() -> str:
    """Log file path, the transfer monitor uses its own"""
    return os.getenv("MOMAMOUSE_LOG_FILE") or os.path.join(os.getenv("CONFIG_DIR", "/config"), "app.log")


def _env_int(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, default)))
    except (TypeError, ValueError):
        return default


def rotation_settings() -> tuple[int, int]:
    """Max size & number of backups from LOG_MAX_MB / LOG_BACKUPS"""
    return _env_int("LOG_MAX_MB", DEFAULT_LOG_MAX_MB, 1) * 1024 * 1024, _env_int("LOG_BACKUPS", DEFAULT_LOG_BACKUPS, 0)


def get_file_handler(log_file: str) -> logging.Handler:
    path = os.path.abspath(log_file)
    handler = _file_handlers.get(path)
    if handler is None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        max_bytes, backups = rotation_settings()
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backups,
                                                       encoding="utf-8")
        handler.setFormatter(FORMATTER)
        _file_handlers[path] = handler
    return handler


def setup_logger(name: str,
                 log_file: str | None = None,
                 level: int | None = None) -> logging.Logger:
    """
    Set up a logger that writes to both a log file and stdout.

    Args:
        name (str): The name of the logger (usually __name__).
        log_file (str): Path to the log file (default: see default_log_file).
        level (int): Fixed logging level, by default it follows the Log Level setting.

    Returns:
        logging.Logger: Configured logger.
    """
    logger = logging.getLogger(name)
    if level is None:
        _names.add(name)
        logger.setLevel(_level)
    else:
        logger.setLevel(level)
    logger.propagate = False  # Prevent log messages from propagating to the root logger

    # Avoid adding handlers multiple times if the logger is re-imported.
    if not logger.handlers:
        logger.addHandler(get_file_handler(log_file or default_log_file()))

        # Stream handler: outputs to stdout (Docker captures stdout)
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(FORMATTER)
        logger.addHandler(stream_handler)

    return logger
