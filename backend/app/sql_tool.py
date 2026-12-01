import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import sqlglot
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from sqlglot import exp

from app.llm import get_llm
from app.models import Deployment, Service, ServiceMetric


COMPACT_SCHEMA_DDL = """
PostgreSQL Schema (READ-ONLY):
1. services(id PK, name UNIQUE, tier, owner_team, repo_url, sla_p99_ms)
   Valid services.name: 'checkout-api', 'payment-service', 'auth-service', 'order-worker', 'search-indexer', 'notification-gateway'
   Valid services.tier: 'critical', 'high', 'medium'
2. service_dependencies(id PK, upstream_service_id FK->services.id, downstream_service_id FK->services.id, dependency_type, criticality)
   Valid dependency_type: 'sync_http', 'grpc', 'redis_cache', 'kafka_async'
3. deployments(id PK, service_id FK->services.id, commit_hash, pr_number, author, summary, rollback_command, deployed_at TIMESTAMPTZ, status)
   Valid deployments.status: 'success', 'rolled_back', 'failed'
4. service_metrics(id PK, service_id FK->services.id, recorded_at TIMESTAMPTZ, p50_ms, p95_ms, p99_ms, error_rate_pct, cpu_pct, memory_pct, rps)
5. incidents(id PK, incident_key UNIQUE, service_id FK->services.id, title, severity, status, started_at TIMESTAMPTZ, resolved_at TIMESTAMPTZ, root_cause_summary, resolution_action, caused_by_deployment_id FK->deployments.id)
   Valid incidents.severity: 'SEV1', 'SEV2', 'SEV3'
   Valid incidents.status: 'open', 'mitigated', 'resolved'
"""

FORBIDDEN_AST_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.Command,
    exp.Copy,
    exp.Grant,
    exp.Revoke,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
)

FORBIDDEN_FUNCTIONS = {
    "pg_sleep",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "pg_reload_conf",
    "pg_read_file",
    "pg_ls_dir",
    "lo_import",
    "lo_export",
    "dblink",
}


class GeneratedSqlOutput(BaseModel):
    sql: str = Field(description="Valid PostgreSQL SELECT query only. No markdown fences.")
    explanation: str = Field(description="One-sentence summary of what the SQL computes.")


def validate_and_sanitize_sql(raw_sql: str, max_limit: int = 100) -> Tuple[bool, str]:
    """Parse SQL with sqlglot AST and enforce strict read-only + LIMIT 100 invariants."""
    cleaned = raw_sql.strip()
    cleaned = re.sub(r"^```(?:sql)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    cleaned = cleaned.rstrip(";").strip()

    if not cleaned:
        return False, "Empty SQL query."

    try:
        statements = sqlglot.parse(cleaned, read="postgres")
    except Exception as exc:
        return False, f"SQL syntax parse error: {exc}"

    if len(statements) != 1 or statements[0] is None:
        return False, "Multi-statement queries are forbidden; provide exactly one SELECT statement."

    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Subquery)):
        return False, f"Only SELECT/UNION queries are allowed; got {type(tree).__name__}."

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_AST_TYPES):
            return False, f"Forbidden SQL operation detected: {type(node).__name__}."
        if isinstance(node, exp.Anonymous):
            fn_name = (node.name or "").lower()
            if fn_name in FORBIDDEN_FUNCTIONS:
                return False, f"Forbidden system function detected: {fn_name}."
        if isinstance(node, exp.Func):
            fn_name = node.sql_name().lower()
            if fn_name in FORBIDDEN_FUNCTIONS:
                return False, f"Forbidden system function detected: {fn_name}."

    # Enforce hard LIMIT <= 100 on outer Select
    if isinstance(tree, exp.Select):
        existing_limit = tree.args.get("limit")
        if existing_limit is None:
            tree = tree.limit(max_limit)
        else:
            try:
                val = int(existing_limit.expression.name)
                if val > max_limit:
                    tree = tree.limit(max_limit)
            except Exception:
                tree = tree.limit(max_limit)
        sanitized = tree.sql(dialect="postgres")
    else:
        sanitized = f"SELECT * FROM ({tree.sql(dialect='postgres')}) AS _q LIMIT {max_limit}"

    return True, sanitized


def _get_reference_clock(db: Session) -> datetime:
    latest = db.execute(select(func.max(ServiceMetric.recorded_at))).scalar()
    return latest or datetime.now(timezone.utc)


