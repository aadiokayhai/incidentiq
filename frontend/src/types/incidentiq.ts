export interface HealthResponse {
  status: string;
  database_connected: boolean;
  pgvector_enabled: boolean;
  embedding_model_loaded: boolean;
  reranker_model_loaded: boolean;
  llm_provider: string;
  llm_model: string;
}

export interface OpenIncidentItem {
  id: number;
  incident_key: string;
  service_name: string;
  title: string;
  severity: "SEV1" | "SEV2" | "SEV3" | string;
  status: string;
  started_at: string;
  suggested_query: string;
}

export interface StatsResponse {
  counts: Record<string, number>;
  latest_metric_at: string | null;
  open_incidents: OpenIncidentItem[];
}

export interface ChartPoint {
  recorded_at: string;
  service_name: string;
  p99_ms: number;
  error_rate_pct: number;
  cpu_pct?: number;
}

export interface DeployMarker {
  deployed_at: string;
  service_name: string;
  commit_hash: string;
  pr_number?: number;
  status?: string;
  summary?: string;
}

export interface DependencyNode {
  upstream_service: string;
  downstream_service: string;
  dependency_type: string;
  criticality: string;
  downstream_anomalous?: boolean;
}

export interface RetrievedChunk {
  chunk_id: number;
  doc_id: string;
  doc_type: string;
  service_name: string;
  title: string;
  content: string;
  severity?: string | null;
  source_url?: string | null;
  rerank_score?: number;
}

export interface RollbackProposal {
  service_name: string;
  deployment_id: number;
  commit_hash: string;
  pr_number?: number | null;
  author?: string | null;
  summary?: string | null;
  rollback_command: string;
  confidence_score: number;
  rationale: string;
}

export interface HistoricalPrecedent {
  doc_id: string;
  title?: string;
  relevance: string;
}

export interface RcaReport {
  severity: string;
  confidence_score: number;
  culprit_service: string;
  victim_services?: string[];
  executive_summary: string;
  metric_and_deployment_evidence: string[];
  historical_precedents: HistoricalPrecedent[];
  mitigation_steps: string[];
  slack_update_draft: string;
  rollback_proposal?: RollbackProposal | null;
  ungrounded_citations_removed?: string[];
}

export interface ToolTraceItem {
  hop?: number;
  tool: string;
  args?: Record<string, unknown>;
  latency_ms?: number;
  summary: string;
  sql?: string;
  self_corrected?: boolean;
  grader_retried?: boolean;
  rewritten_query?: string | null;
  rows?: Record<string, unknown>[];
}

export interface TraceHop {
  hop: number;
  thought: string;
  planned_tools?: string[];
  tool_calls: ToolTraceItem[];
}

export interface TriageResponse {
  thread_id: string;
  status: "completed" | "hitl_required" | string;
  report: RcaReport | null;
  pending_approval: RollbackProposal | null;
  chart_data: ChartPoint[];
  deploy_markers: DeployMarker[];
  dependency_chain: DependencyNode[];
  retrieved_chunks: RetrievedChunk[];
  trace: TraceHop[];
  total_latency_ms: number;
}

export interface ApproveRollbackResponse {
  thread_id: string;
  status: string;
  service_name: string;
  deployment_id: number;
  commit_hash: string;
  rollback_command: string;
  mitigated_incidents: string[];
  recovery_points_added: number;
  chart_data: ChartPoint[];
  deploy_markers: DeployMarker[];
  summary: string;
}

export interface StreamCallbacks {
  onHopStart?: (data: { hop: number; thought: string; planned_tools: string[] }) => void;
  onToolEnd?: (data: {
    hop: number;
    tool: string;
    latency_ms: number;
    summary: string;
    payload: ToolTraceItem;
  }) => void;
  onHitlRequired?: (data: { thread_id: string; proposal: RollbackProposal }) => void;
  onFinal?: (data: TriageResponse) => void;
  onError?: (message: string) => void;
}
