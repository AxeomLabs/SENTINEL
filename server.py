"""
SENTINEL — FastAPI Application Server.
Webhook receiver, REST API, WebSocket real-time updates, and the CHAOS button.
"""
from __future__ import annotations
import asyncio
import json
import uuid
from datetime import datetime
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, BackgroundTasks, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from config import HOST, PORT, SENTINEL_MODE
from models import AlertPayload, IncidentStatus, DeploymentInfo
from orchestrator import Orchestrator
from state import state
from seed_memory import seed_memory
from logging_config import setup_logging, get_logger

from omium_tracing import init_omium

logger = get_logger("server")


# ── Lifespan ───────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events."""
    setup_logging()
    logger.info("sentinel_starting", mode=SENTINEL_MODE)
    init_omium()
    seed_memory()
    logger.info("sentinel_ready", memory_size=len(state.historical_memory))
    yield
    logger.info("sentinel_shutdown")


# ── App ────────────────────────────────────────────────

app = FastAPI(
    title="SENTINEL",
    description="Autonomous Incident Response System — Self-healing infrastructure intelligence",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

orchestrator = Orchestrator()


# ── WebSocket Manager ──────────────────────────────────

class ConnectionManager:
    """Manages WebSocket connections for real-time dashboard updates."""

    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.info("ws_connected", total=len(self.active_connections))

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        logger.info("ws_disconnected", total=len(self.active_connections))

    async def broadcast(self, message: dict):
        dead = []
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                dead.append(connection)
        for conn in dead:
            self.disconnect(conn)


ws_manager = ConnectionManager()

# Subscribe state manager to broadcast events via WebSocket
async def _ws_broadcast(message: dict):
    await ws_manager.broadcast(message)

state.subscribe(_ws_broadcast)


# ── WebSocket Endpoint ─────────────────────────────────

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await ws_manager.connect(websocket)
    try:
        # Send initial state
        await websocket.send_json({
            "type": "initial_state",
            "incidents": [i.model_dump(mode="json") for i in state.get_all_incidents()],
            "stats": state.get_stats(),
            "memory_size": len(state.historical_memory),
            "mode": SENTINEL_MODE,
        })
        while True:
            # Keep connection alive, handle incoming messages
            data = await websocket.receive_text()
            msg = json.loads(data)
            if msg.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)


# ── Webhook Endpoints ──────────────────────────────────

@app.post("/webhook/alert")
async def receive_alert(payload: AlertPayload, background_tasks: BackgroundTasks):
    """
    Primary webhook: Receives monitoring alerts (Prometheus/Grafana/PagerDuty).
    Kicks off the full autonomous incident response pipeline.
    """
    logger.info("webhook_received", alert=payload.alert_name, service=payload.service)

    # Run the pipeline in the background (async, long-running)
    background_tasks.add_task(_run_pipeline, payload)

    return {
        "status": "accepted",
        "message": "SENTINEL is investigating",
        "mode": SENTINEL_MODE,
    }


class GitHubWebhookPayload(BaseModel):
    action: str = ""
    deployment: dict = {}
    repository: dict = {}

@app.post("/webhook/github")
async def receive_github_event(payload: dict, background_tasks: BackgroundTasks):
    """
    GitHub deployment webhook — detects bad deploys before alerts fire.
    """
    event_type = payload.get("action", "")
    logger.info("github_webhook", action=event_type)

    if event_type == "completed" or payload.get("deployment_status", {}).get("state") == "failure":
        alert = AlertPayload(
            alert_name="DeploymentFailure",
            service=payload.get("repository", {}).get("name", "unknown"),
            error_rate=0,
            threshold=0,
            deployment=DeploymentInfo(
                version=payload.get("deployment", {}).get("ref", "unknown"),
                deployed_at=datetime.utcnow().isoformat(),
            ),
            additional_context=f"GitHub deployment event: {event_type}",
        )
        background_tasks.add_task(_run_pipeline, alert)

    return {"received": True}


class SlackApprovalPayload(BaseModel):
    incident_id: str
    decision: str  # "approve", "reject", "investigate_more"
    user: str = "operator"

