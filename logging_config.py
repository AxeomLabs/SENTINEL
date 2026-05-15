"""
SENTINEL Structured Logging — JSON-formatted, agent-aware logging.
No print() statements. Every log is structured, timestamped, and traceable.
"""
import sys
import structlog
from datetime import datetime


def setup_logging():
    """Configure structured logging for the entire application."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.StackInfoRenderer(),
            structlog.dev.set_exc_info,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(
                colors=True,
                pad_event=50,
            ),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(0),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )


def get_logger(agent_name: str = "sentinel"):
    """Get a structured logger bound to an agent name."""
    return structlog.get_logger(agent=agent_name)


# Convenience loggers
logger = get_logger("sentinel")
