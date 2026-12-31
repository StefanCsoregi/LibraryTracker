"""Tests for shared logging setup."""

from __future__ import annotations

import logging

from library_tracker.logging_config import configure_logging


class _LoggingConfig:
    class logging:
        level = "INFO"
        file = None


def test_configure_logging_sets_level_and_does_not_duplicate_handlers():
    root = logging.getLogger()
    original_handlers = root.handlers[:]
    original_level = root.level
    try:
        for handler in root.handlers[:]:
            root.removeHandler(handler)

        configure_logging(_LoggingConfig(), include_file=False)
        first_count = len(root.handlers)
        configure_logging(_LoggingConfig(), include_file=False)

        assert root.level == logging.INFO
        assert first_count == 1
        assert len(root.handlers) == first_count
        assert getattr(root.handlers[0], "_library_tracker_handler", None) == "stdout"
    finally:
        for handler in root.handlers[:]:
            root.removeHandler(handler)
            handler.close()
        for handler in original_handlers:
            root.addHandler(handler)
        root.setLevel(original_level)
