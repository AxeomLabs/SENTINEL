"""
SENTINEL Memory Seed — Pre-populate historical incidents for the demo.
These are realistic past incidents that SENTINEL uses for pattern matching.
"""
from models import HistoricalIncident, Severity
from state import state
from logging_config import get_logger

logger = get_logger("memory_seed")

SEED_INCIDENTS = [
    HistoricalIncident(
        id="INC-047",
        date="2024-11-03",
        summary="Redis connection pool exhaustion after auth-service concurrency increase",
        anomaly_type="connection_pool_exhaustion",
        root_cause="auth-service v2.1.0 increased concurrent workers beyond Redis pool limit of 50",
        resolution="Increased Redis max_connections from 50 to 200",
        resolution_steps=[
            "Identified connection pool exhaustion via error logs",
            "Correlated with auth-service v2.1.0 deployment",
            "Updated Redis configuration: max_connections 50 → 200",
            "Verified recovery within 2 minutes",
        ],
        affected_services=["auth-service", "payment-service"],
        tags=["redis", "connection-pool", "auth-service", "deployment", "concurrency"],
        severity=Severity.P1,
        mttr_minutes=12,
    ),
    HistoricalIncident(
        id="INC-031",
        date="2024-12-14",
        summary="Memory leak in payment-service causing OOM kills after 6 hours",
        anomaly_type="memory_leak",
        root_cause="Unreleased database cursors in payment aggregation batch job",
        resolution="Deployed hotfix closing database cursors in finally block",
        resolution_steps=[
            "Detected gradual memory climb over 6 hours",
            "Identified unclosed DB cursors in aggregation job",
            "Deployed hotfix with proper cursor cleanup",
            "Confirmed memory stabilized after restart",
        ],
        affected_services=["payment-service"],
        tags=["memory-leak", "payment-service", "database", "cursor", "oom"],
        severity=Severity.P2,
        mttr_minutes=45,
    ),
    HistoricalIncident(
        id="INC-022",
        date="2025-01-08",
        summary="API gateway rate limiting cascade during flash sale event",
        anomaly_type="rate_limiting_cascade",
        root_cause="API gateway rate limit set to 1000 req/s, flash sale generated 8000 req/s causing downstream timeouts",
        resolution="Temporarily increased rate limit to 10000 req/s and added auto-scaling policy",
        resolution_steps=[
            "Detected 429 errors spiking across all endpoints",
            "Identified traffic surge from flash sale promotion",
            "Increased API gateway rate limit temporarily",
            "Implemented auto-scaling policy for future events",
        ],
        affected_services=["api-gateway", "product-service", "cart-service"],
        tags=["rate-limiting", "api-gateway", "traffic-spike", "scaling"],
        severity=Severity.P1,
        mttr_minutes=18,
    ),
    HistoricalIncident(
        id="INC-019",
        date="2025-02-20",
        summary="Certificate expiry causing TLS handshake failures on user-service",
        anomaly_type="certificate_expiry",
        root_cause="TLS certificate for user-service.internal expired, causing mTLS handshake failures",
        resolution="Renewed certificate and configured automatic rotation via cert-manager",
        resolution_steps=[
            "Detected TLS handshake errors in user-service logs",
            "Identified expired certificate (expiry: 2025-02-19)",
            "Issued new certificate via cert-manager",
            "Configured auto-renewal 30 days before expiry",
        ],
        affected_services=["user-service", "auth-service"],
        tags=["tls", "certificate", "user-service", "security"],
        severity=Severity.P2,
        mttr_minutes=22,
    ),
    HistoricalIncident(
        id="INC-038",
        date="2025-03-15",
        summary="Database connection pool exhaustion on PostgreSQL during peak hours",
        anomaly_type="connection_pool_exhaustion",
        root_cause="Long-running analytics queries consumed all DB connections, blocking OLTP traffic",
        resolution="Separated analytics to read replica and increased connection pool to 200",
        resolution_steps=[
            "Detected connection timeout errors across multiple services",
            "Identified 15 long-running analytics queries holding connections",
            "Killed analytics queries and routed to read replica",
            "Increased primary pool size and set query timeout to 30s",
        ],
        affected_services=["order-service", "inventory-service", "payment-service"],
        tags=["database", "connection-pool", "postgresql", "analytics", "pool-exhaustion"],
        severity=Severity.P1,
        mttr_minutes=25,
    ),
    HistoricalIncident(
        id="INC-042",
        date="2025-04-02",
        summary="Kubernetes pod crash loop on notification-service after config map update",
        anomaly_type="crash_loop",
        root_cause="ConfigMap update introduced invalid SMTP host, causing startup failure in notification-service",
        resolution="Reverted ConfigMap to previous version and added validation webhook",
        resolution_steps=[
            "Detected CrashLoopBackOff on notification-service pods",
            "Reviewed recent ConfigMap changes",
            "Identified invalid SMTP host in updated config",
            "Reverted ConfigMap and pods recovered automatically",
        ],
        affected_services=["notification-service"],
        tags=["kubernetes", "crash-loop", "configmap", "notification-service"],
        severity=Severity.P3,
        mttr_minutes=8,
    ),
]


def seed_memory():
    """Load seed incidents into state memory."""
    for incident in SEED_INCIDENTS:
        state.add_historical_incident(incident)
    logger.info("memory_seeded", count=len(SEED_INCIDENTS))
