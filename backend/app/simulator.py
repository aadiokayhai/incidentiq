import random
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Deployment, Incident, Service, ServiceMetric
from app.retrieval import ingest_document


SCENARIO_CONFIGS: Dict[str, Dict] = {
    "cascading_payment_pool_leak": {
        "culprit_service": "payment-service",
        "alert_service": "checkout-api",
        "severity": "SEV1",
        "commit_hash": "8f2a1c9",
        "pr_number": 1482,
        "author": "k.sharma",
        "deploy_summary": "Enable async HTTP/2 connection pooling with unbounded keep-alive handles in payment-service",
        "rollback_command": "kubectl rollout undo deployment/payment-service -n prod --to-revision=41",
        "incident_title": "[SEV1] Elevated 504 Gateway Timeout rate on checkout-api (/api/v2/checkout)",
        "suggested_query": "Triage the active SEV1 alert on checkout-api: high 504 Gateway Timeout error rate and latency spike. Find the true root cause and propose rollback if warranted.",
        "culprit_profile": {"p50": 410.0, "p95": 890.0, "p99": 1480.0, "err": 14.8, "cpu": 76.0, "mem": 91.5, "rps": 310.0},
        "victim_profile": {"p50": 520.0, "p95": 1120.0, "p99": 1790.0, "err": 16.4, "cpu": 44.0, "mem": 61.0, "rps": 295.0},
    },
    "auth_redis_eviction_storm": {
        "culprit_service": "auth-service",
        "alert_service": "checkout-api",
        "severity": "SEV1",
        "commit_hash": "3d94e7b",
        "pr_number": 917,
        "author": "m.chen",
        "deploy_summary": "Increase JWT session payload claims and disable Redis key TTL jitter in auth-service",
        "rollback_command": "kubectl rollout undo deployment/auth-service -n prod --to-revision=29",
        "incident_title": "[SEV1] Token verification timeouts & Redis OOM eviction storm impacting checkout-api",
        "suggested_query": "Investigate checkout-api authentication latency spike and upstream token validation errors. Trace dependencies and identify any culprit deployment.",
        "culprit_profile": {"p50": 290.0, "p95": 640.0, "p99": 1120.0, "err": 11.5, "cpu": 82.0, "mem": 94.0, "rps": 680.0},
        "victim_profile": {"p50": 380.0, "p95": 810.0, "p99": 1340.0, "err": 12.1, "cpu": 49.0, "mem": 60.0, "rps": 305.0},
    },
    "search_index_bloat": {
        "culprit_service": "search-indexer",
        "alert_service": "search-indexer",
        "severity": "SEV2",
        "commit_hash": "c71b04a",
        "pr_number": 604,
        "author": "r.patel",
        "deploy_summary": "Switch fuzzy ngram analyzer to unindexed wildcard regex scan on catalog queries",
        "rollback_command": "kubectl rollout undo deployment/search-indexer -n prod --to-revision=18",
        "incident_title": "[SEV2] search-indexer p99 latency > 1600ms and CPU saturation (96%)",
        "suggested_query": "Diagnose SEV2 CPU saturation and p99 latency degradation on search-indexer and identify recent commits.",
        "culprit_profile": {"p50": 610.0, "p95": 1290.0, "p99": 1860.0, "err": 6.8, "cpu": 96.2, "mem": 84.0, "rps": 210.0},
        "victim_profile": None,
    },
}


