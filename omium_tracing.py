"""
SENTINEL Omium Tracing Integration.
Creates a proper Execution via the Omium API, then traces every agent step,
tool call, webhook, and async dispatch under that execution for the dashboard.
"""
from __future__ import annotations
import os
import uuid
import httpx
from logging_config import get_logger

logger = get_logger("omium_tracing")

_INITIALIZED = False
_config = None
_api_key = ""
_api_base = ""


def init_omium():
    """Initialize Omium SDK and create an execution context."""
    global _INITIALIZED, _config, _api_key, _api_base
    _api_key = os.getenv("OMIUM_API_KEY", "")
    if not _api_key:
        logger.info("omium_skipped", reason="No OMIUM_API_KEY set")
        return False

    try:
        import omium
        _config = omium.init(
            api_key=_api_key,
            project="SENTINEL",
            auto_trace=False,
            auto_checkpoint=False,
            debug=False,
        )
        _api_base = _config.api_base_url if hasattr(_config, 'api_base_url') else "https://api.omium.ai"

        # Create an execution context so traces appear on the dashboard
        try:
            exec_id = str(uuid.uuid4())
            resp = httpx.post(
                f"{_api_base}/executions",
                headers={"Authorization": f"Bearer {_api_key}", "Content-Type": "application/json"},
                json={
                    "id": exec_id,
                    "project": "SENTINEL",
                    "workflow": "incident_pipeline",
                    "status": "running",
                },
                timeout=5,
            )
            if resp.status_code in (200, 201):
                omium.set_execution_id(exec_id)
                logger.info("omium_execution_created", execution_id=exec_id)
            else:
                logger.info("omium_execution_api", status=resp.status_code, body=resp.text[:200])
        except Exception as e:
            logger.info("omium_execution_skip", error=str(e)[:100])

        _INITIALIZED = True
        logger.info("omium_initialized", project="SENTINEL")
        return True
    except Exception as e:
        logger.warn("omium_init_failed", error=str(e))
        return False


def checkpoint(name: str, data: dict = None):
    """Record an Omium trace at a decision point."""
    if not _INITIALIZED:
        return
    try:
        import omium
        @omium.trace(name)
        def _point():
            return data or {}
        _point()
    except Exception as e:
        logger.debug("omium_trace_failed", name=name, error=str(e)[:100])
