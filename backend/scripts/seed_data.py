from __future__ import annotations

import argparse
import math
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, func, select

from app.database import SessionLocal, init_db
from app.embeddings import embed_texts
from app.models import (
    Deployment,
    Incident,
    KnowledgeChunk,
    Service,
    ServiceDependency,
    ServiceMetric,
)

SERVICES_SPEC = [
    ("checkout-api", "critical", "checkout-core", "https://github.com/acme/checkout-api", 220.0),
    ("payment-service", "critical", "payments-platform", "https://github.com/acme/payment-service", 180.0),
    ("auth-service", "critical", "identity-sec", "https://github.com/acme/auth-service", 95.0),
    ("order-worker", "high", "fulfillment-eng", "https://github.com/acme/order-worker", 350.0),
    ("search-indexer", "medium", "discovery-ml", "https://github.com/acme/search-indexer", 280.0),
    ("notification-gateway", "medium", "comms-infra", "https://github.com/acme/notification-gateway", 300.0),
]

DEPENDENCIES_SPEC = [
    ("checkout-api", "payment-service", "sync_http", "hard"),
    ("checkout-api", "auth-service", "grpc", "hard"),
    ("checkout-api", "search-indexer", "sync_http", "soft"),
    ("order-worker", "payment-service", "grpc", "hard"),
    ("order-worker", "notification-gateway", "kafka_async", "soft"),
    ("payment-service", "auth-service", "grpc", "hard"),
]

# (hours_ago, duration_mins, culprit_svc, victim_svcs, commit_hash, err_code, p99_mult, err_peak, sev, title, resolution)
OUTAGE_EVENTS = [
    (6, 90, "payment-service", ["checkout-api", "order-worker"], "8f2a1c9", "ERR_CONN_RESET / POOL_EXHAUSTED", 4.6, 14.8, "SEV1", "Cascading 504 Gateway Timeouts on checkout-api due to payment-service HikariCP pool leak", "Rollback payment-service commit 8f2a1c9 and restore maxPoolSize=64"),
    (18, 70, "search-indexer", [], "3d91b4e", "LUCENE_MERGE_STALL / CPU_THROTTLED", 3.8, 6.2, "SEV2", "search-indexer CPU saturation and query p99 latency spike after analyzer schema rollout", "Rollback search-indexer commit 3d91b4e and pause background segment merge"),
    (38, 60, "auth-service", ["checkout-api", "payment-service"], "c71e09a", "REDIS_OOM_EVICTION / JWT_TIMEOUT", 4.2, 11.4, "SEV1", "auth-service Redis session eviction storm causing upstream gRPC DEADLINE_EXCEEDED", "Rollback auth-service commit c71e09a and flush stale session keys"),
    (62, 80, "payment-service", ["checkout-api"], "91a4f22", "STRIPE_WEBHOOK_LOCK_CONTENTION", 3.5, 8.9, "SEV2", "payment-service row-level lock contention during ledger settlement batch", "Rollback payment-service commit 91a4f22 and enable SKIP LOCKED"),
    (88, 55, "notification-gateway", ["order-worker"], "5e20d8b", "KAFKA_CONSUMER_LAG_SPIKE", 3.1, 5.4, "SEV3", "notification-gateway SMTP thread starvation backing up order-worker Kafka partition", "Rollback notification-gateway commit 5e20d8b and scale consumer group"),
    (114, 75, "auth-service", ["checkout-api"], "a44c81f", "JWKS_KEY_ROTATION_CACHE_MISS", 3.9, 9.7, "SEV1", "auth-service uncached JWKS fetch storm saturating outbound TLS sockets", "Rollback auth-service commit a44c81f and re-enable 300s local JWKS cache"),
    (142, 65, "checkout-api", [], "6b83e10", "CART_SERIALIZATION_OOM", 3.3, 7.1, "SEV2", "checkout-api heap pressure and GC pause spike on multi-item cart hydration", "Rollback checkout-api commit 6b83e10 and cap payload hydration depth"),
    (170, 90, "payment-service", ["checkout-api", "order-worker"], "d02f77c", "TLS_HANDSHAKE_TIMEOUT", 4.4, 13.2, "SEV1", "payment-service mTLS session ticket disablement causing cascading checkout 502s", "Rollback payment-service commit d02f77c to re-enable TLS session resumption"),
    (205, 60, "order-worker", [], "1f99a3d", "SQS_VISIBILITY_DEADLOCK", 3.4, 6.8, "SEV2", "order-worker idempotency mutex deadlock during retry storm", "Rollback order-worker commit 1f99a3d and drain DLQ"),
    (238, 70, "search-indexer", ["checkout-api"], "7c54b21", "ES_CIRCUIT_BREAKER_TRIP", 3.6, 7.9, "SEV2", "search-indexer fielddata circuit breaker tripping autocomplete requests", "Rollback search-indexer commit 7c54b21 and switch to doc_values"),
    (276, 85, "auth-service", ["checkout-api", "payment-service"], "e81d60a", "PG_CONNECTION_SATURATION", 4.1, 10.5, "SEV1", "auth-service PgBouncer transaction mode mismatch exhausting Postgres slots", "Rollback auth-service commit e81d60a and restore session pooling"),
    (310, 60, "notification-gateway", [], "2b67c94", "WEBHOOK_RETRY_AMPLIFICATION", 3.2, 5.9, "SEV3", "notification-gateway exponential backoff bug causing outbound socket exhaustion", "Rollback notification-gateway commit 2b67c94"),
]