@app.post("/webhook/approval")
async def receive_approval(request: Request):
    """
    Slack interactive component: Human approval for remediation.
    Accepts both Slack's form-encoded payload and direct JSON.
    """
    content_type = request.headers.get("content-type", "")

    if "form" in content_type:
        # Slack sends form-encoded with a 'payload' field
        form = await request.form()
        raw = json.loads(form["payload"])
        action = raw["actions"][0]["action_id"]
        incident_id = raw["actions"][0]["value"]
        user = raw.get("user", {}).get("name", "slack_user")
    else:
        # Direct JSON call (e.g. from dashboard)
        body = await request.json()
        action = body.get("decision", "approve")
        incident_id = body.get("incident_id", "")
        user = body.get("user", "operator")
        # Map decision names to action_ids
        action_map = {"approve": "approve_remediation", "reject": "reject_remediation",
                      "investigate_more": "investigate_more"}
        action = action_map.get(action, action)

    logger.info("approval_received", incident_id=incident_id, action=action, user=user)
    incident = state.get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")

    if action == "approve_remediation":
        await state.update_incident(incident_id, status=IncidentStatus.EXECUTING)
        await state.emit_server_event(incident_id, "orchestrator", "approval",
                               f"APPROVED by {user} via Slack. Proceeding with remediation.")
    elif action == "reject_remediation":
        await state.update_incident(incident_id, status=IncidentStatus.ESCALATED)
        await state.emit_server_event(incident_id, "orchestrator", "rejection",
                               f"REJECTED by {user} via Slack. Escalating to on-call.")
    elif action == "investigate_more":
        await state.emit_server_event(incident_id, "orchestrator", "decision",
                               f"{user} requested deeper investigation via Slack.")

    return {"ok": True, "action": action}


# ── CHAOS Button ───────────────────────────────────────

CHAOS_SCENARIOS = [
    {
        "alert_name": "ConnectionPoolExhaustion",
        "service": "order-service",
        "error_rate": 280,
        "threshold": 50,
        "deployment": {
            "version": "v4.2.0",
            "deployed_at": "",
            "changelog": "Migrated ORM layer, added connection retry logic",
            "deployer": "ci-pipeline",
        },
        "additional_context": "PostgreSQL connection pool at 100% capacity. Active connections: 200/200.",
    },
    {
        "alert_name": "HighLatency",
        "service": "api-gateway",
        "error_rate": 120,
        "latency_ms": 3500,
        "threshold": 500,
        "deployment": {
            "version": "v1.8.2",
            "deployed_at": "",
            "changelog": "Updated rate limiting middleware",
            "deployer": "ci-pipeline",
        },
    },
    {
        "alert_name": "HighErrorRate",
        "service": "auth-service",
        "error_rate": 340,
        "threshold": 50,
        "deployment": {
            "version": "v2.3.1",
            "deployed_at": "",
            "changelog": "Increased concurrent request handling, updated connection pooling",
            "deployer": "ci-pipeline",
        },
    },
    {
        "alert_name": "MemoryLeakDetected",
        "service": "payment-service",
        "error_rate": 45,
        "memory_percent": 92,
        "threshold": 80,
        "deployment": {
            "version": "v3.1.0",
            "deployed_at": "",
            "changelog": "Added batch aggregation for daily reports",
            "deployer": "ci-pipeline",
        },
    },
    {
        "alert_name": "CertificateExpiring",
        "service": "user-service",
        "error_rate": 15,
        "threshold": 5,
        "additional_context": "TLS certificate expires in 2 hours. Downstream mTLS handshakes failing.",
    },
    {
        "alert_name": "DiskSpaceCritical",
        "service": "logging-service",
        "error_rate": 60,
        "threshold": 10,
        "additional_context": "Disk usage at 97%. Log rotation failed. Ingestion pipeline backing up.",
    },
]

_chaos_index = 0

