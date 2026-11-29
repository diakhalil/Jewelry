"""Console and file logging for the 3D agent service."""

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path


logger = logging.getLogger("shecraft.agent.3d")
logger.propagate = False
request_log_id: ContextVar[str] = ContextVar("request_log_id", default="-")


@contextmanager
def agent_logging():
    root = Path(__file__).resolve().parents[3]
    path = root / Path(os.getenv("THREE_D_LOG_PATH") or "logs/shecraft-3d.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handlers = (logging.StreamHandler(), file_handler)
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    try:
        yield path
    finally:
        for handler in handlers:
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(previous_level)
