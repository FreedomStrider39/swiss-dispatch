"""Shared file logger for SWISS Dispatch.

Writes to ``%LOCALAPPDATA%/SWISSDispatch/dispatch.log`` in the packaged exe (or the
project folder in a source checkout). Setup is idempotent and never raises: if the
log file cannot be opened the app keeps working with logging disabled.
"""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .. import config

LOGGER_NAME = "swiss_dispatch"
_LOG_PATH: Path | None = None
_CONFIGURED = False


def log_path() -> Path:
    override = os.getenv("DISPATCH_LOG_PATH", "").strip()
    if override:
        return Path(override)
    return Path(config.RUNTIME_DIR) / "dispatch.log"


def setup_logging() -> None:
    global _LOG_PATH, _CONFIGURED
    if _CONFIGURED:
        return
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.getenv("DISPATCH_LOG_PATH"):
        logger.addHandler(logging.NullHandler())
        _CONFIGURED = True
        return
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            str(path), maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
        )
        logger.addHandler(handler)
        _LOG_PATH = path
    except Exception:  # noqa: BLE001 - logging must never break Dispatch
        logger.addHandler(logging.NullHandler())
    _CONFIGURED = True


def log(message: str, level: str = "INFO") -> None:
    setup_logging()
    try:
        logger = logging.getLogger(LOGGER_NAME)
        logger.log(getattr(logging, str(level or "INFO").upper(), logging.INFO), str(message))
    except Exception:  # noqa: BLE001
        pass


def tail(max_lines: int = 250) -> list[str]:
    """Return the last N lines of the current log file (for diagnostics)."""
    try:
        path = log_path()
        if not path.is_file():
            return []
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        return [line.rstrip("\r\n") for line in lines[-max(1, min(int(max_lines or 250), 2000)):]]
    except Exception:  # noqa: BLE001
        return []
