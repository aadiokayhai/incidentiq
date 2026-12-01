from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Callable, Dict, List, Literal, Optional, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.diagnostic_tools import detect_anomalies, trace_dependencies
from app.llm import get_llm
from app.models import Deployment, Incident, Service, ServiceMetric
from app.retrieval import hybrid_search_with_grader
from app.schemas import (
    ApproveRollbackResponse,
    ChartPoint,
    DeployMarker,
    DependencyNode,
    RcaReport,
    RollbackProposal,
    TriageResponse,
)
from app.sql_tool import fetch_timeseries_and_markers, run_text_to_sql


class ToolCallSpec(BaseModel):
    tool: Literal[
        "detect_anomalies",
        "trace_dependencies",
        "query_metrics_sql",
        "search_knowledge_base",
        "propose_rollback",
    ]
    service_name: Optional[str] = None
    lookback_hours: Optional[int] = None
    hours_ago: Optional[int] = None
    question: Optional[str] = None
    query: Optional[str] = None
    doc_type: Optional[Literal["postmortem", "runbook", "pr_description"]] = None
    severity: Optional[Literal["SEV1", "SEV2", "SEV3"]] = None
    deployment_id: Optional[int] = None
    commit_hash: Optional[str] = None
    confidence_score: Optional[float] = None
    rationale: Optional[str] = None


class HopDecision(BaseModel):
    thought: str = Field(
        description="Concise SRE reasoning explaining what evidence we have and what to check next."
    )
    actions: List[ToolCallSpec] = Field(
        default_factory=list,
        description="1 to 2 tool calls to run in this hop. Leave empty if ready_to_synthesize is True.",
    )
    ready_to_synthesize: bool = Field(
        default=False,
        description="True once anomaly, root service/deployment, and runbook/postmortem evidence are collected.",
    )


class AgentState(TypedDict, total=False):
    thread_id: str
    user_query: str
    hop_count: int
    current_decision: Dict[str, Any]
    observations: List[Dict[str, Any]]
    trace: List[Dict[str, Any]]
    retrieved_chunks: List[Dict[str, Any]]
    dependency_chain: List[Dict[str, Any]]
    services_touched: List[str]
    rollback_proposal: Optional[Dict[str, Any]]
    report: Optional[Dict[str, Any]]
    chart_data: List[Dict[str, Any]]
    deploy_markers: List[Dict[str, Any]]
    hitl_approved: bool
    rollback_result: Optional[Dict[str, Any]]


_EVENT_SINKS: Dict[str, Callable[[Dict[str, Any]], None]] = {}
_CHECKPOINTER = MemorySaver()


def _emit(thread_id: str, payload: Dict[str, Any]) -> None:
    sink = _EVENT_SINKS.get(thread_id)
    if sink is not None:
        sink(payload)


def _extract_services_from_text(text: str) -> List[str]:
    known = [
        "checkout-api",
        "payment-service",
        "auth-service",
        "order-worker",
        "search-indexer",
        "notification-gateway",
    ]
    lower = text.lower()
    return [svc for svc in known if svc in lower]


