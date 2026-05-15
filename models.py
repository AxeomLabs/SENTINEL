"""
SENTINEL Data Models — Pydantic models for all agent I/O.
Every agent handoff uses typed, validated data structures.
"""
from __future__ import annotations
import uuid
from datetime import datetime
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


# ── Enums ──────────────────────────────────────────────

class Severity(str, Enum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"
    P4 = "P4"

class IncidentStatus(str, Enum):
    TRIGGERED = "triggered"
    INVESTIGATING = "investigating"
    CLASSIFYING = "classifying"
    RESEARCHING = "researching"
    ANALYZING = "analyzing"
    PLANNING = "planning"
    RISK_REVIEW = "risk_review"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    RESOLVED = "resolved"
    ESCALATED = "escalated"
    FAILED = "failed"

class AgentName(str, Enum):
    ORCHESTRATOR = "orchestrator"
    CLASSIFIER = "classifier"
    MEMORY_RESEARCH = "memory_research"
    ROOT_CAUSE = "root_cause"
    REMEDIATION = "remediation"
    VERIFICATION = "verification"

class EventType(str, Enum):
    AGENT_START = "agent_start"
    AGENT_COMPLETE = "agent_complete"
    AGENT_ERROR = "agent_error"
    TOOL_CALL = "tool_call"
    HANDOFF = "handoff"
    DECISION = "decision"
    REJECTION = "rejection"
    APPROVAL = "approval"
    ESCALATION = "escalation"

class RiskVerdict(str, Enum):
    APPROVED = "APPROVED"
    APPROVED_WITH_CONDITIONS = "APPROVED_WITH_CONDITIONS"
    REJECTED = "REJECTED"


# ── Webhook Payloads ──────────────────────────────────

class DeploymentInfo(BaseModel):
    version: str = ""
    deployed_at: str = ""
    changelog: str = ""
    deployer: str = ""

class AlertPayload(BaseModel):
    alert_name: str
    service: str
    error_rate: float = 0
    latency_ms: float = 0
    memory_percent: float = 0
    cpu_percent: float = 0
    threshold: float = 0
    started_at: str = ""
    deployment: Optional[DeploymentInfo] = None
    raw_logs: list[str] = Field(default_factory=list)
    additional_context: str = ""


# ── Incident Model ────────────────────────────────────

class Incident(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8].upper())
    created_at: datetime = Field(default_factory=datetime.utcnow)
    resolved_at: Optional[datetime] = None
    severity: Severity = Severity.P3
    status: IncidentStatus = IncidentStatus.TRIGGERED
    title: str = ""
    affected_services: list[str] = Field(default_factory=list)
    alert_payload: Optional[AlertPayload] = None
    complexity_score: float = 0.0
    
    # Filled by agents
    classification: Optional[ClassificationResult] = None
    memory_findings: Optional[MemoryResult] = None
    root_cause: Optional[RootCauseResult] = None
    remediation_plan: Optional[RemediationResult] = None
    verification: Optional[VerificationResult] = None
    postmortem_markdown: str = ""
    mttr_minutes: float = 0


# ── Agent Output Models ──────────────────────────────

class CorrelatedSignal(BaseModel):
    signal_type: str
    description: str
    timestamp: str = ""
    value: str = ""

class ClassificationResult(BaseModel):
    severity: Severity
    anomaly_type: str
    affected_services: list[str]
    blast_radius: str
    confidence: float
    correlated_signals: list[CorrelatedSignal] = Field(default_factory=list)
    timeline_reconstruction: list[str] = Field(default_factory=list)
    summary: str = ""

class HistoricalMatch(BaseModel):
    incident_id: str
    date: str
    similarity_score: float
    summary: str
    root_cause: str
    resolution: str
    resolved_in_minutes: float = 0

class WebFinding(BaseModel):
    source: str
    relevance: str  # high, medium, low
    finding: str
    url: str = ""

class MemoryResult(BaseModel):
    historical_matches: list[HistoricalMatch] = Field(default_factory=list)
    web_findings: list[WebFinding] = Field(default_factory=list)
    best_match_confidence: float = 0.0
    recommended_approach: str = ""

class Hypothesis(BaseModel):
    rank: int
    probability: float
    description: str
    evidence_chain: list[str]
    missing_evidence: list[str] = Field(default_factory=list)

class RootCauseResult(BaseModel):
    hypotheses: list[Hypothesis]
    primary_root_cause: str
    confidence: float
    evidence_summary: str
    recommended_investigation: str = ""

class RemediationPlan(BaseModel):
    plan_id: str  # plan_a, plan_b, plan_c
    action: str
    detailed_steps: list[str]
    estimated_resolution_time: str
    risk_verdict: RiskVerdict
    risks: list[str]
    downstream_impact: str
    rollback_plan: str
    requires_restart: bool = False

class RemediationResult(BaseModel):
    selected_plan: RemediationPlan
    alternative_plans: list[RemediationPlan] = Field(default_factory=list)
    rejected_plans: list[RemediationPlan] = Field(default_factory=list)
    risk_analysis_reasoning: str = ""
    escalate_to_human: bool = False
    escalation_reason: str = ""

class MetricSnapshot(BaseModel):
    timestamp: str
    error_rate: float
    latency_ms: float
    memory_percent: float
    cpu_percent: float

class VerificationResult(BaseModel):
    recovered: bool
    metric_snapshots: list[MetricSnapshot] = Field(default_factory=list)
    recovery_confirmed_at: str = ""
    time_to_recovery_seconds: float = 0
    fallback_triggered: bool = False
    summary: str = ""


# ── Agent Events ──────────────────────────────────────

class AgentEvent(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:12])
    incident_id: str
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    agent: AgentName
    event_type: EventType
    message: str
    payload: dict = Field(default_factory=dict)
    confidence: float = 0.0
    duration_ms: float = 0
    tool_name: str = ""
    tool_input: dict = Field(default_factory=dict)
    tool_output: dict = Field(default_factory=dict)


# ── Orchestrator Planning ─────────────────────────────

class TaskAssignment(BaseModel):
    agent: AgentName
    priority: int
    specific_question: str
    depends_on: list[AgentName] = Field(default_factory=list)

class InvestigationPlan(BaseModel):
    incident_id: str
    severity_assessment: Severity
    investigation_plan: list[TaskAssignment]
    parallel_tracks: list[list[AgentName]]
    human_approval_required: bool = False
    reasoning: str = ""
    complexity_score: float = 0.0


# ── Historical Memory ────────────────────────────────

class HistoricalIncident(BaseModel):
    id: str = Field(default_factory=lambda: f"INC-{str(uuid.uuid4())[:4].upper()}")
    date: str
    summary: str
    anomaly_type: str
    root_cause: str
    resolution: str
    resolution_steps: list[str] = Field(default_factory=list)
    affected_services: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    severity: Severity = Severity.P2
    mttr_minutes: float = 0
    embedding: list[float] = Field(default_factory=list)


# Forward references
Incident.model_rebuild()