def _seed_topology_and_deployments(db, rng: random.Random, now: datetime):
    svc_map: dict[str, Service] = {}
    for name, tier, team, repo, sla in SERVICES_SPEC:
        svc = Service(name=name, tier=tier, owner_team=team, repo_url=repo, sla_p99_ms=sla)
        db.add(svc)
        db.flush()
        svc_map[name] = svc

    for up, down, dep_type, crit in DEPENDENCIES_SPEC:
        db.add(
            ServiceDependency(
                upstream_service_id=svc_map[up].id,
                downstream_service_id=svc_map[down].id,
                dependency_type=dep_type,
                criticality=crit,
            )
        )

    authors = ["alice.chen", "rohan.sharma", "maya.lin", "devon.brooks", "priya.patel", "liam.oconnor"]
    culprit_dep_by_event: dict[int, Deployment] = {}

    for idx, ev in enumerate(OUTAGE_EVENTS):
        hrs_ago, _, culprit_svc, _, commit_hash, err_code, _, _, _, title, _ = ev
        deployed_at = now - timedelta(hours=hrs_ago, minutes=12)
        dep = Deployment(
            service_id=svc_map[culprit_svc].id,
            commit_hash=commit_hash,
            pr_number=1400 + idx * 7,
            author=authors[idx % len(authors)],
            summary=f"feat({culprit_svc}): update runtime config and connection handling ({err_code.split('/')[0].strip()})",
            rollback_command=f"kubectl rollout undo deployment/{culprit_svc} -n prod --to-revision={42 + idx}",
            deployed_at=deployed_at,
            status="success" if idx < 2 else "rolled_back",
        )
        db.add(dep)
        db.flush()
        culprit_dep_by_event[idx] = dep

    # Add 115 routine healthy deployments across 14 days so total >= 125
    svc_names = list(svc_map.keys())
    for i in range(115):
        s_name = svc_names[i % len(svc_names)]
        chash = f"{rng.getrandbits(28):07x}"
        dep_time = now - timedelta(minutes=rng.randint(25, 14 * 24 * 60))
        db.add(
            Deployment(
                service_id=svc_map[s_name].id,
                commit_hash=chash,
                pr_number=1000 + i,
                author=authors[i % len(authors)],
                summary=f"chore({s_name}): routine dependency bump and telemetry tags #{1000 + i}",
                rollback_command=f"kubectl rollout undo deployment/{s_name} -n prod",
                deployed_at=dep_time,
                status="success",
            )
        )

    db.commit()
    return svc_map, culprit_dep_by_event


