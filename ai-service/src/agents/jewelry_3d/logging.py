"""Backward-compatible logger names for the 3D specialist."""

from ..shared.logging import agent_logging, request_log_id

import logging

logger = logging.getLogger("shecraft.agent.3d")
logger.setLevel(logging.NOTSET)
logger.propagate = True
