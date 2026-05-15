"""
SENTINEL Classifier Agent — First responder.
Reads raw signals, produces structured incident profile.
"""
from __future__ import annotations
import json
from datetime import datetime

from agents.base import AgentBase
from models import (
    AgentName, EventType, ClassificationResult, Severity,
    CorrelatedSignal, Incident
)
from state import state
from tools import fetch_logs, fetch_metrics, fetch_deployment_history, metrics_sim


class ClassifierAgent(AgentBase):
    """
    Agent 2: Incident Classifier + Telemetry Analyst.
    Reads raw signals, produces a structured incident profile with
    severity, anomaly type, blast radius, and timeline reconstruction.
    """

    SYSTEM_PROMPT = """You are SENTINEL's Incident Classifier Agent. You are the first responder in an autonomous incident response pipeline.

Your job:
1. Analyze the raw alert data, logs, metrics, and deployment history
2. Classify the incident: determine severity, anomaly type, and blast radius
3. Identify correlated signals — which metrics/logs point to the same root cause
4. Reconstruct a timeline of when each anomaly began
5. Produce a confidence score for your classification

RULES:
- Be precise about temporal correlations
- If metrics show gradual degradation, note the exact onset time
- Identify ALL affected services, including downstream dependencies
- If confidence < 0.7, say so and explain what data is missing
- Think step by step before producing your final classification"""

    def __init__(self):
        super().__init__(AgentName.CLASSIFIER)

    async def run(self, incident_id: str, input_data: dict) -> ClassificationResult:
        """Run classification on the incident."""
        incident = state.get_incident(incident_id)
        if not incident:
            raise ValueError(f"Incident {incident_id} not found")

        await self.emit(incident_id, EventType.AGENT_START, "Starting incident classification and telemetry analysis")

        # ── Step 1: Gather telemetry ──
        service = incident.alert_payload.service if incident.alert_payload else "unknown"

        await self.emit(incident_id, EventType.TOOL_CALL, f"Fetching logs for {service}", tool_name="fetch_logs")
        logs = await fetch_logs(service)

        await self.emit(incident_id, EventType.TOOL_CALL, f"Fetching metrics for {service}", tool_name="fetch_metrics")
        metrics = await fetch_metrics(incident_id, service)

        await self.emit(incident_id, EventType.TOOL_CALL, f"Fetching deployment history for {service}", tool_name="fetch_deployment_history")
        deployments = await fetch_deployment_history(service)

        # ── Step 2: Call LLM for analysis ──
        alert_data = incident.alert_payload.model_dump() if incident.alert_payload else {}

        user_prompt = f"""Analyze this incident and produce a classification.

ALERT DATA:
{json.dumps(alert_data, indent=2)}

RECENT LOGS:
{chr(10).join(logs)}

METRICS (last 15 minutes):
{json.dumps(metrics[-5:], indent=2)}

RECENT DEPLOYMENTS:
{json.dumps(deployments, indent=2)}

Classify this incident now. Use the submit_classification tool."""

        tools = [{
            "name": "submit_classification",
            "description": "Submit your incident classification results",
            "input_schema": {
                "type": "object",
                "properties": {
                    "severity": {
                        "type": "string",
                        "enum": ["P1", "P2", "P3", "P4"],
                        "description": "Incident severity"
                    },
                    "anomaly_type": {
                        "type": "string",
                        "description": "Type of anomaly detected (e.g., 'connection_pool_exhaustion', 'memory_leak', 'cpu_spike')"
                    },
                    "affected_services": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "All affected services including downstream dependencies"
                    },
                    "blast_radius": {
                        "type": "string",
                        "description": "Description of the blast radius — what's affected and how severely"
                    },
                    "confidence": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 1,
                        "description": "Confidence in this classification (0-1)"
                    },
                    "correlated_signals": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "signal_type": {"type": "string"},
                                "description": {"type": "string"},
                                "timestamp": {"type": "string"},
                                "value": {"type": "string"}
                            },
                            "required": ["signal_type", "description"]
                        },
                        "description": "Signals that are correlated with this anomaly"
                    },
                    "timeline_reconstruction": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Chronological timeline of events leading to the incident"
                    },
                    "summary": {
                        "type": "string",
                        "description": "One-paragraph summary of the classification"
                    }
                },
                "required": ["severity", "anomaly_type", "affected_services", "blast_radius", "confidence", "summary"]
            }
        }]

        result = await self.call_llm(
            incident_id,
            self.SYSTEM_PROMPT,
            user_prompt,
            tools=tools,
            tool_choice={"type": "tool", "name": "submit_classification"},
        )

        # ── Step 3: Parse and validate ──
        try:
            classification = ClassificationResult(
                severity=Severity(result.get("severity", "P2")),
                anomaly_type=result.get("anomaly_type", "unknown"),
                affected_services=result.get("affected_services", [service]),
                blast_radius=result.get("blast_radius", "Unknown"),
                confidence=result.get("confidence", 0.5),
                correlated_signals=[
                    CorrelatedSignal(**s) for s in result.get("correlated_signals", [])
                ],
                timeline_reconstruction=result.get("timeline_reconstruction", []),
                summary=result.get("summary", "Classification completed"),
            )
        except Exception as e:
            self.logger.error("classification_parse_error", error=str(e))
            classification = ClassificationResult(
                severity=Severity.P2,
                anomaly_type="error_rate_spike",
                affected_services=[service],
                blast_radius=f"{service} and downstream services",
                confidence=0.6,
                summary="Classification completed with partial data",
            )

        # Register metrics simulator for this incident
        metrics_sim.register_incident(incident_id, service, datetime.utcnow().isoformat())

        await self.emit(
            incident_id, EventType.AGENT_COMPLETE,
            f"Classification complete: {classification.anomaly_type} ({classification.severity.value}, confidence: {classification.confidence:.0%})",
            confidence=classification.confidence,
            payload=classification.model_dump(),
        )

        return classification