def simulate_outage(db: Session, scenario: str) -> Dict:
    cfg = SCENARIO_CONFIGS[scenario]
    services = {s.name: s for s in db.execute(select(Service)).scalars().all()}

    culprit = services[cfg["culprit_service"]]
    alert_svc = services[cfg["alert_service"]]

    now = datetime.now(timezone.utc)
    deploy_time = now - timedelta(minutes=24)

    # Create culprit deployment
    deploy = Deployment(
        service_id=culprit.id,
        commit_hash=cfg["commit_hash"],
        pr_number=cfg["pr_number"],
        author=cfg["author"],
        summary=cfg["deploy_summary"],
        rollback_command=cfg["rollback_command"],
        deployed_at=deploy_time,
        status="success",
    )
    db.add(deploy)
    db.flush()

    rng = random.Random(int(now.timestamp()) % 100000)

    # Inject 24 minutes of degraded metrics at 2-minute intervals up to NOW()
    metrics_to_add: List[ServiceMetric] = []
    for step in range(13):
        ts = deploy_time + timedelta(minutes=step * 2)
        ramp = min(1.0, 0.45 + step * 0.08)
        cp = cfg["culprit_profile"]
        metrics_to_add.append(
            ServiceMetric(
                service_id=culprit.id,
                recorded_at=ts,
                p50_ms=round(cp["p50"] * ramp * rng.uniform(0.94, 1.06), 2),
                p95_ms=round(cp["p95"] * ramp * rng.uniform(0.94, 1.06), 2),
                p99_ms=round(cp["p99"] * ramp * rng.uniform(0.95, 1.08), 2),
                error_rate_pct=round(cp["err"] * ramp * rng.uniform(0.9, 1.1), 3),
                cpu_pct=round(min(99.5, cp["cpu"] * ramp * rng.uniform(0.96, 1.04)), 1),
                memory_pct=round(min(98.5, cp["mem"] * (0.85 + 0.15 * ramp)), 1),
                rps=round(cp["rps"] * rng.uniform(0.93, 1.07), 1),
            )
        )

        if cfg["victim_profile"] and alert_svc.id != culprit.id:
            vp = cfg["victim_profile"]
            metrics_to_add.append(
                ServiceMetric(
                    service_id=alert_svc.id,
                    recorded_at=ts + timedelta(seconds=30),
                    p50_ms=round(vp["p50"] * ramp * rng.uniform(0.94, 1.06), 2),
                    p95_ms=round(vp["p95"] * ramp * rng.uniform(0.94, 1.06), 2),
                    p99_ms=round(vp["p99"] * ramp * rng.uniform(0.95, 1.08), 2),
                    error_rate_pct=round(vp["err"] * ramp * rng.uniform(0.9, 1.1), 3),
                    cpu_pct=round(vp["cpu"] * rng.uniform(0.92, 1.08), 1),
                    memory_pct=round(vp["mem"] * rng.uniform(0.95, 1.05), 1),
                    rps=round(vp["rps"] * rng.uniform(0.93, 1.07), 1),
                )
            )

    db.add_all(metrics_to_add)

    max_inc_id = db.execute(select(func.max(Incident.id))).scalar() or 100
    inc_key = f"INC-2026-{max_inc_id + 1:04d}"

    incident = Incident(
        incident_key=inc_key,
        service_id=alert_svc.id,
        title=cfg["incident_title"],
        severity=cfg["severity"],
        status="open",
        started_at=deploy_time + timedelta(minutes=2),
        resolved_at=None,
        root_cause_summary="",
        resolution_action="",
        caused_by_deployment_id=deploy.id,
    )
    db.add(incident)
    db.commit()
    db.refresh(incident)

    return {
        "scenario": scenario,
        "incident_id": incident.id,
        "incident_key": incident.incident_key,
        "alert_service": alert_svc.name,
        "culprit_service": culprit.name,
        "severity": incident.severity,
        "commit_hash": deploy.commit_hash,
        "suggested_query": cfg["suggested_query"],
        "message": (
            f"Injected live {scenario} scenario: commit {deploy.commit_hash} deployed on "
            f"{culprit.name}, triggering active {incident.severity} alert {incident.incident_key} on {alert_svc.name}."
        ),
    }


def resolve_incident_and_learn(
    db: Session,
    incident_id: int,
    root_cause_summary: str,
    resolution_action: str,
    culprit_service: Optional[str] = None,
    mitigation_steps: Optional[List[str]] = None,
) -> Dict:
    """Close-loop episodic memory: resolve incident and publish verified RCA postmortem to pgvector."""
    incident = db.execute(select(Incident).where(Incident.id == incident_id)).scalar_one_or_none()
    if not incident:
        raise ValueError(f"Incident {incident_id} not found.")

    alert_service = db.execute(select(Service).where(Service.id == incident.service_id)).scalar_one()
    target_service_name = culprit_service or alert_service.name

    now = datetime.now(timezone.utc)
    incident.status = "resolved"
    incident.resolved_at = now
    incident.root_cause_summary = root_cause_summary
    incident.resolution_action = resolution_action
    db.commit()

    pm_doc_id = f"PM-2026-{incident.id:04d}"
    steps_formatted = "\n".join(f"- {s}" for s in (mitigation_steps or [resolution_action]))
    postmortem_body = (
        f"Postmortem {pm_doc_id} for Incident {incident.incident_key} ({incident.severity}).\n"
        f"Alerting Victim Service: {alert_service.name}\n"
        f"Verified Culprit Service: {target_service_name}\n"
        f"Incident Title: {incident.title}\n"
        f"Root Cause Summary: {root_cause_summary}\n"
        f"Resolution Action: {resolution_action}\n"
        f"Verified Mitigation & Runbook Steps:\n{steps_formatted}\n"
        f"Resolved At: {now.isoformat()}"
    )

    chunks_created = ingest_document(
        db=db,
        doc_id=pm_doc_id,
        doc_type="postmortem",
        service_name=target_service_name,
        severity=incident.severity,
        title=f"[{pm_doc_id}] {incident.title}",
        content=postmortem_body,
        source_url=f"https://internal.incidentiq.local/postmortems/{pm_doc_id}",
    )

    return {
        "incident_id": incident.id,
        "incident_key": incident.incident_key,
        "status": incident.status,
        "postmortem_doc_id": pm_doc_id,
        "chunks_indexed": chunks_created,
        "message": (
            f"Incident {incident.incident_key} marked resolved and published to episodic memory as {pm_doc_id} "
            f"({chunks_created} embedded chunk(s))."
        ),
    }
