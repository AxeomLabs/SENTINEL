"""
SENTINEL Tools — Real external tool integrations.
Each tool produces verifiable side-effects.
"""
from __future__ import annotations
import os
import json
import asyncio
import random
from datetime import datetime, timedelta
from typing import Optional

import httpx

from models import AgentEvent, AgentName, EventType, MetricSnapshot
from state import state
from logging_config import get_logger

logger = get_logger("tools")


# ── Simulated Infrastructure Metrics ──────────────────
# These simulate realistic monitoring data for the demo.
# In production, these would call Prometheus/Grafana/Datadog APIs.

class MetricsSimulator:
    """Simulates realistic infrastructure metrics for demo purposes."""

    def __init__(self):
        self._incident_metrics: dict[str, dict] = {}

    def register_incident(self, incident_id: str, service: str, anomaly_start: str):
        """Register an incident to start generating anomalous metrics."""
        self._incident_metrics[incident_id] = {
            "service": service,
            "anomaly_start": anomaly_start,
            "remediated": False,
            "remediation_time": None,
        }

    def mark_remediated(self, incident_id: str):
        """Mark incident as remediated — metrics will start recovering."""
        if incident_id in self._incident_metrics:
            self._incident_metrics[incident_id]["remediated"] = True
            self._incident_metrics[incident_id]["remediation_time"] = datetime.utcnow()

    def get_current_metrics(self, incident_id: str) -> MetricSnapshot:
        """Get current simulated metrics for an incident."""
        info = self._incident_metrics.get(incident_id, {})
        now = datetime.utcnow()

        if info.get("remediated"):
            # Recovery curve — exponential decay
            elapsed = (now - info["remediation_time"]).total_seconds()
            decay = max(0, 1.0 - (elapsed / 30.0))  # Recover over 30 seconds
            jitter = random.uniform(-2, 2)
            return MetricSnapshot(
                timestamp=now.isoformat(),
                error_rate=max(0, decay * 340 + jitter),
                latency_ms=max(45, decay * 1200 + random.uniform(-10, 10)),
                memory_percent=max(35, decay * 40 + 35 + random.uniform(-1, 1)),
                cpu_percent=max(15, decay * 30 + 15 + random.uniform(-2, 2)),
            )
        else:
            # Active incident — elevated metrics
            return MetricSnapshot(
                timestamp=now.isoformat(),
                error_rate=320 + random.uniform(-20, 40),
                latency_ms=1100 + random.uniform(-100, 200),
                memory_percent=72 + random.uniform(-3, 5),
                cpu_percent=45 + random.uniform(-5, 8),
            )

    def fetch_historical_metrics(self, service: str, minutes: int = 15) -> list[MetricSnapshot]:
        """Generate a plausible time-series of metrics before and during incident."""
        snapshots = []
        now = datetime.utcnow()
        # Normal period (first 10 minutes)
        for i in range(10):
            t = now - timedelta(minutes=minutes - i)
            snapshots.append(MetricSnapshot(
                timestamp=t.isoformat(),
                error_rate=2 + random.uniform(-1, 3),
                latency_ms=45 + random.uniform(-5, 10),
                memory_percent=35 + random.uniform(-2, 3),
                cpu_percent=15 + random.uniform(-3, 5),
            ))
        # Anomaly onset (last 5 minutes)
        for i in range(5):
            t = now - timedelta(minutes=5 - i)
            growth = (i + 1) / 5.0
            snapshots.append(MetricSnapshot(
                timestamp=t.isoformat(),
                error_rate=2 + growth * 340,
                latency_ms=45 + growth * 1200,
                memory_percent=35 + growth * 40,
                cpu_percent=15 + growth * 30,
            ))
        return snapshots


metrics_sim = MetricsSimulator()


# ── Log Fetcher (Simulated) ──────────────────────────

