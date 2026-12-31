"""Shared application logging configuration."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from .config import AppConfig


_HANDLER_MARKER = "_library_tracker_handler"


def configure_logging(config: AppConfig, *, include_file: bool) -> None:
    """Configure consistent root logging without duplicating handlers.

    The daemon owns the rotating file. The Gunicorn web process logs to stdout,
    which systemd captures in its journal. Sharing a RotatingFileHandler
    between independent processes can corrupt rotation, so the web process
    deliberately does not open the daemon's log file.
    """
    root = logging.getLogger()
    root.setLevel(getattr(logging, config.logging.level, logging.INFO))

    if not any(getattr(handler, _HANDLER_MARKER, None) == "stdout" for handler in root.handlers):
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setLevel(logging.NOTSET)
        stream_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        setattr(stream_handler, _HANDLER_MARKER, "stdout")
        root.addHandler(stream_handler)

    if include_file and config.logging.file is not None:
        log_path = config.logging.file
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not any(
            getattr(handler, _HANDLER_MARKER, None) == str(log_path)
            for handler in root.handlers
        ):
            file_handler = RotatingFileHandler(
                log_path,
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            file_handler.setLevel(logging.NOTSET)
            file_handler.setFormatter(
                logging.Formatter(
                    "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
            )
            setattr(file_handler, _HANDLER_MARKER, str(log_path))
            root.addHandler(file_handler)
