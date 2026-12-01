from datetime import timedelta
from typing import Any, Dict, List, Optional

import numpy as np
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.models import Deployment, Service, ServiceDependency, ServiceMetric


def _reference_now(db: Session):
    latest = db.execute(select(func.max(ServiceMetric.recorded_at))).scalar()
    return latest


def detect_anomalies(
    db: Session,
    service_name: str,
    lookback_hours: int = 24,
    hours_ago: Optional[int] = None,
) -> Dict[str, Any]:
    """Compute rolling trimmed baseline mean/std and detect contiguous Z-score spikes (z > 3.0)."""
    service = db.execute(select(Service).where(Service.name == service_name)).scalar_one_or_none()
    if not service:
        return {"error": f"Unknown service '{service_name}'", "anomalous": False}

    ref_now = _reference_now(db)
    if ref_now is None:
        return {"service_name": service_name, "anomalous": False, "reason": "No telemetry available."}

    baseline_days = 14 if (hours_ago is not None and hours_ago > 120) else 7
    baseline_start = ref_now - timedelta(days=baseline_days)

    if hours_ago is not None and hours_ago > 0:
        half_win = min(max(lookback_hours // 2, 3), 6)
        target_center = ref_now - timedelta(hours=hours_ago)
        window_start = target_center - timedelta(hours=half_win)
        window_end = min(ref_now, target_center + timedelta(hours=half_win))
        if window_start < baseline_start:
            baseline_start = window_start - timedelta(days=3)
    else:
        window_start = ref_now - timedelta(hours=lookback_hours)
        window_end = ref_now

    rows = db.execute(
        select(
            ServiceMetric.recorded_at,
            ServiceMetric.p99_ms,
            ServiceMetric.error_rate_pct,
            ServiceMetric.cpu_pct,
            ServiceMetric.memory_pct,
            ServiceMetric.rps,
        )
        .where(
            ServiceMetric.service_id == service.id,
            ServiceMetric.recorded_at >= baseline_start,
            ServiceMetric.recorded_at <= ref_now,
        )
        .order_by(ServiceMetric.recorded_at.asc())
    ).all()

    if len(rows) < 20:
        return {"service_name": service_name, "anomalous": False, "reason": "Insufficient metric history."}

    baseline_rows = [r for r in rows if r.recorded_at < window_start or r.recorded_at > window_end]
    if len(baseline_rows) < 20:
        baseline_rows = rows[: max(20, len(rows) // 2)]

    recent_rows = [r for r in rows if window_start <= r.recorded_at <= window_end]
    if not recent_rows:
        recent_rows = rows[-30:]

    base_p99 = np.array([r.p99_ms for r in baseline_rows], dtype=np.float64)
    base_err = np.array([r.error_rate_pct for r in baseline_rows], dtype=np.float64)

    # Use trimmed/IQR-stabilized baseline so historical outages don't inflate std
    q75_p99 = np.percentile(base_p99, 85)
    clean_p99 = base_p99[base_p99 <= q75_p99] if np.sum(base_p99 <= q75_p99) >= 10 else base_p99
    mean_p99 = float(np.mean(clean_p99))
    std_p99 = float(max(np.std(clean_p99), 5.0))

    q85_err = np.percentile(base_err, 85)
    clean_err = base_err[base_err <= q85_err] if np.sum(base_err <= q85_err) >= 10 else base_err
    mean_err = float(np.mean(clean_err))
    std_err = float(max(np.std(clean_err), 0.15))

    spikes = []
    for r in recent_rows:
        z_p99 = (r.p99_ms - mean_p99) / std_p99
        z_err = (r.error_rate_pct - mean_err) / std_err
        z_max = max(z_p99, z_err)
        if z_max > 3.0:
            spikes.append((r, z_p99, z_err, z_max))

    # Check deployments on this service within the inspected window
    deploy_start = window_start - timedelta(hours=6) if hours_ago else window_start
    recent_deploys = db.execute(
        select(Deployment)
        .where(
            Deployment.service_id == service.id,
            Deployment.deployed_at >= deploy_start,
            Deployment.deployed_at <= window_end,
        )
        .order_by(desc(Deployment.deployed_at))
    ).scalars().all()

    deploy_list = [
        {
            "deployment_id": d.id,
            "commit_hash": d.commit_hash,
            "pr_number": d.pr_number,
            "author": d.author,
            "summary": d.summary,
            "rollback_command": d.rollback_command,
            "deployed_at": d.deployed_at.isoformat(),
            "status": d.status,
        }
        for d in recent_deploys
    ]

    if not spikes:
        latest_r = recent_rows[-1]
        return {
            "service_name": service_name,
            "tier": service.tier,
            "sla_p99_ms": service.sla_p99_ms,
            "window_hours_ago": hours_ago,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "anomalous": False,
            "baseline_p99_ms": round(mean_p99, 2),
            "current_p99_ms": round(float(latest_r.p99_ms), 2),
            "baseline_error_rate_pct": round(mean_err, 3),
            "current_error_rate_pct": round(float(latest_r.error_rate_pct), 3),
            "max_z_score": 0.0,
            "recent_deployments": deploy_list,
        }

    # Group contiguous spike points into clusters
    clusters: List[List[Any]] = [[spikes[0]]]
    for item in spikes[1:]:
        prev_ts = clusters[-1][-1][0].recorded_at
        curr_ts = item[0].recorded_at
        if (curr_ts - prev_ts) <= timedelta(minutes=10):
            clusters[-1].append(item)
        else:
            clusters.append([item])

    # For historical windows pick the peak spike cluster; for live queries pick the most recent cluster
    if hours_ago is not None and hours_ago > 0:
        active_cluster = max(clusters, key=lambda c: max(x[3] for x in c))
    else:
        active_cluster = clusters[-1]

    spike_started_at = active_cluster[0][0].recorded_at
    spike_ended_at = active_cluster[-1][0].recorded_at
    peak_item = max(active_cluster, key=lambda x: x[3])
    peak_p99 = max(x[0].p99_ms for x in active_cluster)
    peak_err = max(x[0].error_rate_pct for x in active_cluster)
    peak_cpu = max(x[0].cpu_pct for x in active_cluster)
    peak_mem = max(x[0].memory_pct for x in active_cluster)
    delta_pct = ((peak_p99 - mean_p99) / max(mean_p99, 1.0)) * 100.0

    still_active = (ref_now - spike_ended_at) <= timedelta(minutes=6)

    return {
        "service_name": service_name,
        "tier": service.tier,
        "sla_p99_ms": service.sla_p99_ms,
        "window_hours_ago": hours_ago,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "anomalous": True,
        "still_active": still_active,
        "spike_started_at": spike_started_at.isoformat(),
        "spike_latest_at": spike_ended_at.isoformat(),
        "baseline_p99_ms": round(mean_p99, 2),
        "peak_p99_ms": round(float(peak_p99), 2),
        "delta_pct": round(float(delta_pct), 1),
        "baseline_error_rate_pct": round(mean_err, 3),
        "peak_error_rate_pct": round(float(peak_err), 3),
        "peak_cpu_pct": round(float(peak_cpu), 1),
        "peak_memory_pct": round(float(peak_mem), 1),
        "z_score": round(float(peak_item[3]), 2),
        "recent_deployments": deploy_list,
    }


def trace_dependencies(
    db: Session,
    service_name: str,
    lookback_hours: int = 6,
    hours_ago: Optional[int] = None,
) -> Dict[str, Any]:
    """Traverse downstream service dependencies to separate upstream victims from root culprits."""
    root = db.execute(select(Service).where(Service.name == service_name)).scalar_one_or_none()
    if not root:
        return {"error": f"Unknown service '{service_name}'", "edges": []}

    all_services = {s.id: s for s in db.execute(select(Service)).scalars().all()}
    all_deps = db.execute(select(ServiceDependency)).scalars().all()

    adjacency: Dict[int, List[ServiceDependency]] = {}
    for dep in all_deps:
        adjacency.setdefault(dep.upstream_service_id, []).append(dep)

    visited = set()
    edges: List[Dict[str, Any]] = []
    anomalous_downstreams: List[Dict[str, Any]] = []

    def dfs(curr_id: int) -> None:
        if curr_id in visited:
            return
        visited.add(curr_id)
        for dep in adjacency.get(curr_id, []):
            up_svc = all_services[dep.upstream_service_id]
            down_svc = all_services[dep.downstream_service_id]
            diag = detect_anomalies(
                db,
                down_svc.name,
                lookback_hours=lookback_hours,
                hours_ago=hours_ago,
            )
            recent_deploys = diag.get("recent_deployments", [])
            top_deploy = recent_deploys[0] if recent_deploys else None

            edge_info = {
                "upstream_service": up_svc.name,
                "downstream_service": down_svc.name,
                "dependency_type": dep.dependency_type,
                "criticality": dep.criticality,
                "downstream_anomalous": bool(diag.get("anomalous")),
                "downstream_still_active": bool(diag.get("still_active", False)),
                "downstream_spike_started_at": diag.get("spike_started_at"),
                "downstream_peak_p99_ms": diag.get("peak_p99_ms"),
                "downstream_peak_error_pct": diag.get("peak_error_rate_pct"),
                "downstream_z_score": diag.get("z_score", 0.0),
                "recent_commit_hash": top_deploy["commit_hash"] if top_deploy else None,
                "recent_deployment": top_deploy,
            }
            edges.append(edge_info)

            if diag.get("anomalous"):
                anomalous_downstreams.append(
                    {
                        "service_name": down_svc.name,
                        "dependency_type": dep.dependency_type,
                        "criticality": dep.criticality,
                        "spike_started_at": diag.get("spike_started_at"),
                        "peak_p99_ms": diag.get("peak_p99_ms"),
                        "peak_error_rate_pct": diag.get("peak_error_rate_pct"),
                        "z_score": diag.get("z_score"),
                        "recent_deployments": recent_deploys,
                    }
                )
            dfs(down_svc.id)

    dfs(root.id)

    root_diag = detect_anomalies(
        db,
        service_name,
        lookback_hours=lookback_hours,
        hours_ago=hours_ago,
    )
    is_victim = bool(anomalous_downstreams) and not root_diag.get("recent_deployments")

    return {
        "queried_service": service_name,
        "window_hours_ago": hours_ago,
        "queried_service_has_local_deploy": bool(root_diag.get("recent_deployments")),
        "likely_victim_of_downstream": is_victim,
        "edges": edges,
        "anomalous_downstreams": anomalous_downstreams,
    }