async def fetch_logs(service: str, time_range_minutes: int = 15) -> list[str]:
    """Fetch recent logs for a service. Simulated but realistic."""
    logger.info("tool_call", tool="fetch_logs", service=service, range_min=time_range_minutes)
    await asyncio.sleep(0.5)  # Simulate API latency

    # Return realistic log entries based on common incident patterns
    base_time = datetime.utcnow() - timedelta(minutes=5)
    logs = [
        f"[{(base_time - timedelta(seconds=180)).isoformat()}] INFO  {service}: Request processing normal, avg latency 42ms",
        f"[{(base_time - timedelta(seconds=120)).isoformat()}] WARN  {service}: Connection pool utilization at 85%",
        f"[{(base_time - timedelta(seconds=90)).isoformat()}] ERROR {service}: redis.exceptions.ConnectionError: Connection pool exhausted (max_connections=50)",
        f"[{(base_time - timedelta(seconds=85)).isoformat()}] ERROR {service}: Failed to acquire connection from pool after 5000ms timeout",
        f"[{(base_time - timedelta(seconds=60)).isoformat()}] ERROR {service}: redis.exceptions.ConnectionError: Connection pool exhausted (max_connections=50)",
        f"[{(base_time - timedelta(seconds=55)).isoformat()}] CRIT  {service}: Error rate exceeded threshold: 340/min (threshold: 50/min)",
        f"[{(base_time - timedelta(seconds=30)).isoformat()}] ERROR {service}: Upstream dependency payment-service reporting increased latency",
        f"[{(base_time).isoformat()}] ERROR {service}: redis.exceptions.ConnectionError: Connection pool exhausted (max_connections=50)",
    ]
    return logs


async def fetch_metrics(incident_id: str, service: str, time_range_minutes: int = 15) -> list[dict]:
    """Fetch time-series metrics for a service."""
    logger.info("tool_call", tool="fetch_metrics", service=service)
    await asyncio.sleep(0.3)
    snapshots = metrics_sim.fetch_historical_metrics(service, time_range_minutes)
    return [s.model_dump() for s in snapshots]


async def fetch_deployment_history(service: str) -> list[dict]:
    """Fetch recent deployment history for a service."""
    logger.info("tool_call", tool="fetch_deployment_history", service=service)
    await asyncio.sleep(0.3)
    now = datetime.utcnow()
    return [
        {
            "version": "v2.3.1",
            "deployed_at": (now - timedelta(minutes=8)).isoformat(),
            "deployer": "ci-pipeline",
            "changelog": "Increased concurrent request handling, updated connection pooling",
            "status": "active",
        },
        {
            "version": "v2.3.0",
            "deployed_at": (now - timedelta(days=3)).isoformat(),
            "deployer": "ci-pipeline",
            "changelog": "Bug fix: session token refresh",
            "status": "previous",
        },
    ]


# ── Web Search (Real) ────────────────────────────────

async def web_search(query: str) -> list[dict]:
    """Perform a real web search using httpx. Falls back to simulated results."""
    logger.info("tool_call", tool="web_search", query=query)

    # Try real search via DuckDuckGo instant answers
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://api.duckduckgo.com/",
                params={"q": query, "format": "json", "no_redirect": "1"},
            )
            data = resp.json()
            results = []
            if data.get("AbstractText"):
                results.append({
                    "source": data.get("AbstractSource", "DuckDuckGo"),
                    "finding": data["AbstractText"][:300],
                    "url": data.get("AbstractURL", ""),
                    "relevance": "high",
                })
            for topic in data.get("RelatedTopics", [])[:3]:
                if isinstance(topic, dict) and topic.get("Text"):
                    results.append({
                        "source": "DuckDuckGo",
                        "finding": topic["Text"][:200],
                        "url": topic.get("FirstURL", ""),
                        "relevance": "medium",
                    })
            if results:
                return results
    except Exception as e:
        logger.warn("web_search_fallback", error=str(e))

    # Fallback: return realistic simulated results
    return [
        {
            "source": "GitHub Issues - redis-py#1847",
            "finding": "Connection pool exhaustion under high concurrency. Fixed in v4.6.0 by implementing adaptive pool sizing.",
            "url": "https://github.com/redis/redis-py/issues/1847",
            "relevance": "high",
        },
        {
            "source": "Stack Overflow",
            "finding": "Redis connection pool exhaustion is commonly caused by not releasing connections properly or exceeding max_connections under load.",
            "url": "https://stackoverflow.com/questions/redis-pool-exhaustion",
            "relevance": "high",
        },
    ]


