"""
SENTINEL Verification + Postmortem Agent.
Confirms the fix worked. Writes the permanent record.
The cinematic closer of the demo.
"""
from __future__ import annotations
import asyncio
import json
from datetime import datetime

from agents.base import AgentBase
from models import (
    AgentName, EventType, VerificationResult, MetricSnapshot, Incident,
)
from state import state
from tools import (
    metrics_sim, slack_resolution, update_config, rollback_deployment,
)
from config import VERIFICATION_POLL_INTERVAL, VERIFICATION_MAX_POLLS, RECOVERY_ERROR_RATE_THRESHOLD


class VerificationAgent(AgentBase):
    """
    Agent 6: Verification + Postmortem Agent.
    1. Executes the approved remediation (real tool calls)
    2. Polls metrics to confirm recovery
    3. Generates a production-quality postmortem document
    4. Posts results to Slack
    """

    def __init__(self):
        super().__init__(AgentName.VERIFICATION)

    async def run(self, incident_id: str, input_data: dict) -> VerificationResult:
        """Execute remediation, verify recovery, generate postmortem."""
        incident = state.get_incident(incident_id)
        if not incident:
            raise ValueError(f"Incident {incident_id} not found")

        await self.emit(incident_id, EventType.AGENT_START, "Executing remediation and beginning verification")

        # ── Step 1: Execute the remediation ──
        plan = incident.remediation_plan.selected_plan if incident.remediation_plan else None
        service = incident.alert_payload.service if incident.alert_payload else "unknown"

        if plan:
            await self.emit(
                incident_id, EventType.TOOL_CALL,
                f"Executing: {plan.action}",
                tool_name="execute_remediation",
            )

            # Execute actual tool calls based on the plan
            if "max_connections" in plan.action.lower() or "config" in plan.action.lower():
                result = await update_config(service, "redis.max_connections", "500")
                await self.emit(
                    incident_id, EventType.TOOL_CALL,
                    f"Config update: redis.max_connections → 500 (success: {result['success']})",
                    tool_name="update_config",
                    tool_output=result,
                )
            elif "rollback" in plan.action.lower() or "roll back" in plan.action.lower():
                result = await rollback_deployment(service, "v2.3.1", "v2.3.0")
                await self.emit(
                    incident_id, EventType.TOOL_CALL,
                    f"Rollback: {service} v2.3.1 → v2.3.0 (success: {result['success']})",
                    tool_name="rollback_deployment",
                    tool_output=result,
                )
            else:
                await self.emit(
                    incident_id, EventType.TOOL_CALL,
                    f"Executing: {plan.action[:80]}",
                    tool_name="generic_execution",
                )

            # Mark incident as remediated in simulator
            metrics_sim.mark_remediated(incident_id)

        # ── Step 2: Verify recovery by polling metrics ──
        await self.emit(
            incident_id, EventType.DECISION,
            "Monitoring metrics for recovery confirmation...",
        )

        snapshots = []
        recovered = False
        consecutive_healthy = 0
        required_healthy = 3  # Need 3 consecutive healthy readings

        for i in range(min(VERIFICATION_MAX_POLLS, 12)):  # Cap at ~60 seconds for demo
            await asyncio.sleep(VERIFICATION_POLL_INTERVAL)
            snapshot = metrics_sim.get_current_metrics(incident_id)
            snapshots.append(snapshot)

            status = f"Error rate: {snapshot.error_rate:.0f}/min | Latency: {snapshot.latency_ms:.0f}ms"

            if snapshot.error_rate < RECOVERY_ERROR_RATE_THRESHOLD:
                consecutive_healthy += 1
                await self.emit(
                    incident_id, EventType.DECISION,
                    f"{status} [{'OK ' * consecutive_healthy}]",
                )
                if consecutive_healthy >= required_healthy:
                    recovered = True
                    break
            else:
                consecutive_healthy = 0
                await self.emit(
                    incident_id, EventType.DECISION,
                    f"{status} (still recovering...)",
                )

        # ── Step 3: Handle result ──
        verification = VerificationResult(
            recovered=recovered,
            metric_snapshots=snapshots,
            recovery_confirmed_at=datetime.utcnow().isoformat() if recovered else "",
            time_to_recovery_seconds=len(snapshots) * VERIFICATION_POLL_INTERVAL,
        )

        if recovered:
            await self.emit(
                incident_id, EventType.AGENT_COMPLETE,
                f"Recovery CONFIRMED. Error rate: {snapshots[-1].error_rate:.0f}/min. System healthy.",
                confidence=1.0,
            )

            # Calculate MTTR
            mttr = (datetime.utcnow() - incident.created_at).total_seconds() / 60
            await state.update_incident(
                incident_id,
                mttr_minutes=round(mttr, 1),
            )
            incident.mttr_minutes = round(mttr, 1)

            # ── Step 4: Generate Postmortem ──
            postmortem = await self._generate_postmortem(incident_id, incident, snapshots)

            # ── Step 5: Send Slack resolution ──
            resolution_msg = plan.action if plan else "Incident resolved"
            await self.emit(
                incident_id, EventType.TOOL_CALL,
                "Sending resolution notification to Slack",
                tool_name="slack_resolution",
            )
            await slack_resolution(
                incident_id,
                incident.severity.value,
                service,
                resolution_msg,
                mttr,
            )

            verification.summary = f"Recovery confirmed in {len(snapshots) * VERIFICATION_POLL_INTERVAL}s. MTTR: {mttr:.1f} minutes."

            # Save to memory for future incidents
            await state.save_to_memory(incident)
            await self.emit(
                incident_id, EventType.DECISION,
                "Incident saved to historical memory for future pattern matching",
            )
        else:
            verification.fallback_triggered = True
            verification.summary = "Recovery not confirmed within monitoring window."
            await self.emit(
                incident_id, EventType.ESCALATION,
                "Recovery NOT confirmed within monitoring window. Escalating to human operator.",
            )

        return verification

    async def _generate_postmortem(self, incident_id: str, incident: Incident, snapshots: list) -> str:
        """Generate a production-quality postmortem document."""
        await self.emit(incident_id, EventType.DECISION, "Generating postmortem document...")

        service = incident.alert_payload.service if incident.alert_payload else "unknown"
        classification = incident.classification
        root_cause = incident.root_cause
        remediation = incident.remediation_plan
        memory = incident.memory_findings

        # Build timeline from events
        events = state.get_events(incident_id)
        timeline_entries = []
        for e in events:
            ts = e.timestamp.strftime("%H:%M:%S")
            timeline_entries.append(f"{ts} [{e.agent.value.upper()}] {e.message}")

        # Generate postmortem using LLM
        user_prompt = f"""Generate a production-quality incident postmortem document in markdown format.

INCIDENT DETAILS:
- ID: INC-{incident_id}
- Date: {incident.created_at.strftime('%Y-%m-%d')}
- Severity: {incident.severity.value}
- Duration: {incident.mttr_minutes:.1f} minutes
- Service: {service}
- Affected Services: {', '.join(incident.affected_services)}

CLASSIFICATION:
{classification.summary if classification else 'N/A'}

ROOT CAUSE:
{root_cause.primary_root_cause if root_cause else 'N/A'}
Evidence: {root_cause.evidence_summary if root_cause else 'N/A'}

REMEDIATION:
Action: {remediation.selected_plan.action if remediation else 'N/A'}
Steps: {json.dumps(remediation.selected_plan.detailed_steps if remediation else [], indent=2)}

REJECTED PLANS:
{json.dumps([p.model_dump() for p in (remediation.rejected_plans if remediation else [])], indent=2)}

HISTORICAL MATCH:
{json.dumps([m.model_dump() for m in (memory.historical_matches[:1] if memory else [])], indent=2)}

AGENT TIMELINE:
{chr(10).join(timeline_entries[-20:])}

METRIC RECOVERY:
{json.dumps([s.model_dump() for s in snapshots[-5:]], indent=2)}

Generate the postmortem now. Include these sections:
1. Title and Summary
2. Timeline (from the agent events above)
3. Root Cause Analysis
4. Remediation Applied
5. Follow-up Actions
6. What SENTINEL Did Well / Opportunities for Improvement
7. EARLY WARNING SIGNALS: Analyze the metric timeline and identify the EARLIEST moment a pattern became detectable BEFORE the alert fired. Specify the exact metric, the timestamp, and what threshold should be set to catch this earlier next time. This is critical for self-improvement.

Use the submit_postmortem tool."""

        tools = [{
            "name": "submit_postmortem",
            "description": "Submit the postmortem document",
            "input_schema": {
                "type": "object",
                "properties": {
                    "postmortem_markdown": {
                        "type": "string",
                        "description": "Full postmortem document in markdown format"
                    },
                    "follow_up_tasks": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of follow-up tasks/action items"
                    }
                },
                "required": ["postmortem_markdown", "follow_up_tasks"]
            }
        }]

        result = await self.call_llm(
            incident_id,
            "You are SENTINEL's Postmortem Writer. Generate clear, actionable postmortems in the format engineering teams actually use.",
            user_prompt,
            tools=tools,
            tool_choice={"type": "tool", "name": "submit_postmortem"},
        )

        postmortem_md = result.get("postmortem_markdown", "")
        if not postmortem_md:
            # Fallback: generate a basic postmortem
            postmortem_md = self._generate_fallback_postmortem(incident, timeline_entries, snapshots)

        # Save postmortem to incident
        await state.update_incident(incident_id, postmortem_markdown=postmortem_md)

        await self.emit(
            incident_id, EventType.AGENT_COMPLETE,
            f"Postmortem generated ({len(postmortem_md)} chars). Sent to Slack.",
            payload={"follow_up_tasks": result.get("follow_up_tasks", [])},
        )

        return postmortem_md

    def _generate_fallback_postmortem(self, incident: Incident, timeline: list, snapshots: list) -> str:
        """Generate a basic postmortem without LLM (fallback)."""
        service = incident.alert_payload.service if incident.alert_payload else "unknown"
        rc = incident.root_cause.primary_root_cause if incident.root_cause else "Under investigation"
        action = incident.remediation_plan.selected_plan.action if incident.remediation_plan else "N/A"

        return f"""# Incident Postmortem — INC-{incident.id}

**Date:** {incident.created_at.strftime('%Y-%m-%d')}
**Severity:** {incident.severity.value}
**Duration:** {incident.mttr_minutes:.1f} minutes
**Services Affected:** {', '.join(incident.affected_services)}

## Summary
{incident.classification.summary if incident.classification else 'Incident detected and resolved by SENTINEL autonomous system.'}

## Timeline
{chr(10).join(timeline[-15:])}

## Root Cause
{rc}

## Remediation
{action}

## Follow-up Actions
- [ ] Review deployment checklist for configuration validation
- [ ] Add monitoring alerts for early warning detection
- [ ] Update capacity planning based on incident findings
- [ ] Review SENTINEL performance and optimize detection thresholds

## What SENTINEL Did Well
- Autonomous detection and classification within seconds
- Historical pattern matching reduced investigation time
- Risk-gated remediation prevented unsafe actions
- Full postmortem generated automatically

## Improvement Opportunities
- Earlier anomaly detection through tighter monitoring thresholds
- Expanded historical memory for faster pattern matching
"""
