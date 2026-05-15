"""
SENTINEL Memory & Research Agent — Historical memory + web search.
The institutional knowledge keeper that never forgets.
"""
from __future__ import annotations
import json
import math
from datetime import datetime

from agents.base import AgentBase
from models import (
    AgentName, EventType, MemoryResult, HistoricalMatch, WebFinding,
    ClassificationResult, AlertPayload
)
from state import state
from tools import web_search, search_github_issues, check_cloud_status


class MemoryResearchAgent(AgentBase):
    """
    Agent 3: Web Research + Historical Memory Agent.
    Searches incident memory for past matches, then augments with live web research.
    The single biggest differentiator — most teams have no memory.
    """

    SYSTEM_PROMPT = """You are SENTINEL's Memory & Research Agent. You have two primary capabilities:

1. HISTORICAL MEMORY: You search past incident records to find similar incidents and their resolutions.
2. WEB RESEARCH: You search the web, GitHub Issues, and cloud status pages for relevant information.

Your job:
- First analyze the historical matches for relevance
- Then review web findings for additional context
- Synthesize everything into actionable intelligence
- If a strong historical match exists (>80% similarity), recommend using the proven fix
- If no match exists, provide web-sourced recommendations

RULES:
- Always check historical memory BEFORE recommending web research
- Rank findings by relevance and reliability
- Note when web findings CONFIRM historical patterns
- Be explicit about confidence levels"""

    def __init__(self):
        super().__init__(AgentName.MEMORY_RESEARCH)

    async def run(self, incident_id: str, input_data: dict) -> MemoryResult:
        """Run memory search and web research."""
        incident = state.get_incident(incident_id)
        if not incident:
            raise ValueError(f"Incident {incident_id} not found")

        classification = incident.classification
        alert = incident.alert_payload
        service = alert.service if alert else "unknown"
        anomaly_type = classification.anomaly_type if classification else "unknown"

        # When running in parallel with classifier, classification may not exist yet.
        # Use the alert payload to build search terms instead.
        if anomaly_type == "unknown" and alert:
            # Derive anomaly type from alert name (e.g. "HighErrorRate" -> "high_error_rate")
            import re
            anomaly_type = re.sub(r'(?<!^)(?=[A-Z])', '_', alert.alert_name).lower()

        await self.emit(incident_id, EventType.AGENT_START, "Starting historical memory search and web research")

        # -- Step 1: Search Historical Memory --
        await self.emit(
            incident_id, EventType.TOOL_CALL,
            f"Searching {len(state.historical_memory)} historical incidents...",
            tool_name="memory_semantic_search",
        )

        historical_matches = self._search_memory(anomaly_type, service, classification, alert)

        if historical_matches and historical_matches[0].similarity_score > 0.8:
            await self.emit(
                incident_id, EventType.DECISION,
                f"STRONG MATCH FOUND: {historical_matches[0].incident_id} "
                f"(similarity: {historical_matches[0].similarity_score:.0%})",
                confidence=historical_matches[0].similarity_score,
            )

        # ── Step 2: Web Research (parallel) ──
        import asyncio

        search_query = f"{anomaly_type} {service} error resolution"
        error_msg = ""
        if classification and classification.correlated_signals:
            error_msg = classification.correlated_signals[0].description

        await self.emit(incident_id, EventType.TOOL_CALL, f"Web search: '{search_query}'", tool_name="web_search")
        await self.emit(incident_id, EventType.TOOL_CALL, "Searching GitHub Issues", tool_name="github_issues")
        await self.emit(incident_id, EventType.TOOL_CALL, "Checking cloud provider status", tool_name="cloud_status")

        web_results, github_results, cloud_status = await asyncio.gather(
            web_search(search_query),
            search_github_issues(error_msg or anomaly_type),
            check_cloud_status("aws"),
        )

        # ── Step 3: Process web findings ──
        web_findings = []
        for wr in web_results[:3]:
            web_findings.append(WebFinding(
                source=wr.get("source", "Web"),
                relevance=wr.get("relevance", "medium"),
                finding=wr.get("finding", ""),
                url=wr.get("url", ""),
            ))

        for gr in github_results[:2]:
            web_findings.append(WebFinding(
                source=f"GitHub: {gr.get('title', 'Issue')[:50]}",
                relevance="high",
                finding=gr.get("body", gr.get("title", "")),
                url=gr.get("url", ""),
            ))

        # ── Step 4: Synthesize with LLM ──
        user_prompt = f"""Synthesize the following research findings for incident {incident_id}.

INCIDENT CLASSIFICATION:
- Anomaly: {anomaly_type}
- Service: {service}
- Severity: {classification.severity.value if classification else 'unknown'}

HISTORICAL MATCHES:
{json.dumps([m.model_dump() for m in historical_matches], indent=2)}

WEB FINDINGS:
{json.dumps([f.model_dump() for f in web_findings], indent=2)}

CLOUD STATUS:
{json.dumps(cloud_status, indent=2)}

Based on all findings, what is the recommended approach for resolving this incident?
Use the submit_research tool."""

        tools = [{
            "name": "submit_research",
            "description": "Submit your research synthesis",
            "input_schema": {
                "type": "object",
                "properties": {
                    "best_match_confidence": {
                        "type": "number",
                        "description": "Confidence that historical match applies (0-1)"
                    },
                    "recommended_approach": {
                        "type": "string",
                        "description": "Recommended approach based on all findings"
                    },
                },
                "required": ["best_match_confidence", "recommended_approach"]
            }
        }]

        llm_result = await self.call_llm(
            incident_id,
            self.SYSTEM_PROMPT,
            user_prompt,
            tools=tools,
            tool_choice={"type": "tool", "name": "submit_research"},
        )

        result = MemoryResult(
            historical_matches=historical_matches,
            web_findings=web_findings,
            best_match_confidence=llm_result.get("best_match_confidence", 0.0),
            recommended_approach=llm_result.get("recommended_approach", "Proceed with standard investigation"),
        )

        await self.emit(
            incident_id, EventType.AGENT_COMPLETE,
            f"Research complete. {len(historical_matches)} historical matches, {len(web_findings)} web findings. "
            f"Best match confidence: {result.best_match_confidence:.0%}",
            confidence=result.best_match_confidence,
            payload=result.model_dump(),
        )

        return result

    def _search_memory(
        self, anomaly_type: str, service: str,
        classification: ClassificationResult = None,
        alert: AlertPayload = None,
    ) -> list[HistoricalMatch]:
        """
        Multi-signal similarity search over historical incidents.
        Combines anomaly type matching, service matching, tag overlap,
        and keyword extraction for robust pattern matching.
        In production, this would use pgvector cosine similarity.
        """
        matches = []

        # Build rich query terms from all available signals
        query_terms = set()

        # From anomaly type
        for part in anomaly_type.lower().replace("-", "_").split("_"):
            if len(part) > 2:
                query_terms.add(part)

        # From service name
        for part in service.lower().replace("-", "_").split("_"):
            if len(part) > 2:
                query_terms.add(part)
        query_terms.add(service.lower())

        # From classification (correlated signals, blast radius, summary)
        if classification:
            for s in classification.affected_services:
                query_terms.add(s.lower())
            for part in classification.blast_radius.lower().split():
                if len(part) > 3:
                    query_terms.add(part)
            for part in classification.summary.lower().split():
                if len(part) > 4 and part not in ("this", "that", "with", "from", "have", "been"):
                    query_terms.add(part)
            for signal in classification.correlated_signals:
                for part in signal.description.lower().split():
                    if len(part) > 4:
                        query_terms.add(part)

        # From alert payload (deployment changelog, additional context)
        if alert:
            if alert.deployment and alert.deployment.changelog:
                for part in alert.deployment.changelog.lower().replace(",", " ").split():
                    if len(part) > 3:
                        query_terms.add(part)
            if alert.additional_context:
                for part in alert.additional_context.lower().replace(",", " ").split():
                    if len(part) > 3:
                        query_terms.add(part)

        for hi in state.historical_memory:
            score = 0.0

            # Signal 1: Anomaly type match (0 to 0.35)
            anomaly_parts_query = set(anomaly_type.lower().replace("-", "_").split("_"))
            anomaly_parts_hist = set(hi.anomaly_type.lower().replace("-", "_").split("_"))
            if anomaly_type.lower() == hi.anomaly_type.lower():
                score += 0.35  # Exact match
            else:
                anomaly_overlap = len(anomaly_parts_query & anomaly_parts_hist)
                anomaly_total = max(len(anomaly_parts_query | anomaly_parts_hist), 1)
                score += 0.25 * (anomaly_overlap / anomaly_total)

            # Signal 2: Service match (0 to 0.25)
            hist_services = [s.lower() for s in hi.affected_services]
            if service.lower() in hist_services:
                score += 0.25  # Exact service match
            else:
                # Partial: check if any service words overlap
                service_parts = set(service.lower().replace("-", "_").split("_"))
                for hs in hist_services:
                    hs_parts = set(hs.replace("-", "_").split("_"))
                    if service_parts & hs_parts:
                        score += 0.10
                        break

            # Signal 3: Tag overlap (0 to 0.25)
            hi_tags = set(t.lower() for t in hi.tags)
            tag_matches = len(query_terms & hi_tags)
            if hi_tags:
                score += 0.25 * min(1.0, tag_matches / max(len(hi_tags) * 0.4, 1))

            # Signal 4: Keyword overlap from root cause and summary (0 to 0.15)
            hi_keywords = set()
            for part in hi.root_cause.lower().split():
                if len(part) > 3:
                    hi_keywords.add(part)
            for part in hi.summary.lower().split():
                if len(part) > 3:
                    hi_keywords.add(part)
            keyword_overlap = len(query_terms & hi_keywords)
            if hi_keywords:
                score += 0.15 * min(1.0, keyword_overlap / max(len(hi_keywords) * 0.3, 1))

            score = round(min(1.0, score), 2)

            if score > 0.20:
                matches.append(HistoricalMatch(
                    incident_id=hi.id,
                    date=hi.date,
                    similarity_score=score,
                    summary=hi.summary,
                    root_cause=hi.root_cause,
                    resolution=hi.resolution,
                    resolved_in_minutes=hi.mttr_minutes,
                ))

        # Sort by similarity descending
        matches.sort(key=lambda m: m.similarity_score, reverse=True)
        return matches[:3]