def _seed_metrics_and_incidents(db, rng: random.Random, now: datetime, svc_map: dict[str, Service], culprit_deps: dict[int, Deployment]):
    # Build quick lookup of outage windows per service
    windows_by_svc: dict[str, list[tuple[datetime, datetime, float, float]]] = {k: [] for k in svc_map}
    for hrs_ago, dur_mins, culprit, victims, _, _, p99_mult, err_peak, _, _, _ in OUTAGE_EVENTS:
        start_t = now - timedelta(hours=hrs_ago)
        end_t = start_t + timedelta(minutes=dur_mins)
        windows_by_svc[culprit].append((start_t, end_t, p99_mult, err_peak))
        for v_idx, victim in enumerate(victims):
            cascade_factor = 0.82 - (v_idx * 0.1)
            windows_by_svc[victim].append(
                (start_t + timedelta(minutes=4), end_t, max(2.6, p99_mult * cascade_factor), round(err_peak * cascade_factor, 2))
            )

    # 14 days at 2-minute intervals = 10,080 timestamps * 6 services = 60,480 rows
    total_steps = 14 * 24 * 30
    start_ts = now - timedelta(minutes=total_steps * 2)
    batch: list[dict] = []

    for s_name, svc in svc_map.items():
        base_p99 = svc.sla_p99_ms * 0.45
        svc_windows = windows_by_svc[s_name]
        for step in range(total_steps):
            ts = start_ts + timedelta(minutes=step * 2)
            diurnal = 1.0 + 0.22 * math.sin((ts.hour / 24.0) * 2 * math.pi - 1.2)
            p99 = base_p99 * diurnal * rng.uniform(0.92, 1.08)
            err = 0.18 * diurnal * rng.uniform(0.7, 1.3)
            cpu = 36.0 * diurnal + rng.uniform(-3.0, 3.0)
            mem = 51.0 + (step % 360) * 0.02 + rng.uniform(-1.5, 1.5)
            rps = 420.0 * diurnal + rng.uniform(-25.0, 25.0)

            for w_start, w_end, mult, e_peak in svc_windows:
                if w_start <= ts <= w_end:
                    p99 = base_p99 * mult * rng.uniform(0.9, 1.15)
                    err = e_peak * rng.uniform(0.85, 1.12)
                    cpu = min(98.5, cpu * 1.85)
                    mem = min(95.0, mem * 1.35)
                    break

            batch.append(
                {
                    "service_id": svc.id,
                    "recorded_at": ts,
                    "p50_ms": round(p99 * 0.34, 2),
                    "p95_ms": round(p99 * 0.76, 2),
                    "p99_ms": round(p99, 2),
                    "error_rate_pct": round(err, 3),
                    "cpu_pct": round(cpu, 2),
                    "memory_pct": round(mem, 2),
                    "rps": round(rps, 1),
                }
            )
            if len(batch) >= 10000:
                db.bulk_insert_mappings(ServiceMetric, batch)
                batch.clear()

    if batch:
        db.bulk_insert_mappings(ServiceMetric, batch)

    # Seed 35 incidents: first 2 are active OPEN incidents (including cascading checkout-api -> payment-service)
    inc_counter = 101
    for idx, ev in enumerate(OUTAGE_EVENTS):
        hrs_ago, dur_mins, culprit, victims, commit_hash, err_code, _, _, sev, title, resolution = ev
        started_at = now - timedelta(hours=hrs_ago)
        alert_svc = victims[0] if victims else culprit
        is_open = idx in (0, 1)
        db.add(
            Incident(
                incident_key=f"INC-2026-0{inc_counter}",
                service_id=svc_map[alert_svc].id,
                title=title,
                severity=sev,
                status="open" if is_open else "resolved",
                started_at=started_at,
                resolved_at=None if is_open else (started_at + timedelta(minutes=dur_mins)),
                root_cause_summary="" if is_open else f"Root culprit {culprit} commit {commit_hash} ({err_code}).",
                resolution_action="" if is_open else resolution,
                caused_by_deployment_id=culprit_deps[idx].id,
            )
        )
        inc_counter += 1

    # Add 23 historical resolved incidents so total == 35
    svc_names = list(svc_map.keys())
    for j in range(23):
        s_name = svc_names[j % len(svc_names)]
        st = now - timedelta(days=rng.randint(2, 13), hours=rng.randint(1, 20))
        db.add(
            Incident(
                incident_key=f"INC-2026-0{inc_counter}",
                service_id=svc_map[s_name].id,
                title=f"Transient latency degradation on {s_name} cluster #{j + 1}",
                severity="SEV3" if j % 2 == 0 else "SEV2",
                status="resolved",
                started_at=st,
                resolved_at=st + timedelta(minutes=35),
                root_cause_summary=f"Autoscaler lag and connection churn on {s_name}.",
                resolution_action=f"Scaled replica set and recycled pods on {s_name}.",
            )
        )
        inc_counter += 1
    db.commit()