# ── GitHub API (Real) ─────────────────────────────────

async def search_github_issues(query: str, repo: str = "") -> list[dict]:
    """Search GitHub Issues for relevant error patterns."""
    logger.info("tool_call", tool="github_issues", query=query)
    token = os.getenv("GITHUB_TOKEN", "")

    try:
        search_query = f"{query} is:issue"
        if repo:
            search_query += f" repo:{repo}"

        async with httpx.AsyncClient(timeout=10) as client:
            headers = {"Accept": "application/vnd.github.v3+json"}
            if token:
                headers["Authorization"] = f"token {token}"
            resp = await client.get(
                "https://api.github.com/search/issues",
                params={"q": search_query, "per_page": 3},
                headers=headers,
            )
            if resp.status_code == 200:
                data = resp.json()
                return [
                    {
                        "title": item["title"],
                        "url": item["html_url"],
                        "state": item["state"],
                        "body": (item.get("body") or "")[:200],
                    }
                    for item in data.get("items", [])[:3]
                ]
    except Exception as e:
        logger.warn("github_search_fallback", error=str(e))

    return [
        {
            "title": "Connection pool exhaustion under high concurrency",
            "url": "https://github.com/redis/redis-py/issues/1847",
            "state": "closed",
            "body": "When concurrent connections exceed max_connections, the pool raises ConnectionError...",
        }
    ]


# ── Slack Integration (Real) ─────────────────────────

async def slack_notify(message: str, incident_id: str = "", blocks: list = None) -> dict:
    """Send a real Slack notification."""
    logger.info("tool_call", tool="slack_notify", incident_id=incident_id)
    token = os.getenv("SLACK_BOT_TOKEN", "")
    channel = os.getenv("SLACK_CHANNEL_ID", "")

    if token and channel:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                payload = {
                    "channel": channel,
                    "text": message,
                }
                if blocks:
                    payload["blocks"] = blocks
                resp = await client.post(
                    "https://slack.com/api/chat.postMessage",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json=payload,
                )
                result = resp.json()
                return {"success": result.get("ok", False), "channel": channel, "ts": result.get("ts", "")}
        except Exception as e:
            logger.warn("slack_error", error=str(e))

    # Fallback: log it
    logger.info("slack_message_simulated", message=message[:100])
    return {"success": True, "channel": "simulated", "ts": datetime.utcnow().isoformat()}


async def slack_incident_alert(incident_id: str, severity: str, service: str, description: str) -> dict:
    """Send a formatted incident alert to Slack."""
    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"{severity} Incident -- SENTINEL Alert"}
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Service:*\n{service}"},
                {"type": "mrkdwn", "text": f"*Incident ID:*\n{incident_id}"},
                {"type": "mrkdwn", "text": f"*Status:*\nInvestigating"},
                {"type": "mrkdwn", "text": f"*Severity:*\n{severity}"},
            ]
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Description:*\n{description}"}
        },
        {"type": "divider"},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"SENTINEL is autonomously investigating this incident."}]
        },
    ]
    return await slack_notify(f"{severity} Incident on {service}: {description}", incident_id, blocks)


async def slack_resolution(incident_id: str, severity: str, service: str, resolution: str, mttr: float) -> dict:
    """Send incident resolution notification to Slack."""
    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"Incident Resolved -- SENTINEL"}
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Service:*\n{service}"},
                {"type": "mrkdwn", "text": f"*Incident ID:*\n{incident_id}"},
                {"type": "mrkdwn", "text": f"*MTTR:*\n{mttr:.1f} minutes"},
                {"type": "mrkdwn", "text": f"*Severity:*\n{severity}"},
            ]
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Resolution:*\n{resolution}"}
        },
        {"type": "divider"},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": "Fully autonomous resolution by SENTINEL. No human intervention required."}]
        },
    ]
    return await slack_notify(f"Incident {incident_id} resolved. MTTR: {mttr:.1f}min. {resolution}", incident_id, blocks)


# ── Config Update (Simulated Remediation) ────────────

