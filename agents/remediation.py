"""
SENTINEL Remediation Planner + Risk Analyser Agent.
This is the AGENT NEGOTIATION scene — the demo's "holy shit" moment.
The Planner generates options. The Risk Analyser stress-tests them.
"""
from __future__ import annotations
import json

from agents.base import AgentBase
from models import (
    AgentName, EventType, RemediationResult, RemediationPlan, RiskVerdict,
)
from state import state
from config import SENTINEL_MODE


class RemediationAgent(AgentBase):
    """
    Agent 5: Remediation Planner + Risk Analyser.
    Generates remediation options, then evaluates each for risk.
    This produces the REJECTION scene that makes judges say "holy shit."
    """

    PLANNER_PROMPT = """You are SENTINEL's Remediation Planner. You generate remediation plans for production incidents.

For each plan, you must specify:
1. The exact action to take
2. Step-by-step execution instructions
3. Estimated resolution time
4. Required service restarts (if any)
5. A rollback plan if the remediation fails

RULES:
- Generate exactly 3 plans, ranked by speed and safety
- Plan A should be the fastest, least disruptive option
- Plan B should be a moderate option (e.g., partial rollback)
- Plan C should be the nuclear option (e.g., full rollback/restart)
- Be specific — "increase max_connections to 500" not "fix the config"
- Include the rollback plan for each option"""

    RISK_PROMPT = """You are SENTINEL's Risk Analyser. You are a skeptical, safety-first reviewer.

You receive remediation plans and MUST evaluate each for:
1. Could this plan make things WORSE?
2. What downstream services would be affected?
3. Is there data loss risk?
4. How long will the remediation itself cause disruption?
5. What's the blast radius if the remediation fails?

CRITICAL RULES:
- You MUST reject at least one plan that has significant risk
- You are NOT a rubber stamp — you are the safety gate
- If ALL plans are too risky, recommend escalation to human operator
- For approved plans, note any conditions or timing constraints
- Be specific about WHY a plan is rejected — cite downstream dependencies"""

    def __init__(self):
        super().__init__(AgentName.REMEDIATION)

    async def run(self, incident_id: str, input_data: dict) -> RemediationResult:
        """Generate and risk-assess remediation plans."""
        incident = state.get_incident(incident_id)
        if not incident:
            raise ValueError(f"Incident {incident_id} not found")

        await self.emit(incident_id, EventType.AGENT_START, "Generating remediation plans and performing risk analysis")

        # ── Step 1: Generate Plans ──
        await self.emit(incident_id, EventType.DECISION, "Remediation Planner generating 3 options...")

        evidence = self._build_evidence(incident)

        planner_prompt = f"""Generate 3 remediation plans for this incident.

{evidence}

Use the submit_plans tool to provide your plans."""

        plan_tools = [{
            "name": "submit_plans",
            "description": "Submit remediation plans",
            "input_schema": {
                "type": "object",
                "properties": {
                    "plans": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "plan_id": {"type": "string", "enum": ["plan_a", "plan_b", "plan_c"]},
                                "action": {"type": "string"},
                                "detailed_steps": {"type": "array", "items": {"type": "string"}},
                                "estimated_resolution_time": {"type": "string"},
                                "requires_restart": {"type": "boolean"},
                                "rollback_plan": {"type": "string"},
                            },
                            "required": ["plan_id", "action", "detailed_steps", "estimated_resolution_time", "rollback_plan"]
                        }
                    }
                },
                "required": ["plans"]
            }
        }]

        plans_result = await self.call_llm(
            incident_id, self.PLANNER_PROMPT, planner_prompt,
            tools=plan_tools,
            tool_choice={"type": "tool", "name": "submit_plans"},
        )

        raw_plans = plans_result.get("plans", [])

        for p in raw_plans:
            await self.emit(
                incident_id, EventType.DECISION,
                f"Plan {p.get('plan_id', '?').upper()}: {p.get('action', 'Unknown')[:80]}",
            )

        # ── Step 2: Risk Analysis ──
        await self.emit(incident_id, EventType.DECISION, "Risk Analyser evaluating all plans...")

        risk_prompt = f"""Evaluate these remediation plans for risk.

{evidence}

PROPOSED PLANS:
{json.dumps(raw_plans, indent=2)}

SERVICE DEPENDENCIES:
- auth-service → payment-service (downstream, critical)
- auth-service → user-service (downstream)
- auth-service → notification-service (downstream, non-critical)
- auth-service relies on Redis (connection pool)
- payment-service processes ~500 transactions/minute during peak

Evaluate each plan. You MUST reject at least one plan that poses unacceptable risk.
Use the submit_risk_analysis tool."""

        risk_tools = [{
            "name": "submit_risk_analysis",
            "description": "Submit risk analysis for each plan",
            "input_schema": {
                "type": "object",
                "properties": {
                    "assessments": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "plan_id": {"type": "string"},
                                "verdict": {"type": "string", "enum": ["APPROVED", "APPROVED_WITH_CONDITIONS", "REJECTED"]},
                                "risks": {"type": "array", "items": {"type": "string"}},
                                "downstream_impact": {"type": "string"},
                                "rejection_reason": {"type": "string"},
                            },
                            "required": ["plan_id", "verdict", "risks", "downstream_impact"]
                        }
                    },
                    "selected_plan": {
                        "type": "string",
                        "description": "Which plan to execute (plan_a, plan_b, or plan_c)"
                    },
                    "reasoning": {
                        "type": "string",
                        "description": "Overall reasoning for the selection"
                    },
                    "escalate_to_human": {
                        "type": "boolean",
                        "description": "If true, no plan is safe enough — escalate to human"
                    },
                    "escalation_reason": {
                        "type": "string",
                        "description": "Why we're escalating (if applicable)"
                    }
                },
                "required": ["assessments", "selected_plan", "reasoning"]
            }
        }]

        risk_result = await self.call_llm(
            incident_id, self.RISK_PROMPT, risk_prompt,
            tools=risk_tools,
            tool_choice={"type": "tool", "name": "submit_risk_analysis"},
        )

        # ── Step 3: Process results ──
        assessments = {a["plan_id"]: a for a in risk_result.get("assessments", [])}
        selected_plan_id = risk_result.get("selected_plan", "plan_a")

        # Build final plan objects
        all_plans = []
        for p in raw_plans:
            pid = p.get("plan_id", "plan_a")
            assessment = assessments.get(pid, {})
            verdict_str = assessment.get("verdict", "APPROVED")
            try:
                verdict = RiskVerdict(verdict_str)
            except ValueError:
                verdict = RiskVerdict.APPROVED

            plan = RemediationPlan(
                plan_id=pid,
                action=p.get("action", "Unknown action"),
                detailed_steps=p.get("detailed_steps", []),
                estimated_resolution_time=p.get("estimated_resolution_time", "unknown"),
                risk_verdict=verdict,
                risks=assessment.get("risks", []),
                downstream_impact=assessment.get("downstream_impact", "Unknown"),
                rollback_plan=p.get("rollback_plan", "Revert change"),
                requires_restart=p.get("requires_restart", False),
            )
            all_plans.append(plan)

        # ── Emit the REJECTION scene ──
        for plan in all_plans:
            if plan.risk_verdict == RiskVerdict.REJECTED:
                reason = assessments.get(plan.plan_id, {}).get("rejection_reason", "Unacceptable risk")
                await self.emit(
                    incident_id, EventType.REJECTION,
                    f"RISK AGENT REJECTED {plan.plan_id.upper()}: {plan.action[:60]} / Reason: {reason[:80]}",
                )
            elif plan.risk_verdict == RiskVerdict.APPROVED:
                await self.emit(
                    incident_id, EventType.APPROVAL,
                    f"RISK AGENT APPROVED {plan.plan_id.upper()}: {plan.action[:80]}",
                )
            else:
                await self.emit(
                    incident_id, EventType.DECISION,
                    f"RISK AGENT CONDITIONALLY APPROVED {plan.plan_id.upper()}: {plan.action[:60]}",
                )

        # Separate into selected, alternative, and rejected
        selected = next((p for p in all_plans if p.plan_id == selected_plan_id), all_plans[0] if all_plans else None)
        rejected = [p for p in all_plans if p.risk_verdict == RiskVerdict.REJECTED]
        alternatives = [p for p in all_plans if p != selected and p not in rejected]

        escalate = risk_result.get("escalate_to_human", False)

        # Check if we need human approval (APPROVAL mode)
        if SENTINEL_MODE == "APPROVAL" and not escalate:
            await self.emit(
                incident_id, EventType.DECISION,
                f"APPROVAL MODE: Awaiting human approval for {selected.plan_id.upper()}",
            )

        result = RemediationResult(
            selected_plan=selected if selected else RemediationPlan(
                plan_id="plan_a", action="No plan generated", detailed_steps=[],
                estimated_resolution_time="N/A", risk_verdict=RiskVerdict.REJECTED,
                risks=["No plan available"], downstream_impact="Unknown", rollback_plan="N/A",
            ),
            alternative_plans=alternatives,
            rejected_plans=rejected,
            risk_analysis_reasoning=risk_result.get("reasoning", ""),
            escalate_to_human=escalate,
            escalation_reason=risk_result.get("escalation_reason", ""),
        )

        await self.emit(
            incident_id, EventType.AGENT_COMPLETE,
            f"Remediation planning complete. Selected: {selected.plan_id.upper() if selected else 'NONE'} — {selected.action[:60] if selected else 'Escalating to human'}",
            payload=result.model_dump(),
        )

        return result

    def _build_evidence(self, incident) -> str:
        """Build evidence string from incident state."""
        parts = [f"INCIDENT ID: {incident.id}"]

        if incident.classification:
            c = incident.classification
            parts.append(f"""CLASSIFICATION:
- Anomaly: {c.anomaly_type}
- Severity: {c.severity.value}
- Affected Services: {', '.join(c.affected_services)}
- Summary: {c.summary}""")

        if incident.root_cause:
            rc = incident.root_cause
            parts.append(f"""ROOT CAUSE:
- Primary: {rc.primary_root_cause}
- Confidence: {rc.confidence:.0%}
- Evidence: {rc.evidence_summary}""")

        if incident.memory_findings and incident.memory_findings.historical_matches:
            best = incident.memory_findings.historical_matches[0]
            parts.append(f"""HISTORICAL MATCH:
- Incident: {best.incident_id} ({best.date})
- Similarity: {best.similarity_score:.0%}
- Resolution Used: {best.resolution}""")

        if incident.alert_payload and incident.alert_payload.deployment:
            d = incident.alert_payload.deployment
            parts.append(f"""RECENT DEPLOYMENT:
- Version: {d.version}
- Deployed At: {d.deployed_at}
- Changelog: {d.changelog}""")

        return "\n\n".join(parts)