@app.post("/api/chaos")
async def trigger_chaos(background_tasks: BackgroundTasks):
    """
    The CHAOS button — fires a synthetic incident webhook.
    Cycles through different incident scenarios.
    """
    global _chaos_index
    scenario = CHAOS_SCENARIOS[_chaos_index % len(CHAOS_SCENARIOS)]
    _chaos_index += 1

    # Fill in dynamic timestamp
    if scenario.get("deployment"):
        scenario["deployment"]["deployed_at"] = datetime.utcnow().isoformat()

    alert = AlertPayload(**scenario)
    logger.info("chaos_triggered", scenario=scenario["alert_name"], service=scenario["service"])

    background_tasks.add_task(_run_pipeline, alert)

    return {
        "status": "chaos_initiated",
        "scenario": scenario["alert_name"],
        "service": scenario["service"],
    }


# ── REST API ───────────────────────────────────────────

@app.get("/api/incidents")
async def list_incidents():
    """List all incidents."""
    return {
        "incidents": [i.model_dump(mode="json") for i in state.get_all_incidents()],
        "stats": state.get_stats(),
    }


@app.get("/api/incidents/{incident_id}")
async def get_incident(incident_id: str):
    """Get a specific incident with all events."""
    incident = state.get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    return {
        "incident": incident.model_dump(mode="json"),
        "events": [e.model_dump(mode="json") for e in state.get_events(incident_id)],
    }


@app.get("/api/incidents/{incident_id}/events")
async def get_incident_events(incident_id: str):
    """Get events for an incident."""
    events = state.get_events(incident_id)
    return {"events": [e.model_dump(mode="json") for e in events]}


@app.get("/api/incidents/{incident_id}/postmortem")
async def get_postmortem(incident_id: str):
    """Get the postmortem for an incident."""
    incident = state.get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    return {
        "incident_id": incident_id,
        "postmortem": incident.postmortem_markdown,
        "generated": bool(incident.postmortem_markdown),
    }


@app.get("/api/memory")
async def get_memory():
    """Get historical incident memory."""
    return {
        "incidents": [hi.model_dump(mode="json") for hi in state.get_memory()],
        "total": len(state.get_memory()),
    }


@app.get("/api/stats")
async def get_stats():
    """Get system statistics."""
    return state.get_stats()


@app.get("/api/health")
async def health_check():
    """Health check."""
    return {
        "status": "healthy",
        "mode": SENTINEL_MODE,
        "uptime": datetime.utcnow().isoformat(),
        "active_incidents": sum(
            1 for i in state.get_all_incidents()
            if i.status not in (IncidentStatus.RESOLVED, IncidentStatus.ESCALATED)
        ),
    }


@app.post("/api/incidents/{incident_id}/replay")
async def replay_incident(incident_id: str):
    """Replay a completed incident's full investigation timeline via WebSocket."""
    events = state.get_events(incident_id)
    incident = state.get_incident(incident_id)
    if not events or not incident:
        raise HTTPException(404, "Incident not found")

    await ws_manager.broadcast({
        "type": "replay_start",
        "incident_id": incident_id,
        "incident": incident.model_dump(mode="json"),
        "total_events": len(events),
    })

    for i, event in enumerate(events):
        await asyncio.sleep(0.6)  # Dramatic pacing
        evt = event.model_dump(mode="json")
        evt["_replay"] = True
        evt["_progress"] = f"{i + 1}/{len(events)}"
        await ws_manager.broadcast({"type": "agent_event", "event": evt})

    await ws_manager.broadcast({"type": "replay_complete", "incident_id": incident_id})
    return {"replayed": len(events), "incident_id": incident_id}


# ── Pipeline Runner ────────────────────────────────────

async def _run_pipeline(alert: AlertPayload):
    """Run the full incident pipeline. Called as a background task."""
    try:
        result = await orchestrator.handle_incident(alert)
        logger.info(
            "pipeline_complete",
            incident_id=result.id,
            status=result.status.value,
            mttr=result.mttr_minutes,
        )
    except Exception as e:
        logger.error("pipeline_failed", error=str(e))


# ── Static Files (Dashboard) ──────────────────────────

app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
async def serve_dashboard():
    """Serve the SENTINEL dashboard."""
    return FileResponse("static/index.html")


# ── Run ────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host=HOST, port=int(PORT), reload=True)