def _seed_knowledge_base(db, rng: random.Random) -> int:
    docs: list[tuple[str, str, str, str | None, str, str, str]] = []

    # High-signal postmortems & runbooks directly matching outage signatures
    for idx, ev in enumerate(OUTAGE_EVENTS):
        _, _, culprit, victims, commit_hash, err_code, p99_mult, err_peak, sev, title, resolution = ev
        pm_id = f"PM-2025-{300 + idx}"
        rb_id = f"RB-{culprit.split('-')[0].upper()}-{100 + idx}"
        blast = f"Cascades into upstream {', '.join(victims)} causing 504/DEADLINE_EXCEEDED alerts." if victims else "Isolated to service boundary."
        docs.append((
            pm_id, "postmortem", culprit, sev,
            f"[{pm_id}] Prior Incident: {title}",
            f"Root Cause: Deployment {commit_hash} on {culprit} triggered {err_code}, driving p99 latency {p99_mult}x above baseline and {err_peak}% error rate. Blast Radius: {blast} Immediate Mitigation: {resolution}.",
            f"https://internal.incidentiq.local/postmortems/{pm_id}",
        ))
        docs.append((
            rb_id, "runbook", culprit, sev,
            f"[{rb_id}] Runbook: Mitigating {err_code} on {culprit}",
            f"Detection Signature: Elevated {err_code} logs alongside Z-score > 3.0 spike on {culprit}. {blast} Step 1: Verify downstream health before rolling back upstream victims. Step 2: Execute `{resolution}` and confirm p99 returns below SLA within 6 minutes.",
            f"https://internal.incidentiq.local/runbooks/{rb_id}",
        ))

    # Expand to 520+ realistic engineering chunks (PR descriptions, runbooks, postmortems)
    templates = [
        ("pr_description", None, "PR-{num}", "PR #{num}: Connection pool, timeout budget, and circuit-breaker tuning for {svc}",
         "Pull request #{num} updates gRPC/HTTP client keepalive intervals, retry backoff jitter, and connection pool bounds on {svc}. When downstream latency spikes, improperly tuned pool sizes trigger POOL_EXHAUSTED and ERR_CONN_RESET cascades. Rollback via `kubectl rollout undo deployment/{svc} -n prod`."),
        ("runbook", "SEV2", "RB-{num}", "Runbook RB-{num}: Diagnosing p99 tail latency and saturation on {svc}",
         "Standard operating procedure RB-{num} for {svc}: Check rolling 7-day Z-score baseline first. If {svc} has no recent deploy, traverse downstream dependencies in service_dependencies to separate upstream victims from the root culprit service before mutating production state."),
        ("postmortem", "SEV1", "PM-{num}", "Postmortem PM-{num}: Cascading dependency timeout analysis involving {svc}",
         "During incident PM-{num}, alerts fired first on upstream edge gateways while the true fault originated in {svc}. Hard synchronous dependencies propagate saturation within 4 minutes. Verified fix required rolling back the offending commit on {svc} rather than scaling edge pods."),
    ]
    svc_names = [s[0] for s in SERVICES_SPEC]
    counter = 500
    while len(docs) < 525:
        svc = svc_names[counter % len(svc_names)]
        dtype, sev, id_fmt, title_fmt, body_fmt = templates[counter % len(templates)]
        doc_id = id_fmt.format(num=counter)
        docs.append((
            doc_id, dtype, svc, sev,
            title_fmt.format(num=counter, svc=svc),
            body_fmt.format(num=counter, svc=svc),
            f"https://internal.incidentiq.local/docs/{doc_id.lower()}",
        ))
        counter += 1

    texts = [f"{d[4]}\n{d[5]}" for d in docs]
    vectors = embed_texts(texts, batch_size=64)

    chunk_rows = [
        KnowledgeChunk(
            doc_id=d[0],
            doc_type=d[1],
            service_name=d[2],
            severity=d[3],
            title=d[4],
            content=d[5],
            source_url=d[6],
            embedding=vec,
        )
        for d, vec in zip(docs, vectors)
    ]
    db.add_all(chunk_rows)
    db.commit()
    return len(chunk_rows)


def seed_all(reset: bool = False) -> None:
    init_db()
    rng = random.Random(42)
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    try:
        existing_services = db.execute(select(func.count(Service.id))).scalar_one() or 0
        if existing_services > 0 and not reset:
            print("Database already seeded. Use --reset to wipe and re-seed.")
            return

        if reset:
            print("Resetting existing tables...")
            for model in (KnowledgeChunk, Incident, ServiceMetric, Deployment, ServiceDependency, Service):
                db.execute(delete(model))
            db.commit()

        print("1/3 Seeding services, dependency topology, and deployments...")
        svc_map, culprit_deps = _seed_topology_and_deployments(db, rng, now)

        print("2/3 Seeding 60,480 telemetry points and 35 incidents...")
        _seed_metrics_and_incidents(db, rng, now, svc_map, culprit_deps)

        print("3/3 Embedding and indexing 525 knowledge chunks via ONNX fastembed...")
        n_chunks = _seed_knowledge_base(db, rng)
        print(f"Seed complete: 6 services, 60,480 metrics, 127 deployments, 35 incidents, {n_chunks} knowledge chunks.")
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed IncidentIQ PostgreSQL + pgvector database.")
    parser.add_argument("--reset", action="store_true", help="Drop existing rows before seeding.")
    args = parser.parse_args()
    seed_all(reset=args.reset)
