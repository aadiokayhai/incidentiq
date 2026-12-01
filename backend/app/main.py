from __future__ import annotations

import asyncio
import json
import threading
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Dict

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, func, select, text
from sqlalchemy.orm import Session

from app.agent import approve_rollback, run_triage
from app.config import get_settings
from app.database import get_db, init_db
from app.embeddings import (
    get_dense_model,
    get_reranker_model,
    is_dense_ready,
    is_reranker_ready,
)
from app.llm import get_active_model_name
from app.models import (
    Deployment,
    Incident,
    KnowledgeChunk,
    Service,
    ServiceDependency,
    ServiceMetric,
)
from app.retrieval import ingest_document
from app.schemas import (
    ApproveRollbackResponse,
    HealthResponse,
    IngestKnowledgeRequest,
    IngestKnowledgeResponse,
    OpenIncidentItem,
    ResolveAndLearnRequest,
    ResolveAndLearnResponse,
    SimulateOutageRequest,
    SimulateOutageResponse,
    StatsResponse,
    TriageRequest,
    TriageResponse,
)
from app.simulator import resolve_incident_and_learn, simulate_outage


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        init_db()
    except Exception:
        pass

    def _warm_models() -> None:
        try:
            get_dense_model()
            get_reranker_model()
        except Exception:
            pass

    threading.Thread(target=_warm_models, daemon=True).start()
    yield


settings = get_settings()
app = FastAPI(
    title="IncidentIQ API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", response_model=HealthResponse)
def health_check(db: Session = Depends(get_db)) -> HealthResponse:
    db_ok = False
    pgvec_ok = False
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
        ext = db.execute(
            text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        ).scalar_one_or_none()
        pgvec_ok = ext is not None
    except Exception:
        db_ok = False
        pgvec_ok = False

    return HealthResponse(
        status="ok" if (db_ok and pgvec_ok) else "degraded",
        database_connected=db_ok,
        pgvector_enabled=pgvec_ok,
        embedding_model_loaded=is_dense_ready(),
        reranker_model_loaded=is_reranker_ready(),
        llm_provider=settings.LLM_PROVIDER,
        llm_model=get_active_model_name(),
    )


@app.get("/api/stats", response_model=StatsResponse)
def get_stats(db: Session = Depends(get_db)) -> StatsResponse:
    counts = {
        "services": int(db.execute(select(func.count(Service.id))).scalar_one() or 0),
        "dependencies": int(db.execute(select(func.count(ServiceDependency.id))).scalar_one() or 0),
        "deployments": int(db.execute(select(func.count(Deployment.id))).scalar_one() or 0),
        "metrics": int(db.execute(select(func.count(ServiceMetric.id))).scalar_one() or 0),
        "incidents": int(db.execute(select(func.count(Incident.id))).scalar_one() or 0),
        "knowledge_chunks": int(db.execute(select(func.count(KnowledgeChunk.id))).scalar_one() or 0),
    }
    latest_metric_at = db.execute(select(func.max(ServiceMetric.recorded_at))).scalar_one_or_none()

    open_rows = (
        db.execute(
            select(Incident, Service.name)
            .join(Service, Incident.service_id == Service.id)
            .where(Incident.status.in_(["open", "mitigated"]))
            .order_by(desc(Incident.started_at))
            .limit(10)
        )
        .all()
    )
    open_incidents = [
        OpenIncidentItem(
            id=inc.id,
            incident_key=inc.incident_key,
            service_name=svc_name,
            title=inc.title,
            severity=inc.severity,
            status=inc.status,
            started_at=inc.started_at,
            suggested_query=(
                f"{svc_name} is firing a {inc.severity} alert ({inc.title}). "
                f"Diagnose root cause, trace downstream dependencies, and propose safe mitigation."
            ),
        )
        for inc, svc_name in open_rows
    ]
    return StatsResponse(
        counts=counts,
        latest_metric_at=latest_metric_at,
        open_incidents=open_incidents,
    )


@app.post("/api/triage", response_model=TriageResponse)
def triage_sync(req: TriageRequest) -> TriageResponse:
    try:
        return run_triage(query=req.query, thread_id=req.thread_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/triage/stream")
async def triage_stream(req: TriageRequest) -> StreamingResponse:
    tid = req.thread_id or str(uuid.uuid4())
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Dict[str, Any] | None] = asyncio.Queue()

    def _sink(event_payload: Dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, event_payload)

    def _worker() -> None:
        try:
            run_triage(query=req.query, thread_id=tid, event_sink=_sink)
        except Exception as exc:
            loop.call_soon_threadsafe(
                queue.put_nowait,
                {"event": "error", "thread_id": tid, "detail": str(exc)},
            )
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=_worker, daemon=True).start()

    async def _event_gen() -> AsyncGenerator[str, None]:
        while True:
            item = await queue.get()
            if item is None:
                break
            event_name = str(item.get("event", "message"))
            yield f"event: {event_name}\ndata: {json.dumps(item, default=str)}\n\n"

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/triage/{thread_id}/approve-rollback", response_model=ApproveRollbackResponse)
def approve_triage_rollback(thread_id: str) -> ApproveRollbackResponse:
    try:
        return approve_rollback(thread_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/simulate/outage", response_model=SimulateOutageResponse)
def trigger_outage(
    req: SimulateOutageRequest,
    db: Session = Depends(get_db),
) -> SimulateOutageResponse:
    try:
        result = simulate_outage(db, req.scenario)
        return SimulateOutageResponse.model_validate(result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/knowledge/ingest", response_model=IngestKnowledgeResponse)
def ingest_knowledge(
    req: IngestKnowledgeRequest,
    db: Session = Depends(get_db),
) -> IngestKnowledgeResponse:
    try:
        chunks_created = ingest_document(
            db=db,
            doc_id=req.doc_id,
            doc_type=req.doc_type,
            service_name=req.service_name,
            title=req.title,
            content=req.content,
            severity=req.severity,
            source_url=req.source_url,
        )
        return IngestKnowledgeResponse(
            doc_id=req.doc_id,
            chunks_created=chunks_created,
            service_name=req.service_name,
            doc_type=req.doc_type,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/incidents/{incident_id}/resolve-and-learn", response_model=ResolveAndLearnResponse)
def resolve_and_learn(
    incident_id: int,
    req: ResolveAndLearnRequest,
    db: Session = Depends(get_db),
) -> ResolveAndLearnResponse:
    try:
        result = resolve_incident_and_learn(
            db=db,
            incident_id=incident_id,
            root_cause_summary=req.root_cause_summary,
            resolution_action=req.resolution_action,
            culprit_service=req.culprit_service,
            mitigation_steps=req.mitigation_steps,
        )
        return ResolveAndLearnResponse.model_validate(result)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/incidents/open", response_model=list[OpenIncidentItem])
def list_open_incidents(db: Session = Depends(get_db)) -> list[OpenIncidentItem]:
    return get_stats(db).open_incidents


@app.post("/api/simulate-outage", response_model=SimulateOutageResponse)
def trigger_outage_alias(
    req: SimulateOutageRequest,
    db: Session = Depends(get_db),
) -> SimulateOutageResponse:
    return trigger_outage(req, db)


@app.get("/api/eval-summary")
def get_eval_summary() -> dict[str, Any]:
    from pathlib import Path

    eval_path = Path(__file__).resolve().parent.parent / "eval" / "eval_results.json"
    if not eval_path.exists():
        return {
            "status": "not_run",
            "message": "Run `python3 eval/run_eval.py` inside backend/ to generate benchmark metrics.",
        }
    return json.loads(eval_path.read_text(encoding="utf-8"))