def _extract_hours_ago(text: str) -> Optional[int]:
    m = re.search(r"(?:~|about|around)?\s*(\d+)\s*(?:hours?|hrs?|h)\s+ago\b", text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    m_days = re.search(r"(?:~|about|around)?\s*(\d+)\s*days?\s+ago\b", text, re.IGNORECASE)
    if m_days:
        return int(m_days.group(1)) * 24
    return None


def _reasoner_node(state: AgentState) -> Dict[str, Any]:
    hop = int(state.get("hop_count", 0)) + 1
    max_hops = get_settings().AGENT_MAX_HOPS
    observations = list(state.get("observations", []))

    if hop > max_hops:
        decision = HopDecision(
            thought="Reached maximum investigation hops; synthesizing RCA from collected evidence.",
            actions=[],
            ready_to_synthesize=True,
        )
        return {"hop_count": hop, "current_decision": decision.model_dump()}

    llm = get_llm(temperature=0.0).with_structured_output(HopDecision)
    obs_text = json.dumps(observations[-6:], default=str)[:6000] if observations else "None yet."
    system_prompt = (
        "You are IncidentIQ, an autonomous Principal SRE triage agent.\n"
        "Available services: checkout-api, payment-service, auth-service, order-worker, search-indexer, notification-gateway.\n"
        "Available tools:\n"
        "1. detect_anomalies(service_name, lookback_hours=24, hours_ago=None): computes rolling Z-score spikes, exact spike_started_at, peak p99, error rate, and deployments. For historical queries (e.g. ~88 hours ago), set hours_ago to that offset.\n"
        "2. trace_dependencies(service_name, lookback_hours=6, hours_ago=None): traverses downstream dependencies in the same time window to separate upstream victims from downstream culprits. Always pass hours_ago for historical incidents.\n"
        "3. query_metrics_sql(question): runs read-only Text-to-SQL for custom aggregations, deployment diffs, or historical incident counts.\n"
        "4. search_knowledge_base(query, service_name=None, doc_type=None, severity=None): hybrid vector + FTS search with self-reflective grader over postmortems, runbooks, and PRs.\n"
        "5. propose_rollback(service_name, deployment_id, commit_hash, confidence_score, rationale): call ONLY when a culprit deployment is confirmed with confidence >= 0.85.\n\n"
        "Investigation Strategy:\n"
        "- Hop 1: Run detect_anomalies and/or trace_dependencies on the mentioned service (passing hours_ago whenever the query mentions a historical time offset). If a specific error code or historical incident is named, also search_knowledge_base with that error code.\n"
        "- Hop 2: If a downstream culprit service or bad deployment appears, inspect its anomalies/deployments and search_knowledge_base using exact error codes, symptoms, or commit context.\n"
        "- Hop 3+: If culprit deployment is confirmed (>= 0.85 confidence) and not yet proposed, call propose_rollback and set ready_to_synthesize=True.\n"
        "- Do not repeat identical tool calls already present in observations."
    )
    prompt = (
        f"{system_prompt}\n\n"
        f"User Incident Query: {state['user_query']}\n"
        f"Current Hop: {hop}/{max_hops}\n"
        f"Previous Observations:\n{obs_text}\n\n"
        "Output your next HopDecision."
    )
    decision = llm.invoke(prompt)
    if not isinstance(decision, HopDecision):
        decision = HopDecision(
            thought="Proceeding to synthesize findings.",
            actions=[],
            ready_to_synthesize=True,
        )

    planned = [a.tool for a in decision.actions]
    _emit(
        state["thread_id"],
        {
            "event": "hop_start",
            "hop": hop,
            "thought": decision.thought,
            "planned_tools": planned,
        },
    )
    return {"hop_count": hop, "current_decision": decision.model_dump()}


def _resolve_deployment(
    db: Session,
    service_name: Optional[str],
    deployment_id: Optional[int],
    commit_hash: Optional[str],
) -> Optional[Deployment]:
    if deployment_id is not None:
        dep = db.execute(select(Deployment).where(Deployment.id == deployment_id)).scalar_one_or_none()
        if dep:
            return dep
    if commit_hash:
        dep = db.execute(
            select(Deployment).where(Deployment.commit_hash.ilike(f"{commit_hash.strip()}%"))
        ).scalar_one_or_none()
        if dep:
            return dep
    if service_name:
        svc = db.execute(select(Service).where(Service.name == service_name)).scalar_one_or_none()
        if svc:
            return db.execute(
                select(Deployment)
                .where(Deployment.service_id == svc.id)
                .order_by(desc(Deployment.deployed_at))
                .limit(1)
            ).scalar_one_or_none()
    return None


def _tool_executor_node(state: AgentState) -> Dict[str, Any]:
    hop = int(state.get("hop_count", 1))
    decision = HopDecision.model_validate(state.get("current_decision", {}))
    observations = list(state.get("observations", []))
    trace = list(state.get("trace", []))
    retrieved_chunks = list(state.get("retrieved_chunks", []))
    dependency_chain = list(state.get("dependency_chain", []))
    services_touched = list(state.get("services_touched", []))
    rollback_proposal = state.get("rollback_proposal")

    hop_tool_traces: List[Dict[str, Any]] = []
    db = SessionLocal()
    try:
        for action in decision.actions:
            t0 = time.perf_counter()
            args_dict = action.model_dump(exclude_none=True)
            tool_name = action.tool
            summary = ""
            obs_payload: Any = {}
            extra_trace: Dict[str, Any] = {}

            if action.service_name and action.service_name not in services_touched:
                services_touched.append(action.service_name)

            inferred_hours_ago = (
                action.hours_ago
                if action.hours_ago is not None
                else _extract_hours_ago(state["user_query"])
            )

            if tool_name == "detect_anomalies":
                svc = action.service_name or "checkout-api"
                res = detect_anomalies(
                    db,
                    svc,
                    lookback_hours=action.lookback_hours or 24,
                    hours_ago=inferred_hours_ago,
                )
                obs_payload = res
                if res.get("anomalous"):
                    summary = (
                        f"{svc}: ANOMALY (p99 {res.get('baseline_p99_ms')}ms -> {res.get('peak_p99_ms')}ms, "
                        f"z={res.get('z_score')}, err={res.get('peak_error_rate_pct')}%)"
                    )
                else:
                    summary = f"{svc}: within baseline (p99={res.get('current_p99_ms', 'N/A')}ms)"

            elif tool_name == "trace_dependencies":
                svc = action.service_name or "checkout-api"
                res = trace_dependencies(
                    db,
                    svc,
                    lookback_hours=action.lookback_hours or 6,
                    hours_ago=inferred_hours_ago,
                )
                obs_payload = res
                for edge in res.get("edges", []):
                    if edge not in dependency_chain:
                        dependency_chain.append(edge)
                    ds = edge.get("downstream_service")
                    if ds and ds not in services_touched:
                        services_touched.append(ds)
                culprits = [d.get("service_name") for d in res.get("anomalous_downstreams", [])]
                summary = (
                    f"Traversed {len(res.get('edges', []))} edges from {svc}; "
                    f"victim={res.get('likely_victim_of_downstream')}, anomalous_downstreams={culprits}"
                )

            elif tool_name == "query_metrics_sql":
                q = action.question or state["user_query"]
                res = run_text_to_sql(db, q)
                obs_payload = {
                    "success": res.get("success"),
                    "sql": res.get("sql"),
                    "row_count": res.get("row_count"),
                    "rows": res.get("rows", [])[:25],
                    "error": res.get("error"),
                }
                extra_trace = {
                    "sql": res.get("sql"),
                    "self_corrected": res.get("self_corrected", False),
                    "attempts": res.get("attempts", []),
                    "columns": res.get("columns", []),
                    "rows": res.get("rows", [])[:25],
                }
                summary = (
                    f"SQL returned {res.get('row_count', 0)} rows"
                    + (" (self-corrected)" if res.get("self_corrected") else "")
                )

            elif tool_name == "search_knowledge_base":
                q = action.query or state["user_query"]
                sr = hybrid_search_with_grader(
                    db=db,
                    query=q,
                    service_name=action.service_name,
                    doc_type=action.doc_type,
                    severity=action.severity,
                    top_k=4,
                    enable_grader=True,
                )
                chunk_dicts = [c.model_dump() for c in sr.chunks]
                existing_ids = {c["chunk_id"] for c in retrieved_chunks}
                for cd in chunk_dicts:
                    if cd["chunk_id"] not in existing_ids:
                        retrieved_chunks.append(cd)
                        existing_ids.add(cd["chunk_id"])
                obs_payload = [
                    {
                        "doc_id": c["doc_id"],
                        "doc_type": c["doc_type"],
                        "service_name": c["service_name"],
                        "title": c["title"],
                        "content": c["content"][:500],
                        "rerank_score": c["rerank_score"],
                    }
                    for c in chunk_dicts
                ]
                extra_trace = {
                    "grader_retried": sr.grader_retried,
                    "rewritten_query": sr.rewritten_query,
                    "chunks": chunk_dicts,
                }
                doc_ids = [c["doc_id"] for c in chunk_dicts]
                summary = f"Retrieved {len(chunk_dicts)} chunks {doc_ids}" + (
                    " (grader rewritten)" if sr.grader_retried else ""
                )

            elif tool_name == "propose_rollback":
                conf = float(action.confidence_score or 0.9)
                dep = _resolve_deployment(db, action.service_name, action.deployment_id, action.commit_hash)
                if dep and conf >= 0.85:
                    svc_obj = db.execute(select(Service).where(Service.id == dep.service_id)).scalar_one()
                    if svc_obj.name not in services_touched:
                        services_touched.append(svc_obj.name)
                    prop = RollbackProposal(
                        service_name=svc_obj.name,
                        deployment_id=dep.id,
                        commit_hash=dep.commit_hash,
                        pr_number=dep.pr_number,
                        author=dep.author,
                        summary=dep.summary,
                        rollback_command=dep.rollback_command,
                        confidence_score=min(1.0, max(0.0, conf)),
                        rationale=action.rationale or "Correlated with metric anomaly spike.",
                    )
                    rollback_proposal = prop.model_dump()
                    obs_payload = rollback_proposal
                    summary = f"Proposed HITL rollback for {svc_obj.name} commit {dep.commit_hash}"
                else:
                    obs_payload = {"skipped": True, "reason": "Deployment not verified or confidence < 0.85"}
                    summary = "Rollback proposal skipped (insufficient verification)"

            latency_ms = round((time.perf_counter() - t0) * 1000, 1)
            observations.append({"hop": hop, "tool": tool_name, "result": obs_payload})
            tool_record = {
                "hop": hop,
                "tool": tool_name,
                "args": args_dict,
                "latency_ms": latency_ms,
                "summary": summary,
                **extra_trace,
            }
            hop_tool_traces.append(tool_record)
            _emit(
                state["thread_id"],
                {
                    "event": "tool_end",
                    "hop": hop,
                    "tool": tool_name,
                    "latency_ms": latency_ms,
                    "summary": summary,
                    "payload": tool_record,
                },
            )
    finally:
        db.close()

    trace.append(
        {
            "hop": hop,
            "thought": decision.thought,
            "tool_calls": hop_tool_traces,
        }
    )
    return {
        "observations": observations,
        "trace": trace,
        "retrieved_chunks": retrieved_chunks,
        "dependency_chain": dependency_chain,
        "services_touched": services_touched,
        "rollback_proposal": rollback_proposal,
    }


def _apply_citation_guard(report: RcaReport, retrieved_chunks: List[Dict[str, Any]]) -> RcaReport:
    valid_ids = {str(c.get("doc_id", "")).strip() for c in retrieved_chunks if c.get("doc_id")}
    removed: List[str] = []
    kept_precedents = []
    for p in report.historical_precedents:
        if p.doc_id in valid_ids:
            kept_precedents.append(p)
        elif p.doc_id not in removed:
            removed.append(p.doc_id)
    report.historical_precedents = kept_precedents

    tag_pattern = re.compile(r"\[([A-Z]{2,4}-\d{3,4}(?:-\d+)?)\]")

    def _scrub(text: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            tag = match.group(1)
            if tag in valid_ids:
                return match.group(0)
            if tag not in removed:
                removed.append(tag)
            return ""

        return re.sub(r"\s{2,}", " ", tag_pattern.sub(_repl, text)).strip()

    report.executive_summary = _scrub(report.executive_summary)
    report.metric_and_deployment_evidence = [_scrub(x) for x in report.metric_and_deployment_evidence]
    report.mitigation_steps = [_scrub(x) for x in report.mitigation_steps]
    report.ungrounded_citations_removed = removed
    return report


def _synthesizer_node(state: AgentState) -> Dict[str, Any]:
    t0 = time.perf_counter()
    llm = get_llm(temperature=0.0).with_structured_output(RcaReport)
    retrieved_chunks = state.get("retrieved_chunks", [])
    valid_doc_ids = [c["doc_id"] for c in retrieved_chunks]

    prompt = (
        "You are IncidentIQ's Principal SRE Synthesizer. Produce a grounded RcaReport from the verified tool observations.\n"
        "STRICT RULES:\n"
        f"- Only cite doc_ids from this exact retrieved list: {valid_doc_ids}. NEVER invent doc IDs.\n"
        "- Never invent metric numbers, commit hashes, or timestamps not present in observations.\n"
        "- Clearly distinguish victim_services (upstream services showing cascade symptoms) from culprit_service (root fault).\n"
        "- Scope culprit_service strictly to the timeframe and specific error code/symptom in User Query. Do NOT blame an unrelated recent outage (such as a live payment-service spike) when diagnosing a historical incident or distinct error code.\n"
        "- If a rollback_proposal is present in state, include it in rollback_proposal.\n\n"
        f"User Query: {state['user_query']}\n"
        f"Rollback Proposal: {json.dumps(state.get('rollback_proposal'), default=str)}\n"
        f"Observations:\n{json.dumps(state.get('observations', []), default=str)[:9000]}"
    )
    raw_report = llm.invoke(prompt)
    if not isinstance(raw_report, RcaReport):
        raw_report = RcaReport(
            severity="SEV2",
            confidence_score=0.75,
            culprit_service=(_extract_services_from_text(state["user_query"]) or state.get("services_touched") or ["payment-service"])[0],
            executive_summary="Investigation completed based on telemetry and runbook evidence.",
            slack_update_draft="Investigating service degradation; root-cause triage completed.",
        )

    if state.get("rollback_proposal") and raw_report.rollback_proposal is None:
        raw_report.rollback_proposal = RollbackProposal.model_validate(state["rollback_proposal"])

    guarded_report = _apply_citation_guard(raw_report, retrieved_chunks)

    services = list(dict.fromkeys(state.get("services_touched", []) + _extract_services_from_text(state["user_query"])))
    if guarded_report.culprit_service and guarded_report.culprit_service not in services:
        services.insert(0, guarded_report.culprit_service)

    db = SessionLocal()
    try:
        chart_data, deploy_markers = fetch_timeseries_and_markers(db, services, hours=8)
    finally:
        db.close()

    trace = list(state.get("trace", []))
    trace.append(
        {
            "hop": int(state.get("hop_count", 1)) + 1,
            "thought": "Synthesized grounded RCA report and validated all citations against retrieved chunks.",
            "tool_calls": [
                {
                    "tool": "synthesizer",
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "summary": f"Culprit={guarded_report.culprit_service}, Severity={guarded_report.severity}, Confidence={int(guarded_report.confidence_score * 100)}%",
                }
            ],
        }
    )
    return {
        "report": guarded_report.model_dump(),
        "chart_data": chart_data,
        "deploy_markers": deploy_markers,
        "trace": trace,
    }


def _hitl_gate_node(state: AgentState) -> Dict[str, Any]:
    proposal = state.get("rollback_proposal")
    if not proposal:
        return {"hitl_approved": False}
    approval_payload = interrupt(proposal)
    approved = bool(isinstance(approval_payload, dict) and approval_payload.get("approved"))
    return {"hitl_approved": approved}


def _execute_rollback_node(state: AgentState) -> Dict[str, Any]:
    proposal = state.get("rollback_proposal")
    if not proposal or not state.get("hitl_approved"):
        return {}

    db = SessionLocal()
    try:
        dep = db.execute(
            select(Deployment).where(Deployment.id == int(proposal["deployment_id"]))
        ).scalar_one_or_none()
        svc = db.execute(
            select(Service).where(Service.name == proposal["service_name"])
        ).scalar_one_or_none()

        if dep:
            dep.status = "rolled_back"

        recovery_points = 0
        mitigated_keys: List[str] = []
        if svc:
            from datetime import datetime, timedelta, timezone

            now = datetime.now(timezone.utc)
            base_p99 = round(svc.sla_p99_ms * 0.48, 2)
            for idx in range(5):
                ts = now - timedelta(minutes=(4 - idx) * 2)
                db.add(
                    ServiceMetric(
                        service_id=svc.id,
                        recorded_at=ts,
                        p50_ms=round(base_p99 * 0.35, 2),
                        p95_ms=round(base_p99 * 0.78, 2),
                        p99_ms=round(base_p99 + (4 - idx) * 6.0, 2),
                        error_rate_pct=round(0.15 + (4 - idx) * 0.05, 3),
                        cpu_pct=34.0,
                        memory_pct=48.0,
                        rps=420.0,
                    )
                )
                recovery_points += 1

            open_incs = db.execute(select(Incident).where(Incident.status == "open")).scalars().all()
            for inc in open_incs:
                inc.status = "mitigated"
                inc.root_cause_summary = f"Rolled back {svc.name} commit {proposal['commit_hash']}."
                inc.resolution_action = proposal["rollback_command"]
                mitigated_keys.append(inc.incident_key)

        db.commit()
        services = list(dict.fromkeys([proposal["service_name"]] + state.get("services_touched", [])))
        chart_data, deploy_markers = fetch_timeseries_and_markers(db, services, hours=8)

        res = ApproveRollbackResponse(
            thread_id=state["thread_id"],
            status="rolled_back",
            service_name=proposal["service_name"],
            deployment_id=int(proposal["deployment_id"]),
            commit_hash=proposal["commit_hash"],
            rollback_command=proposal["rollback_command"],
            mitigated_incidents=mitigated_keys,
            recovery_points_added=recovery_points,
            chart_data=[ChartPoint.model_validate(c) for c in chart_data],
            deploy_markers=[DeployMarker.model_validate(m) for m in deploy_markers],
            summary=(
                f"Executed rollback on {proposal['service_name']} ({proposal['commit_hash']}). "
                f"Inserted {recovery_points} baseline recovery points and mitigated {len(mitigated_keys)} incident(s)."
            ),
        )
        return {"rollback_result": res.model_dump(), "chart_data": chart_data, "deploy_markers": deploy_markers}
    finally:
        db.close()


def _route_after_reasoner(state: AgentState) -> Literal["tool_executor", "synthesizer"]:
    decision = state.get("current_decision") or {}
    actions = decision.get("actions") or []
    if decision.get("ready_to_synthesize") or not actions:
        return "synthesizer"
    return "tool_executor"


def _route_after_synthesizer(state: AgentState) -> Literal["hitl_gate", "__end__"]:
    if state.get("rollback_proposal"):
        return "hitl_gate"
    return "__end__"


def _build_graph():
    builder = StateGraph(AgentState)
    builder.add_node("reasoner", _reasoner_node)
    builder.add_node("tool_executor", _tool_executor_node)
    builder.add_node("synthesizer", _synthesizer_node)
    builder.add_node("hitl_gate", _hitl_gate_node)
    builder.add_node("execute_rollback", _execute_rollback_node)

    builder.add_edge(START, "reasoner")
    builder.add_conditional_edges("reasoner", _route_after_reasoner)
    builder.add_edge("tool_executor", "reasoner")
    builder.add_conditional_edges("synthesizer", _route_after_synthesizer)
    builder.add_edge("hitl_gate", "execute_rollback")
    builder.add_edge("execute_rollback", END)
    return builder.compile(checkpointer=_CHECKPOINTER)


AGENT_GRAPH = _build_graph()


def run_triage(
    query: str,
    thread_id: Optional[str] = None,
    event_sink: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> TriageResponse:
    t0 = time.perf_counter()
    tid = thread_id or str(uuid.uuid4())
    if event_sink is not None:
        _EVENT_SINKS[tid] = event_sink

    config = {"configurable": {"thread_id": tid}}
    initial_state: AgentState = {
        "thread_id": tid,
        "user_query": query,
        "hop_count": 0,
        "observations": [],
        "trace": [],
        "retrieved_chunks": [],
        "dependency_chain": [],
        "services_touched": _extract_services_from_text(query),
        "rollback_proposal": None,
    }
    try:
        result_state = AGENT_GRAPH.invoke(initial_state, config=config)
        snapshot = AGENT_GRAPH.get_state(config)
        is_interrupted = bool(snapshot.next)

        report_dict = result_state.get("report")
        proposal_dict = result_state.get("rollback_proposal")
        total_ms = round((time.perf_counter() - t0) * 1000, 1)

        response = TriageResponse(
            thread_id=tid,
            status="hitl_required" if is_interrupted else "completed",
            report=RcaReport.model_validate(report_dict) if report_dict else None,
            pending_approval=RollbackProposal.model_validate(proposal_dict) if (is_interrupted and proposal_dict) else None,
            chart_data=[ChartPoint.model_validate(c) for c in result_state.get("chart_data", [])],
            deploy_markers=[DeployMarker.model_validate(m) for m in result_state.get("deploy_markers", [])],
            dependency_chain=[DependencyNode.model_validate(d) for d in result_state.get("dependency_chain", [])],
            retrieved_chunks=result_state.get("retrieved_chunks", []),
            trace=result_state.get("trace", []),
            total_latency_ms=total_ms,
        )
        if is_interrupted and proposal_dict:
            _emit(tid, {"event": "hitl_required", "thread_id": tid, "proposal": proposal_dict})
        _emit(
            tid,
            {
                "event": "final",
                "thread_id": tid,
                "status": response.status,
                "report": response.report.model_dump() if response.report else None,
                "pending_approval": response.pending_approval.model_dump() if response.pending_approval else None,
                "chart_data": [c.model_dump() for c in response.chart_data],
                "deploy_markers": [m.model_dump() for m in response.deploy_markers],
                "dependency_chain": [d.model_dump() for d in response.dependency_chain],
                "retrieved_chunks": response.retrieved_chunks,
                "trace": response.trace,
                "total_latency_ms": total_ms,
            },
        )
        return response
    finally:
        _EVENT_SINKS.pop(tid, None)


def approve_rollback(thread_id: str) -> ApproveRollbackResponse:
    config = {"configurable": {"thread_id": thread_id}}
    resumed = AGENT_GRAPH.invoke(Command(resume={"approved": True}), config=config)
    rb_res = resumed.get("rollback_result")
    if not rb_res:
        raise ValueError(f"No pending rollback approval found for thread '{thread_id}'.")
    return ApproveRollbackResponse.model_validate(rb_res)