def run_text_to_sql(
    db: Session,
    question: str,
    max_retries: int = 2,
) -> Dict[str, Any]:
    """Generate, AST-validate, and execute read-only Postgres SQL with up to 2 self-correction retries."""
    ref_clock = _get_reference_clock(db)
    llm = get_llm(temperature=0.0).with_structured_output(GeneratedSqlOutput)

    attempts: List[Dict[str, Any]] = []
    last_error: Optional[str] = None
    last_sql: Optional[str] = None

    for attempt_idx in range(1, max_retries + 2):
        if attempt_idx == 1:
            prompt = (
                f"{COMPACT_SCHEMA_DDL}\n"
                f"Reference Database Clock (NOW): {ref_clock.isoformat()}\n"
                "Always anchor relative time windows ('last 24 hours', 'past 2 hours', 'last night') "
                f"relative to TIMESTAMP WITH TIME ZONE '{ref_clock.isoformat()}'.\n"
                "Write a single clean PostgreSQL SELECT query (never mutate data, never use pg_sleep) "
                "to answer the SRE question below.\n\n"
                f"Question: {question}"
            )
        else:
            prompt = (
                f"{COMPACT_SCHEMA_DDL}\n"
                f"Reference Database Clock (NOW): {ref_clock.isoformat()}\n"
                f"Your previous SQL failed validation or execution.\n"
                f"Failed SQL:\n{last_sql}\n\n"
                f"Exact Error:\n{last_error}\n\n"
                f"Fix the SQL query so it is valid PostgreSQL SELECT-only syntax answering: {question}"
            )

        generated: GeneratedSqlOutput = llm.invoke(prompt)
        raw_sql = generated.sql
        is_valid, validated_or_err = validate_and_sanitize_sql(raw_sql)

        if not is_valid:
            last_sql = raw_sql
            last_error = validated_or_err
            attempts.append(
                {
                    "attempt": attempt_idx,
                    "sql": raw_sql,
                    "status": "ast_rejected",
                    "error": validated_or_err,
                }
            )
            continue

        safe_sql = validated_or_err
        try:
            with db.begin_nested():
                db.execute(text("SET LOCAL TRANSACTION READ ONLY;"))
                db.execute(text("SET LOCAL statement_timeout = '5000ms';"))
                result = db.execute(text(safe_sql))
                columns = list(result.keys())
                raw_rows = result.fetchall()

            rows: List[Dict[str, Any]] = []
            for r in raw_rows:
                row_dict: Dict[str, Any] = {}
                for col, val in zip(columns, r):
                    if isinstance(val, datetime):
                        row_dict[col] = val.isoformat()
                    elif isinstance(val, float):
                        row_dict[col] = round(val, 4)
                    else:
                        row_dict[col] = val
                rows.append(row_dict)

            attempts.append(
                {
                    "attempt": attempt_idx,
                    "sql": safe_sql,
                    "status": "success",
                    "row_count": len(rows),
                }
            )
            return {
                "success": True,
                "sql": safe_sql,
                "explanation": generated.explanation,
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "self_corrected": attempt_idx > 1,
                "attempts": attempts,
            }
        except Exception as exc:
            last_sql = safe_sql
            last_error = str(exc).splitlines()[0]
            attempts.append(
                {
                    "attempt": attempt_idx,
                    "sql": safe_sql,
                    "status": "execution_error",
                    "error": last_error,
                }
            )

    return {
        "success": False,
        "sql": last_sql,
        "error": last_error,
        "rows": [],
        "row_count": 0,
        "self_corrected": False,
        "attempts": attempts,
    }


def fetch_timeseries_and_markers(
    db: Session,
    service_names: List[str],
    hours: int = 8,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Fetch chart telemetry and correlated deployment markers for UI visualization."""
    unique_names = list(dict.fromkeys([s for s in service_names if s]))
    if not unique_names:
        unique_names = ["checkout-api", "payment-service"]

    services = db.execute(select(Service).where(Service.name.in_(unique_names))).scalars().all()
    if not services:
        return [], []

    id_to_name = {s.id: s.name for s in services}
    svc_ids = list(id_to_name.keys())

    ref_clock = _get_reference_clock(db)
    from datetime import timedelta

    start_ts = ref_clock - timedelta(hours=hours)

    metric_rows = db.execute(
        select(ServiceMetric)
        .where(
            ServiceMetric.service_id.in_(svc_ids),
            ServiceMetric.recorded_at >= start_ts,
            ServiceMetric.recorded_at <= ref_clock,
        )
        .order_by(ServiceMetric.recorded_at.asc())
    ).scalars().all()

    chart_data = [
        {
            "recorded_at": m.recorded_at.isoformat(),
            "service_name": id_to_name[m.service_id],
            "p99_ms": round(float(m.p99_ms), 2),
            "error_rate_pct": round(float(m.error_rate_pct), 3),
            "cpu_pct": round(float(m.cpu_pct), 1),
            "memory_pct": round(float(m.memory_pct), 1),
            "rps": round(float(m.rps), 1),
        }
        for m in metric_rows
    ]

    deploy_rows = db.execute(
        select(Deployment)
        .where(
            Deployment.service_id.in_(svc_ids),
            Deployment.deployed_at >= start_ts,
            Deployment.deployed_at <= ref_clock,
        )
        .order_by(Deployment.deployed_at.asc())
    ).scalars().all()

    deploy_markers = [
        {
            "deployment_id": d.id,
            "service_name": id_to_name[d.service_id],
            "commit_hash": d.commit_hash,
            "deployed_at": d.deployed_at.isoformat(),
            "summary": d.summary,
            "status": d.status,
        }
        for d in deploy_rows
    ]

    return chart_data, deploy_markers