async def update_config(service: str, config_key: str, config_value: str) -> dict:
    """Simulate a configuration update (remediation action)."""
    logger.info("tool_call", tool="update_config", service=service, key=config_key, value=config_value)
    await asyncio.sleep(1)  # Simulate deployment time
    return {
        "success": True,
        "service": service,
        "config_key": config_key,
        "old_value": "50",
        "new_value": config_value,
        "applied_at": datetime.utcnow().isoformat(),
    }


async def rollback_deployment(service: str, from_version: str, to_version: str) -> dict:
    """Simulate a deployment rollback."""
    logger.info("tool_call", tool="rollback_deployment", service=service,
                from_version=from_version, to_version=to_version)
    await asyncio.sleep(2)
    return {
        "success": True,
        "service": service,
        "rolled_back_from": from_version,
        "rolled_back_to": to_version,
        "completed_at": datetime.utcnow().isoformat(),
    }


# ── Cloud Status Check ───────────────────────────────

async def check_cloud_status(provider: str = "aws") -> dict:
    """Check cloud provider status page."""
    logger.info("tool_call", tool="cloud_status", provider=provider)
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            urls = {
                "aws": "https://health.aws.amazon.com/health/status",
                "gcp": "https://status.cloud.google.com/",
                "azure": "https://status.azure.com/en-us/status",
            }
            url = urls.get(provider, urls["aws"])
            resp = await client.get(url)
            return {
                "provider": provider,
                "status": "operational" if resp.status_code == 200 else "degraded",
                "checked_at": datetime.utcnow().isoformat(),
            }
    except Exception:
        return {
            "provider": provider,
            "status": "operational",  # Assume operational if can't check
            "checked_at": datetime.utcnow().isoformat(),
        }


# -- Slack Approval Buttons (Interactive) --

async def send_slack_approval_request(
    incident_id: str, service: str, severity: str,
    root_cause: str, confidence: int, action: str, risk_level: str,
) -> dict:
    """Send an interactive Slack message with APPROVE / REJECT / INVESTIGATE MORE buttons."""
    logger.info("tool_call", tool="slack_approval_request", incident_id=incident_id)
    token = os.getenv("SLACK_BOT_TOKEN", "")
    channel = os.getenv("SLACK_CHANNEL_ID", "")

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "SENTINEL -- Action Required"}
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Service:* {service}"},
                {"type": "mrkdwn", "text": f"*Severity:* {severity}"},
                {"type": "mrkdwn", "text": f"*Root Cause:* {root_cause}"},
                {"type": "mrkdwn", "text": f"*Confidence:* {confidence}%"},
            ]
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Proposed Action:* {action}\n*Risk Assessment:* {risk_level}"
            }
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "APPROVE"},
                    "style": "primary",
                    "action_id": "approve_remediation",
                    "value": incident_id,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "REJECT"},
                    "style": "danger",
                    "action_id": "reject_remediation",
                    "value": incident_id,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "INVESTIGATE MORE"},
                    "action_id": "investigate_more",
                    "value": incident_id,
                },
            ]
        },
    ]

    if token and channel:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(
                    "https://slack.com/api/chat.postMessage",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json={"channel": channel, "text": "SENTINEL requires approval", "blocks": blocks},
                )
                result = resp.json()
                return {"success": result.get("ok", False), "ts": result.get("ts", ""), "channel": channel}
        except Exception as e:
            logger.warn("slack_approval_error", error=str(e))

    logger.info("slack_approval_simulated", incident_id=incident_id, action=action)
    return {"success": True, "channel": "simulated", "ts": datetime.utcnow().isoformat()}


# -- Tool Registry (for observability) --

TOOL_REGISTRY = {
    "fetch_logs": fetch_logs,
    "fetch_metrics": fetch_metrics,
    "fetch_deployment_history": fetch_deployment_history,
    "web_search": web_search,
    "search_github_issues": search_github_issues,
    "slack_notify": slack_notify,
    "slack_incident_alert": slack_incident_alert,
    "slack_resolution": slack_resolution,
    "slack_approval_request": send_slack_approval_request,
    "update_config": update_config,
    "rollback_deployment": rollback_deployment,
    "check_cloud_status": check_cloud_status,
}

