"""
SENTINEL State Manager — In-memory incident state + event bus.
All agents read/write through this centralized state.
WebSocket clients subscribe to real-time event streams.
"""
from __future__ import annotations
import asyncio
import json
from datetime import datetime
from typing import Callable, Optional

from models import (
    Incident, AgentEvent, AgentName, EventType,
    IncidentStatus, HistoricalIncident, Severity
)
from logging_config import get_logger

logger = get_logger("state")


class StateManager:
    """Centralized incident state + event pub/sub."""

    def __init__(self):
        self.incidents: dict[str, Incident] = {}
        self.events: dict[str, list[AgentEvent]] = {}  # incident_id → events
        self.historical_memory: list[HistoricalIncident] = []
        self._subscribers: list[Callable] = []
        self._lock = asyncio.Lock()

    # ── Incident CRUD ──────────────────────────────────

    async def create_incident(self, incident: Incident) -> Incident:
        async with self._lock:
            self.incidents[incident.id] = incident
            self.events[incident.id] = []
            logger.info("incident_created", incident_id=incident.id, title=incident.title)
            await self._publish({
                "type": "incident_created",
                "incident": incident.model_dump(mode="json"),
            })
            return incident

    async def update_incident(self, incident_id: str, **kwargs) -> Incident:
        async with self._lock:
            inc = self.incidents.get(incident_id)
            if not inc:
                raise ValueError(f"Incident {incident_id} not found")
            for k, v in kwargs.items():
                if hasattr(inc, k):
                    setattr(inc, k, v)
            logger.info("incident_updated", incident_id=incident_id, fields=list(kwargs.keys()))
            await self._publish({
                "type": "incident_updated",
                "incident_id": incident_id,
                "updates": {k: v if not hasattr(v, 'model_dump') else v.model_dump(mode="json") for k, v in kwargs.items()},
                "incident": inc.model_dump(mode="json"),
            })
            return inc

    def get_incident(self, incident_id: str) -> Optional[Incident]:
        return self.incidents.get(incident_id)

    def get_all_incidents(self) -> list[Incident]:
        return list(self.incidents.values())

    # ── Agent Events ────────────────────────────────────

    async def emit_event(self, event: AgentEvent):
        async with self._lock:
            if event.incident_id not in self.events:
                self.events[event.incident_id] = []
            self.events[event.incident_id].append(event)

            # Choose icon based on event type
            icons = {
                EventType.AGENT_START: "START",
                EventType.AGENT_COMPLETE: "DONE",
                EventType.AGENT_ERROR: "ERROR",
                EventType.TOOL_CALL: "TOOL",
                EventType.HANDOFF: "HAND",
                EventType.DECISION: "EVAL",
                EventType.REJECTION: "REJECT",
                EventType.APPROVAL: "APPROVE",
                EventType.ESCALATION: "ALERT",
            }
            icon = icons.get(event.event_type, "INFO")

            logger.info(
                "agent_event",
                icon=icon,
                incident_id=event.incident_id,
                agent=event.agent.value,
                event_type=event.event_type.value,
                message=event.message,
            )

            await self._publish({
                "type": "agent_event",
                "event": event.model_dump(mode="json"),
            })

    def get_events(self, incident_id: str) -> list[AgentEvent]:
        return self.events.get(incident_id, [])

    # ── Historical Memory ───────────────────────────────

    def add_historical_incident(self, hi: HistoricalIncident):
        self.historical_memory.append(hi)
        logger.info("memory_added", incident_id=hi.id, summary=hi.summary[:80])

    def get_memory(self) -> list[HistoricalIncident]:
        return self.historical_memory

    async def save_to_memory(self, incident: Incident):
        """Convert a resolved incident into historical memory."""
        hi = HistoricalIncident(
            id=f"INC-{incident.id}",
            date=incident.created_at.strftime("%Y-%m-%d"),
            summary=incident.title,
            anomaly_type=incident.classification.anomaly_type if incident.classification else "unknown",
            root_cause=incident.root_cause.primary_root_cause if incident.root_cause else "unknown",
            resolution=incident.remediation_plan.selected_plan.action if incident.remediation_plan else "unknown",
            affected_services=incident.affected_services,
            severity=incident.severity,
            mttr_minutes=incident.mttr_minutes,
        )
        self.historical_memory.append(hi)
        logger.info("incident_saved_to_memory", incident_id=incident.id)

    # -- Pub/Sub --

    async def emit_server_event(self, incident_id: str, agent: str, event_type: str, message: str):
        """Emit a synthetic event from server-side (e.g. approval webhook)."""
        event = AgentEvent(
            incident_id=incident_id,
            agent=agent,
            event_type=event_type,
            message=message,
            timestamp=datetime.utcnow(),
        )
        if incident_id not in self.events:
            self.events[incident_id] = []
        self.events[incident_id].append(event)
        await self._publish({
            "type": "agent_event",
            "event": event.model_dump(mode="json"),
        })

    def subscribe(self, callback: Callable):
        self._subscribers.append(callback)
        return lambda: self._subscribers.remove(callback)

    async def _publish(self, message: dict):
        message["timestamp"] = datetime.utcnow().isoformat()
        for callback in self._subscribers:
            try:
                await callback(message)
            except Exception as e:
                logger.error("subscriber_error", error=str(e))

    # ── Stats ───────────────────────────────────────────

    def get_stats(self) -> dict:
        total = len(self.incidents)
        resolved = sum(1 for i in self.incidents.values() if i.status == IncidentStatus.RESOLVED)
        active = total - resolved
        avg_mttr = 0
        resolved_incidents = [i for i in self.incidents.values() if i.mttr_minutes > 0]
        if resolved_incidents:
            avg_mttr = sum(i.mttr_minutes for i in resolved_incidents) / len(resolved_incidents)

        return {
            "total_incidents": total,
            "active_incidents": active,
            "resolved_incidents": resolved,
            "average_mttr_minutes": round(avg_mttr, 1),
            "historical_memory_size": len(self.historical_memory),
        }


# Global singleton
state = StateManager()
