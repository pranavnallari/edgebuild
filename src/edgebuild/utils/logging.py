"""Logger setup for EdgeBuild CLI and pipeline stages."""

from __future__ import annotations

import logging

_LOGGER_NAME = "edgebuild"


def setup_logger(verbose: bool = False) -> logging.Logger:
    logger = logging.getLogger(_LOGGER_NAME)
    if logger.handlers:
        # Already configured (e.g. re-invoked in tests); just adjust level.
        logger.setLevel(logging.DEBUG if verbose else logging.INFO)
        return logger

    handler = logging.StreamHandler()
    fmt = "%(levelname)s  %(message)s" if not verbose else "%(levelname)s  [%(name)s] %(message)s"
    handler.setFormatter(logging.Formatter(fmt))
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(_LOGGER_NAME)
