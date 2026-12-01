from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class RollbackProposal(BaseModel):
    service_name: str
    deployment_id: int
    commit_hash: str
    pr_number: Optional[int] = None
    author: Optional[str] = None
    summary: str
    rollback_command: str
    confidence_score: float = Field(ge=0.0, le=1.0)
    rationale: str


class CitedPrecedent(BaseModel):
    doc_id: str
    title: str
    relevance: str
    excerpt: str = ""
    source_url: str = ""


class RcaReport(BaseModel):
    severity: Literal["SEV1", "SEV2", "SEV3"]
    confidence_score: float = Field(ge=0.0, le=1.0)
    culprit_service: str
    victim_services: List[str] = Field(default_factory=list)
    executive_summary: str
    metric_and_deployment_evidence: List[str] = Field(default_factory=list)
    historical_precedents: List[CitedPrecedent] = Field(default_factory=list)
    mitigation_steps: List[str] = Field(default_factory=list)
    rollback_proposal: Optional[RollbackProposal] = None
    slack_update_draft: str
    ungrounded_citations_removed: List[str] = Field(default_factory=list)


class ChartPoint(BaseModel):
    recorded_at: str
    service_name: str
    p99_ms: float
    error_rate_pct: float
    cpu_pct: float = 0.0
    memory_pct: float = 0.0
    rps: float = 0.0


class DeployMarker(BaseModel):
    deployment_id: int
    service_name: str
    commit_hash: str
    deployed_at: str
    summary: str
    status: str


class DependencyNode(BaseModel):
    upstream_service: str
    downstream_service: str
    dependency_type: str
    criticality: str
    downstream_anomalous: bool = False
    downstream_peak_p99_ms: Optional[float] = None
    downstream_peak_error_pct: Optional[float] = None
    recent_commit_hash: Optional[str] = None


class TriageRequest(BaseModel):
    query: str = Field(..., min_length=3, max_length=2000)
    thread_id: Optional[str] = None


class TriageResponse(BaseModel):
    thread_id: str
    status: Literal["completed", "hitl_required"]
    report: Optional[RcaReport] = None
    pending_approval: Optional[RollbackProposal] = None
    chart_data: List[ChartPoint] = Field(default_factory=list)
    deploy_markers: List[DeployMarker] = Field(default_factory=list)
    dependency_chain: List[DependencyNode] = Field(default_factory=list)
    retrieved_chunks: List[Dict[str, Any]] = Field(default_factory=list)
    trace: List[Dict[str, Any]] = Field(default_factory=list)
    total_latency_ms: float = 0.0


class ApproveRollbackResponse(BaseModel):
    thread_id: str
    status: str
    service_name: str
    deployment_id: int
    commit_hash: str
    rollback_command: str
    mitigated_incidents: List[str] = Field(default_factory=list)
    recovery_points_added: int
    chart_data: List[ChartPoint] = Field(default_factory=list)
    deploy_markers: List[DeployMarker] = Field(default_factory=list)
    summary: str


class SimulateOutageRequest(BaseModel):
    scenario: Literal[
        "cascading_payment_pool_leak",
        "auth_redis_eviction_storm",
        "search_index_bloat",
    ] = "cascading_payment_pool_leak"


class SimulateOutageResponse(BaseModel):
    scenario: str
    incident_id: int
    incident_key: str
    alert_service: str
    culprit_service: str
    severity: str
    commit_hash: str
    suggested_query: str
    message: str


class IngestKnowledgeRequest(BaseModel):
    doc_id: str = Field(..., min_length=2, max_length=64)
    doc_type: Literal["postmortem", "runbook", "pr_description"] = "runbook"
    service_name: str
    severity: Optional[Literal["SEV1", "SEV2", "SEV3"]] = None
    title: str = Field(..., min_length=3, max_length=255)
    content: str = Field(..., min_length=20)
    source_url: str = "https://internal.incidentiq.local/docs/manual"


class IngestKnowledgeResponse(BaseModel):
    doc_id: str
    chunks_created: int
    service_name: str
    doc_type: str


class ResolveAndLearnRequest(BaseModel):
    root_cause_summary: str
    resolution_action: str
    culprit_service: Optional[str] = None
    mitigation_steps: List[str] = Field(default_factory=list)


class ResolveAndLearnResponse(BaseModel):
    incident_id: int
    incident_key: str
    status: str
    postmortem_doc_id: str
    chunks_indexed: int
    message: str


class OpenIncidentItem(BaseModel):
    id: int
    incident_key: str
    service_name: str
    title: str
    severity: str
    status: str
    started_at: datetime
    suggested_query: str


class HealthResponse(BaseModel):
    status: str
    database_connected: bool
    pgvector_enabled: bool
    embedding_model_loaded: bool
    reranker_model_loaded: bool
    llm_provider: str
    llm_model: str


class StatsResponse(BaseModel):
    counts: Dict[str, int]
    latest_metric_at: Optional[datetime] = None
    open_incidents: List[OpenIncidentItem] = Field(default_factory=list)
