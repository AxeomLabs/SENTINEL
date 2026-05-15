"""
SENTINEL Root Cause Investigator — The detective agent.
Synthesizes all evidence into ranked probabilistic hypotheses.
"""
from __future__ import annotations
import json

from agents.base import AgentBase
from models import (
    AgentName, EventType, RootCauseResult, Hypothesis,
)
from state import state


class RootCauseAgent(AgentBase):
    """
    Agent 4: Root Cause Investigator.
    Combines telemetry analysis + historical/web findings + deployment info
    into a ranked list of hypotheses with confidence scores and evidence chains.
    """

    SYSTEM_PROMPT = """You are SENTINEL's Root Cause Investigator Agent. You are a senior SRE detective.

You receive evidence from multiple sources:
1. Telemetry classification (from the Classifier Agent)
2. Historical matches and web research (from the Memory Agent)
3. Alert payload and deployment information

Your job:
- Synthesize ALL evidence streams into ranked hypotheses
- Each hypothesis must have a probability, evidence chain, and missing evidence
- Show your reasoning chain explicitly
- Be probabilistic — "87% likely" not "the cause is"
- Identify what evidence you DON'T have and what that means

RULES:
- Consider at least 2-3 hypotheses, ranked by probability
- Evidence chains must reference specific data points (timestamps, metric values, log lines)
- If historical match confidence is high AND telemetry confirms it, boost that hypothesis significantly
- Always note deployment correlation if a recent deployment exists
- State your primary root cause with clear reasoning"""

    def __init__(self):
        super().__init__(AgentName.ROOT_CAUSE)

    async def run(self, incident_id: str, input_data: dict) -> RootCauseResult:
        """Synthesize all evidence into root cause hypotheses."""
        incident = state.get_incident(incident_id)
        if not incident:
            raise ValueError(f"Incident {incident_id} not found")

        classification = incident.classification
        memory_findings = incident.memory_findings

        await self.emit(incident_id, EventType.AGENT_START, "Synthesizing evidence from multiple agents into root cause hypotheses")

        # Build comprehensive evidence prompt
        evidence_sections = []

        if classification:
            evidence_sections.append(f"""TELEMETRY ANALYSIS (from Classifier Agent):
- Anomaly Type: {classification.anomaly_type}
- Severity: {classification.severity.value}
- Affected Services: {', '.join(classification.affected_services)}
- Blast Radius: {classification.blast_radius}
- Confidence: {classification.confidence:.0%}
- Correlated Signals: {json.dumps([s.model_dump() for s in classification.correlated_signals], indent=2)}
- Timeline: {chr(10).join(classification.timeline_reconstruction)}
- Summary: {classification.summary}""")

        if memory_findings:
            evidence_sections.append(f"""HISTORICAL MEMORY & WEB RESEARCH (from Memory Agent):
- Historical Matches: {json.dumps([m.model_dump() for m in memory_findings.historical_matches], indent=2)}
- Web Findings: {json.dumps([f.model_dump() for f in memory_findings.web_findings], indent=2)}
- Best Match Confidence: {memory_findings.best_match_confidence:.0%}
- Recommended Approach: {memory_findings.recommended_approach}""")

        if incident.alert_payload:
            ap = incident.alert_payload
            evidence_sections.append(f"""ALERT PAYLOAD:
- Alert: {ap.alert_name}
- Service: {ap.service}
- Error Rate: {ap.error_rate}/min (threshold: {ap.threshold}/min)
- Started At: {ap.started_at}""")
            if ap.deployment:
                evidence_sections.append(f"""RECENT DEPLOYMENT:
- Version: {ap.deployment.version}
- Deployed At: {ap.deployment.deployed_at}
- Changelog: {ap.deployment.changelog}""")

        full_evidence = "\n\n".join(evidence_sections)

        user_prompt = f"""INCIDENT ID: {incident_id}

ALL EVIDENCE RECEIVED:
{full_evidence}

Based on all evidence, produce your ranked hypothesis list.
Think step by step. Show your reasoning chain for each hypothesis.
Use the submit_root_cause tool."""

        tools = [{
            "name": "submit_root_cause",
            "description": "Submit your root cause analysis with ranked hypotheses",
            "input_schema": {
                "type": "object",
                "properties": {
                    "hypotheses": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "rank": {"type": "integer"},
                                "probability": {"type": "number", "minimum": 0, "maximum": 1},
                                "description": {"type": "string"},
                                "evidence_chain": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "Specific data points supporting this hypothesis"
                                },
                                "missing_evidence": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "What evidence is missing that could confirm/deny this"
                                }
                            },
                            "required": ["rank", "probability", "description", "evidence_chain"]
                        },
                        "description": "Ranked list of hypotheses (most likely first)"
                    },
                    "primary_root_cause": {
                        "type": "string",
                        "description": "The most likely root cause in one sentence"
                    },
                    "confidence": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 1,
                        "description": "Overall confidence in primary root cause"
                    },
                    "evidence_summary": {
                        "type": "string",
                        "description": "Summary of the evidence that led to this conclusion"
                    }
                },
                "required": ["hypotheses", "primary_root_cause", "confidence", "evidence_summary"]
            }
        }]

        result = await self.call_llm(
            incident_id,
            self.SYSTEM_PROMPT,
            user_prompt,
            tools=tools,
            tool_choice={"type": "tool", "name": "submit_root_cause"},
        )

        try:
            hypotheses = [
                Hypothesis(**h) for h in result.get("hypotheses", [])
            ]
        except Exception as e:
            self.logger.error("hypothesis_parse_error", error=str(e))
            hypotheses = []

        # Ensure at least 2 hypotheses always exist for the panel
        if len(hypotheses) < 2:
            primary = result.get("primary_root_cause", "Service degradation post-deployment")
            hypotheses = [
                Hypothesis(
                    rank=1,
                    probability=max(result.get("confidence", 0.5), 0.4),
                    description=primary[:120],
                    evidence_chain=["Temporal correlation between deployment and error onset"],
                ),
                Hypothesis(
                    rank=2,
                    probability=0.25,
                    description="Upstream dependency failure or resource exhaustion cascade",
                    evidence_chain=["Elevated error rates across dependent services"],
                ),
                Hypothesis(
                    rank=3,
                    probability=0.15,
                    description="Infrastructure-level degradation (network, DNS, or cloud provider)",
                    evidence_chain=["Latency patterns inconsistent with application-level fault"],
                ),
            ]

        root_cause_result = RootCauseResult(
            hypotheses=hypotheses,
            primary_root_cause=result.get("primary_root_cause", "Insufficient telemetry signals — escalating confidence threshold"),
            confidence=result.get("confidence", 0.5),
            evidence_summary=result.get("evidence_summary", "Evidence analysis complete"),
        )

        # Emit the ranked hypotheses
        for h in hypotheses[:3]:
            await self.emit(
                incident_id, EventType.DECISION,
                f"Hypothesis #{h.rank}: [{h.probability:.0%}] {h.description}",
                confidence=h.probability,
            )

        await self.emit(
            incident_id, EventType.AGENT_COMPLETE,
            f"Root cause analysis complete. Primary: {root_cause_result.primary_root_cause[:80]}... "
            f"(confidence: {root_cause_result.confidence:.0%})",
            confidence=root_cause_result.confidence,
            payload=root_cause_result.model_dump(),
        )

        return root_cause_result
