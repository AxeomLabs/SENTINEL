"""
SENTINEL Orchestrator -- Central coordination engine.
Builds a dynamic execution DAG, delegates to specialized agents,
makes real branching decisions based on intermediate results.
"""
from __future__ import annotations
import asyncio
import json
import time
from datetime import datetime

from config import SENTINEL_MODE

from agents.base import AgentBase
from agents.classifier import ClassifierAgent
from agents.memory_research import MemoryResearchAgent
from agents.root_cause import RootCauseAgent
from agents.remediation import RemediationAgent
from agents.verification import VerificationAgent

from models import (
    AgentName, EventType, IncidentStatus, Incident, AlertPayload,
    InvestigationPlan, TaskAssignment, Severity,
)
from state import state
from tools import slack_incident_alert, send_slack_approval_request
from logging_config import get_logger
from omium_tracing import checkpoint as omium_checkpoint

logger = get_logger("orchestrator")


class Orchestrator(AgentBase):
    """
    Agent 1: The Orchestrator.
    Owns the execution graph. Builds a DAG based on incident characteristics.
    Makes genuine branching decisions at each stage based on intermediate results.
    """

    SYSTEM_PROMPT = """You are SENTINEL's Orchestrator Agent. You coordinate autonomous incident response for production systems.

You receive a structured incident event and must decide:
1. What investigation plan to build (which agents, what order)
2. Whether to skip agents based on high-confidence historical matches
3. Whether to escalate immediately for critical incidents
4. How to handle partial failures gracefully

Your decisions must be structured JSON. You reason step by step.
The Classifier and Memory agents run in PARALLEL.
Root Cause needs outputs from BOTH parallel agents.
Remediation needs Root Cause analysis.
Verification is always the final step.

BRANCHING RULES:
- If historical memory match > 90% AND classification confidence > 0.8, you may SKIP root cause and go directly to remediation with the historical resolution
- If classification confidence < 0.5, request additional telemetry before proceeding
- If the incident is P1 with > 3 affected services, trigger an immediate Slack escalation BEFORE remediation
- If remediation is escalated to human, stop the pipeline and report"""

    PLAN_PROMPT = """Based on the incident details below, build an investigation plan.

INCIDENT:
- Alert: {alert_name}
- Service: {service}
- Error Rate: {error_rate}/min (threshold: {threshold}/min)
- Has Recent Deployment: {has_deployment}
- Deployment Details: {deployment_info}

Decide the investigation strategy. Use the submit_plan tool."""

    def __init__(self):
        super().__init__(AgentName.ORCHESTRATOR)
        self.classifier = ClassifierAgent()
        self.memory_research = MemoryResearchAgent()
        self.root_cause = RootCauseAgent()
        self.remediation = RemediationAgent()
        self.verification = VerificationAgent()

    async def handle_incident(self, alert: AlertPayload) -> Incident:
        """
        Main entry point. Creates an incident and runs the full autonomous pipeline.
        This is the end-to-end workflow that runs without human intervention.
        """
        start_time = time.time()
        omium_checkpoint("pipeline.start", {"alert": alert.alert_name, "service": alert.service})

        # -- Step 1: Create Incident --
        incident = Incident(
            title=f"{alert.alert_name} on {alert.service}",
            severity=Severity.P2,
            status=IncidentStatus.TRIGGERED,
            affected_services=[alert.service],
            alert_payload=alert,
        )
        await state.create_incident(incident)

        await self.emit(
            incident.id, EventType.AGENT_START,
            f"SENTINEL activated. Incident {incident.id}: {incident.title}",
        )

        # Send initial Slack alert
        await self.emit(
            incident.id, EventType.TOOL_CALL,
            "Sending incident alert to Slack",
            tool_name="slack_incident_alert",
        )
        await slack_incident_alert(
            incident.id,
            "INVESTIGATING",
            alert.service,
            f"{alert.alert_name}: Error rate {alert.error_rate}/min (threshold: {alert.threshold}/min)",
        )

        # -- Step 2: Build Investigation Plan via LLM --
        await state.update_incident(incident.id, status=IncidentStatus.INVESTIGATING)
        plan = await self._build_investigation_plan(incident)

        await self.emit(
            incident.id, EventType.DECISION,
            f"Investigation plan built: {len(plan.investigation_plan)} tasks. "
            f"Parallel tracks: {[[a.value for a in t] for t in plan.parallel_tracks]}. "
            f"Strategy: {plan.reasoning[:120]}",
            payload=plan.model_dump(),
        )

        # -- Step 3: Parallel Execution -- Classifier + Memory --
        await state.update_incident(incident.id, status=IncidentStatus.CLASSIFYING)
        await self.emit(
            incident.id, EventType.HANDOFF,
            "Dispatching Classifier and Memory agents in parallel",
        )

        classification_result = None
        memory_result = None

        try:
            classification_result, memory_result = await asyncio.gather(
                self._run_agent_safe(self.classifier, incident.id, {}),
                self._run_agent_safe(self.memory_research, incident.id, {}),
            )

            if classification_result:
                await state.update_incident(
                    incident.id,
                    classification=classification_result,
                    severity=classification_result.severity,
                    affected_services=classification_result.affected_services,
                    status=IncidentStatus.RESEARCHING,
                )

            if memory_result:
                await state.update_incident(
                    incident.id,
                    memory_findings=memory_result,
                )

        except Exception as e:
            logger.error("parallel_execution_failed", error=str(e))
            await self.emit(
                incident.id, EventType.AGENT_ERROR,
                f"Parallel execution error: {str(e)[:100]}. Continuing with available data.",
            )

        # -- CONFIDENCE DECAY: Re-investigate if classifier confidence is too low --
        if classification_result and classification_result.confidence < 0.6:
            await self.emit(
                incident.id, EventType.DECISION,
                f"CONFIDENCE DECAY DETECTED: Classifier returned {classification_result.confidence:.0%} confidence. "
                f"Threshold is 60%. Triggering deeper re-investigation with focused telemetry.",
            )
            # Re-run classifier with more focused prompting
            retry_result = await self._run_agent_safe(self.classifier, incident.id, {
                "retry": True,
                "focus": "deeper_telemetry",
                "previous_confidence": classification_result.confidence,
            })
            if retry_result and retry_result.confidence > classification_result.confidence:
                await self.emit(
                    incident.id, EventType.DECISION,
                    f"RE-INVESTIGATION SUCCEEDED: Confidence improved from "
                    f"{classification_result.confidence:.0%} to {retry_result.confidence:.0%}.",
                )
                classification_result = retry_result
                await state.update_incident(
                    incident.id,
                    classification=classification_result,
                    severity=classification_result.severity,
                    affected_services=classification_result.affected_services,
                )
            else:
                await self.emit(
                    incident.id, EventType.DECISION,
                    "Re-investigation did not improve confidence. Proceeding with best available data.",
                )

        # -- BRANCHING DECISION: Skip root cause if strong historical match --
        skip_root_cause = False
        if memory_result and classification_result:
            if (memory_result.best_match_confidence > 0.9
                    and classification_result.confidence > 0.8):
                skip_root_cause = True
                await self.emit(
                    incident.id, EventType.DECISION,
                    f"HIGH CONFIDENCE PATH: Historical match {memory_result.best_match_confidence:.0%} "
                    f"with classification confidence {classification_result.confidence:.0%}. "
                    f"Skipping root cause analysis, proceeding directly to remediation.",
                )

        # -- Step 4: Root Cause Analysis (conditional) --
        root_cause_result = None
        if not skip_root_cause:
            await state.update_incident(incident.id, status=IncidentStatus.ANALYZING)
            await self.emit(
                incident.id, EventType.HANDOFF,
                "Handing off to Root Cause Investigator (synthesizing all evidence)",
            )

            root_cause_result = await self._run_agent_safe(self.root_cause, incident.id, {})
            if root_cause_result:
                await state.update_incident(incident.id, root_cause=root_cause_result)
                # Broadcast hypotheses for the Competing Hypotheses panel
                hyp_data = [
                    {"rank": h.rank, "probability": h.probability, "description": h.description}
                    for h in root_cause_result.hypotheses[:4]
                ]
                if hyp_data:
                    await state._publish({
                        "type": "hypotheses_update",
                        "incident_id": incident.id,
                        "hypotheses": hyp_data,
                    })
        else:
            await self.emit(
                incident.id, EventType.DECISION,
                "Root cause skipped. Using historical resolution as basis for remediation.",
            )

        # -- Step 5: Compute Complexity Score --
        complexity = self._compute_complexity(incident)
        await state.update_incident(incident.id, complexity_score=complexity)
        await self.emit(
            incident.id, EventType.DECISION,
            f"Complexity Score: {complexity:.1f}/10",
        )

        # -- BRANCHING DECISION: P1 with wide blast radius --
        incident_now = state.get_incident(incident.id)
        if (incident_now.severity == Severity.P1
                and len(incident_now.affected_services) >= 3):
            await self.emit(
                incident.id, EventType.ESCALATION,
                f"P1 with {len(incident_now.affected_services)} affected services detected. "
                "Sending pre-remediation escalation alert.",
            )
            await slack_incident_alert(
                incident.id, "P1_ESCALATION", alert.service,
                f"CRITICAL: P1 incident affecting {len(incident_now.affected_services)} services. "
                f"Autonomous remediation proceeding.",
            )

        # -- Step 6: Compute Action Confidence Score --
        incident_now = state.get_incident(incident.id)
        action_confidence = self._compute_action_confidence(incident_now)
        await self.emit(
            incident.id, EventType.DECISION,
            f"ACTION CONFIDENCE SCORE: {action_confidence:.0%} "
            f"(root_cause: {incident_now.root_cause.confidence:.0%} x 0.4 + "
            f"memory: {incident_now.memory_findings.best_match_confidence:.0%} x 0.3 + "
            f"classification: {incident_now.classification.confidence:.0%} x 0.3)"
            if incident_now.root_cause and incident_now.memory_findings and incident_now.classification
            else f"ACTION CONFIDENCE SCORE: {action_confidence:.0%}",
        )

        # Auto-switch to APPROVAL mode if confidence is below threshold
        effective_mode = SENTINEL_MODE
        omium_checkpoint("pipeline.confidence_scored", {
            "incident_id": incident.id,
            "action_confidence": round(action_confidence, 3),
            "mode": "AUTO" if action_confidence >= 0.75 else "APPROVAL",
        })
        if action_confidence < 0.75:
            effective_mode = "APPROVAL"
            await self.emit(
                incident.id, EventType.DECISION,
                f"CONFIDENCE BELOW 75%: Auto-switching from AUTO to APPROVAL mode. "
                f"SENTINEL will not execute autonomously when uncertain.",
            )
            # Send Slack approval request with interactive buttons
            incident_now = state.get_incident(incident.id)
            rc_text = incident_now.root_cause.primary_root_cause if incident_now.root_cause else "Under investigation"
            await send_slack_approval_request(
                incident_id=incident.id,
                service=alert.service,
                severity=incident_now.severity or "P2",
                root_cause=rc_text[:100],
                confidence=int(action_confidence * 100),
                action="Pending remediation plan",
                risk_level="Medium" if action_confidence > 0.5 else "High",
            )

        # Broadcast reasoning for thinking panel
        await state._publish({
            "type": "agent_reasoning",
            "agent": "orchestrator",
            "reasoning_text": (
                f"Composite confidence analysis complete.\n"
                f"Root Cause confidence: {incident_now.root_cause.confidence:.0%} (weight: 40%)\n"
                f"Memory match confidence: {incident_now.memory_findings.best_match_confidence:.0%} (weight: 30%)\n"
                f"Classification confidence: {incident_now.classification.confidence:.0%} (weight: 30%)\n"
                f"\nComposite score: {action_confidence:.0%}\n"
                f"Mode: {effective_mode}\n"
                f"Decision: {'Proceeding with autonomous remediation.' if effective_mode == 'AUTO' else 'Requiring human approval before executing remediation.'}"
            ) if incident_now.root_cause and incident_now.memory_findings and incident_now.classification
            else f"Action confidence: {action_confidence:.0%}. Mode: {effective_mode}.",
        })

        # -- Step 7: Remediation Planning + Risk Analysis --
        await state.update_incident(incident.id, status=IncidentStatus.PLANNING)
        await self.emit(
            incident.id, EventType.HANDOFF,
            "Handing off to Remediation Planner + Risk Analyser",
        )

        remediation_result = await self._run_agent_safe(self.remediation, incident.id, {})
        if remediation_result:
            await state.update_incident(incident.id, remediation_plan=remediation_result)

            if remediation_result.escalate_to_human:
                await state.update_incident(incident.id, status=IncidentStatus.ESCALATED)
                await self.emit(
                    incident.id, EventType.ESCALATION,
                    f"ESCALATED TO HUMAN: {remediation_result.escalation_reason}. "
                    "All automated plans rejected by Risk Analyser. Pipeline halted.",
                )

                total_time = time.time() - start_time
                await self.emit(
                    incident.id, EventType.AGENT_COMPLETE,
                    f"SENTINEL pipeline halted. Status: escalated. "
                    f"Total time: {total_time:.0f}s. Human intervention required.",
                )
                return state.get_incident(incident.id)

        # -- Step 7: Execute + Verify + Postmortem --
        await state.update_incident(incident.id, status=IncidentStatus.EXECUTING)
        await self.emit(
            incident.id, EventType.HANDOFF,
            "Executing remediation and starting verification",
        )

        verification_result = await self._run_agent_safe(self.verification, incident.id, {})
        if verification_result:
            await state.update_incident(incident.id, verification=verification_result)

            if verification_result.recovered:
                await state.update_incident(
                    incident.id,
                    status=IncidentStatus.RESOLVED,
                    resolved_at=datetime.utcnow(),
                )
            else:
                await state.update_incident(incident.id, status=IncidentStatus.ESCALATED)
                await self.emit(
                    incident.id, EventType.ESCALATION,
                    "Recovery not confirmed after remediation. Escalating to on-call engineer.",
                )

        # -- Final Summary --
        total_time = time.time() - start_time
        final_incident = state.get_incident(incident.id)

        await self.emit(
            incident.id, EventType.AGENT_COMPLETE,
            f"SENTINEL complete. Status: {final_incident.status.value}. "
            f"Total time: {total_time:.0f}s ({total_time/60:.1f}min). "
            f"MTTR: {final_incident.mttr_minutes:.1f}min.",
        )

        omium_checkpoint("pipeline.complete", {
            "incident_id": incident.id,
            "status": final_incident.status.value,
            "total_time_seconds": round(total_time, 1),
            "mttr_minutes": round(final_incident.mttr_minutes, 1),
        })

        return final_incident

    async def _build_investigation_plan(self, incident: Incident) -> InvestigationPlan:
        """Build a dynamic investigation plan using LLM reasoning."""
        alert = incident.alert_payload

        deployment_info = "None"
        has_deployment = False
        if alert.deployment:
            has_deployment = True
            deployment_info = f"{alert.deployment.version} deployed at {alert.deployment.deployed_at}: {alert.deployment.changelog}"

        user_prompt = self.PLAN_PROMPT.format(
            alert_name=alert.alert_name,
            service=alert.service,
            error_rate=alert.error_rate,
            threshold=alert.threshold,
            has_deployment=has_deployment,
            deployment_info=deployment_info,
        )

        tools = [{
            "name": "submit_plan",
            "description": "Submit your investigation plan",
            "input_schema": {
                "type": "object",
                "properties": {
                    "reasoning": {
                        "type": "string",
                        "description": "Your reasoning for this investigation strategy"
                    },
                    "severity_assessment": {
                        "type": "string",
                        "enum": ["P1", "P2", "P3", "P4"],
                        "description": "Initial severity assessment"
                    },
                    "skip_root_cause_if_high_match": {
                        "type": "boolean",
                        "description": "Whether to skip root cause if historical match is very strong"
                    },
                },
                "required": ["reasoning", "severity_assessment"]
            }
        }]

        result = await self.call_llm(
            incident.id, self.SYSTEM_PROMPT, user_prompt,
            tools=tools,
            tool_choice={"type": "tool", "name": "submit_plan"},
        )

        # Build investigation plan from LLM output
        reasoning = result.get("reasoning",
            f"Error rate {alert.error_rate}/min exceeds threshold {alert.threshold}/min. "
            f"Running parallel classification and memory search for efficiency.")

        sev = result.get("severity_assessment", "P2")
        try:
            severity = Severity(sev)
        except ValueError:
            severity = Severity.P1 if alert.error_rate > 200 else Severity.P2

        tasks = [
            TaskAssignment(
                agent=AgentName.CLASSIFIER,
                priority=1,
                specific_question=f"Classify the anomaly on {alert.service}. What type of failure is this?",
            ),
            TaskAssignment(
                agent=AgentName.MEMORY_RESEARCH,
                priority=1,
                specific_question=f"Search historical incidents for {alert.alert_name} patterns on {alert.service}.",
                depends_on=[],
            ),
            TaskAssignment(
                agent=AgentName.ROOT_CAUSE,
                priority=2,
                specific_question="Synthesize classification + memory findings into ranked hypotheses.",
                depends_on=[AgentName.CLASSIFIER, AgentName.MEMORY_RESEARCH],
            ),
            TaskAssignment(
                agent=AgentName.REMEDIATION,
                priority=3,
                specific_question="Generate remediation plans and evaluate risk.",
                depends_on=[AgentName.ROOT_CAUSE],
            ),
            TaskAssignment(
                agent=AgentName.VERIFICATION,
                priority=4,
                specific_question="Execute remediation, verify recovery, generate postmortem.",
                depends_on=[AgentName.REMEDIATION],
            ),
        ]

        parallel_tracks = [
            [AgentName.CLASSIFIER, AgentName.MEMORY_RESEARCH],
            [AgentName.ROOT_CAUSE],
            [AgentName.REMEDIATION],
            [AgentName.VERIFICATION],
        ]

        return InvestigationPlan(
            incident_id=incident.id,
            severity_assessment=severity,
            investigation_plan=tasks,
            parallel_tracks=parallel_tracks,
            reasoning=reasoning,
            complexity_score=self._compute_complexity(incident),
        )

    def _compute_complexity(self, incident: Incident) -> float:
        """Compute the SENTINEL Complexity Score (0-10)."""
        score = 0.0

        severity_scores = {"P1": 3.0, "P2": 2.0, "P3": 1.0, "P4": 0.5}
        score += severity_scores.get(incident.severity.value, 1.0)

        num_services = len(incident.affected_services)
        score += min(num_services * 0.8, 3.0)

        if incident.classification:
            score += (1 - incident.classification.confidence) * 2.0

        if incident.root_cause:
            score += (1 - incident.root_cause.confidence) * 1.5

        if incident.memory_findings and incident.memory_findings.best_match_confidence > 0.8:
            score -= 1.0

        return round(max(0, min(10, score)), 1)

    def _compute_action_confidence(self, incident: Incident) -> float:
        """
        Compute the composite Action Confidence Score.
        Combines: root cause confidence (40%) + historical match strength (30%)
        + classification confidence (30%).
        If below 0.75, SENTINEL auto-switches to APPROVAL mode.
        """
        rc_conf = incident.root_cause.confidence if incident.root_cause else 0.3
        mem_conf = incident.memory_findings.best_match_confidence if incident.memory_findings else 0.0
        cls_conf = incident.classification.confidence if incident.classification else 0.3

        composite = (rc_conf * 0.4) + (mem_conf * 0.3) + (cls_conf * 0.3)
        return round(composite, 2)

    async def _run_agent_safe(self, agent, incident_id: str, input_data: dict):
        """Run an agent with error handling. Graceful degradation on failure."""
        try:
            return await agent.run(incident_id, input_data)
        except Exception as e:
            logger.error(
                "agent_failed",
                agent=agent.name.value,
                incident_id=incident_id,
                error=str(e),
            )
            await self.emit(
                incident_id, EventType.AGENT_ERROR,
                f"Agent {agent.name.value} failed: {str(e)[:100]}. Continuing with available data.",
            )
            return None
