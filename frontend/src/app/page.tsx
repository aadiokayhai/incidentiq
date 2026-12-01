"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  BarChart3,
  CheckCircle2,
  Flame,
  Play,
  RefreshCw,
  Send,
  Shield,
  Square,
  X,
} from "lucide-react";
import AgentTracePanel from "@/components/AgentTracePanel";
import DependencyCascade from "@/components/DependencyCascade";
import RcaReportPanel from "@/components/RcaReportPanel";
import TelemetryChart from "@/components/TelemetryChart";
import {
  approveRollback,
  getEvalSummary,
  getHealth,
  getStats,
  resolveAndLearn,
  simulateOutage,
  streamTriage,
} from "@/lib/api";
import type {
  ApproveRollbackResponse,
  ChartPoint,
  DependencyNode,
  DeployMarker,
  HealthResponse,
  OpenIncidentItem,
  RcaReport,
  RetrievedChunk,
  RollbackProposal,
  StatsResponse,
  TraceHop,
} from "@/types/incidentiq";

const PRESET_QUERIES = [
  "checkout-api is firing a SEV1 alert with 504 Gateway Timeouts over the last 6 hours. Find the root culprit service, offending deployment commit, and safe mitigation.",
  "search-indexer had a CPU saturation and p99 latency spike around 18 hours ago. Diagnose the root cause and recommend rollback if applicable.",
  "Investigate the auth-service Redis eviction storm incident (REDIS_OOM_EVICTION) and identify the offending commit and upstream blast radius.",
];

export default function CommandCenterPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [query, setQuery] = useState(PRESET_QUERIES[0]);
  const [activeIncident, setActiveIncident] = useState<OpenIncidentItem | null>(null);

  const [isStreaming, setIsStreaming] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [traceHops, setTraceHops] = useState<TraceHop[]>([]);
  const [report, setReport] = useState<RcaReport | null>(null);
  const [pendingApproval, setPendingApproval] = useState<RollbackProposal | null>(null);
  const [chartData, setChartData] = useState<ChartPoint[]>([]);
  const [deployMarkers, setDeployMarkers] = useState<DeployMarker[]>([]);
  const [dependencyChain, setDependencyChain] = useState<DependencyNode[]>([]);
  const [retrievedChunks, setRetrievedChunks] = useState<RetrievedChunk[]>([]);
  const [totalLatencyMs, setTotalLatencyMs] = useState<number>(0);

  const [approvingRollback, setApprovingRollback] = useState(false);
  const [rollbackResult, setRollbackResult] = useState<ApproveRollbackResponse | null>(null);
  const [resolvingLearn, setResolvingLearn] = useState(false);
  const [resolvedMessage, setResolvedMessage] = useState<string | null>(null);

  const [simulating, setSimulating] = useState(false);
  const [showEvalModal, setShowEvalModal] = useState(false);
  const [evalSummary, setEvalSummary] = useState<Record<string, unknown> | null>(null);

  const abortRef = useRef<AbortController | null>(null);

  const refreshSystem = useCallback(async () => {
    try {
      const [h, s] = await Promise.all([getHealth(), getStats()]);
      setHealth(h);
      setStats(s);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to connect to backend API");
    }
  }, []);

  useEffect(() => {
    refreshSystem();
  }, [refreshSystem]);

  const runInvestigation = useCallback(async (qText: string, incident?: OpenIncidentItem) => {
    const trimmed = qText.trim();
    if (!trimmed) return;

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setQuery(trimmed);
    setActiveIncident(incident || null);
    setIsStreaming(true);
    setErrorMsg(null);
    setThreadId(null);
    setTraceHops([]);
    setReport(null);
    setPendingApproval(null);
    setRollbackResult(null);
    setResolvedMessage(null);
    setChartData([]);
    setDeployMarkers([]);
    setDependencyChain([]);
    setRetrievedChunks([]);
    setTotalLatencyMs(0);

    try {
      await streamTriage(
        trimmed,
        {
          onHopStart: ({ hop, thought, planned_tools }) => {
            setTraceHops((prev) => {
              const existing = prev.find((h) => h.hop === hop);
              if (existing) return prev;
              return [...prev, { hop, thought, planned_tools, tool_calls: [] }];
            });
          },
          onToolEnd: ({ hop, payload }) => {
            setTraceHops((prev) =>
              prev.map((h) =>
                h.hop === hop ? { ...h, tool_calls: [...h.tool_calls, payload] } : h
              )
            );
          },
          onHitlRequired: ({ thread_id, proposal }) => {
            setThreadId(thread_id);
            setPendingApproval(proposal);
          },
          onFinal: (finalData) => {
            setThreadId(finalData.thread_id);
            setReport(finalData.report);
            setPendingApproval(finalData.pending_approval);
            setChartData(finalData.chart_data || []);
            setDeployMarkers(finalData.deploy_markers || []);
            setDependencyChain(finalData.dependency_chain || []);
            setRetrievedChunks(finalData.retrieved_chunks || []);
            setTraceHops(finalData.trace || []);
            setTotalLatencyMs(finalData.total_latency_ms || 0);
          },
          onError: (msg) => {
            setErrorMsg(msg);
          },
        },
        controller.signal
      );
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setErrorMsg(err instanceof Error ? err.message : "Streaming error");
      }
    } finally {
      setIsStreaming(false);
    }
  }, []);

  const handleStop = () => {
    abortRef.current?.abort();
    setIsStreaming(false);
  };

  const handleApproveRollback = async () => {
    if (!threadId) return;
    setApprovingRollback(true);
    setErrorMsg(null);
    try {
      const res = await approveRollback(threadId);
      setRollbackResult(res);
      setPendingApproval(null);
      if (res.chart_data?.length) setChartData(res.chart_data);
      if (res.deploy_markers?.length) setDeployMarkers(res.deploy_markers);
      await refreshSystem();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Rollback execution failed");
    } finally {
      setApprovingRollback(false);
    }
  };

  const handleResolveAndLearn = async () => {
    if (!report) return;
    const targetIncident =
      activeIncident ||
      stats?.open_incidents.find(
        (i) =>
          i.service_name === report.culprit_service ||
          report.victim_services?.includes(i.service_name)
      );

    if (!targetIncident) {
      setResolvedMessage("No open incident matched — report already archived.");
      return;
    }

    setResolvingLearn(true);
    try {
      await resolveAndLearn(targetIncident.id, {
        root_cause_summary: report.executive_summary,
        resolution_action: rollbackResult
          ? `Rolled back commit ${rollbackResult.commit_hash} on ${rollbackResult.service_name}`
          : report.mitigation_steps[0] || "Mitigated per SRE runbook",
        culprit_service: report.culprit_service,
        mitigation_steps: report.mitigation_steps,
      });
      setResolvedMessage("Postmortem embedded into pgvector & incident closed.");
      await refreshSystem();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Resolve & Learn failed");
    } finally {
      setResolvingLearn(false);
    }
  };

  const handleSimulateOutage = async (scenario: string) => {
    setSimulating(true);
    setErrorMsg(null);
    try {
      await simulateOutage(scenario);
      await refreshSystem();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Outage simulation failed");
    } finally {
      setSimulating(false);
    }
  };

  const handleOpenEval = async () => {
    setShowEvalModal(true);
    try {
      const data = await getEvalSummary();
      setEvalSummary(data);
    } catch {
      setEvalSummary({ status: "not_run", message: "Run backend/eval/run_eval.py first." });
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-obsidian text-slate-100">
      {/* Top Status Bar */}
      <header className="sticky top-0 z-20 border-b border-slate-800/90 bg-panel/95 backdrop-blur px-5 py-3">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-cyan-500/15 ring-1 ring-cyan-500/40">
              <Shield className="h-5 w-5 text-cyan-400" />
            </div>
            <div>
              <h1 className="text-base font-bold tracking-tight text-white">
                IncidentIQ
              </h1>
              <p className="text-[11px] text-slate-400">
                Autonomous Multi-Hop SRE Triage & HITL Remediation
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-medium ${
                health?.database_connected
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-rose-500/15 text-rose-300"
              }`}
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              {health?.pgvector_enabled ? "pgvector Ready" : "DB Offline"}
            </span>

            {health?.llm_model && (
              <span className="rounded-full bg-slate-800 px-2.5 py-1 font-mono text-[11px] text-cyan-300">
                {health.llm_provider}: {health.llm_model}
              </span>
            )}

            <button
              type="button"
              disabled={simulating}
              onClick={() => handleSimulateOutage("payment_pool_leak")}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-500/25 disabled:opacity-50"
            >
              <Flame className="h-3.5 w-3.5" />
              {simulating ? "Injecting..." : "Simulate SEV1"}
            </button>

            <button
              type="button"
              onClick={handleOpenEval}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
            >
              <BarChart3 className="h-3.5 w-3.5 text-violet-400" />
              Eval Metrics
            </button>

            <button
              type="button"
              onClick={refreshSystem}
              className="rounded-lg border border-slate-800 p-1.5 text-slate-400 hover:text-white"
              title="Refresh system stats"
            >
              <RefreshCw className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      {/* Main Content */}
      <div className="mx-auto grid w-full max-w-[1600px] flex-1 grid-cols-1 gap-4 p-4 lg:grid-cols-12">
        {/* Left Sidebar: Active Incidents & Presets */}
        <aside className="space-y-4 lg:col-span-3">
          <div className="rounded-xl border border-slate-800/80 bg-panel p-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <AlertCircle className="h-4 w-4 text-rose-400" />
                <h2 className="text-sm font-semibold">Open Incidents</h2>
              </div>
              <span className="rounded-full bg-rose-500/20 px-2 py-0.5 text-[11px] font-bold text-rose-300">
                {stats?.open_incidents.length ?? 0}
              </span>
            </div>

            <div className="space-y-2">
              {stats?.open_incidents.length ? (
                stats.open_incidents.map((inc) => (
                  <button
                    key={inc.id}
                    type="button"
                    onClick={() => runInvestigation(inc.suggested_query, inc)}
                    className={`w-full rounded-lg border p-2.5 text-left transition ${
                      activeIncident?.id === inc.id
                        ? "border-cyan-500/60 bg-cyan-500/10"
                        : "border-slate-800 bg-obsidian/70 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[11px] font-semibold text-cyan-300">
                        {inc.incident_key}
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                          inc.severity === "SEV1"
                            ? "bg-rose-500/20 text-rose-300"
                            : "bg-amber-500/20 text-amber-300"
                        }`}
                      >
                        {inc.severity}
                      </span>
                    </div>
                    <p className="mt-1 text-xs font-medium text-slate-200 line-clamp-2">
                      {inc.title}
                    </p>
                    <div className="mt-1.5 flex items-center justify-between text-[11px] text-slate-400">
                      <span className="font-mono">{inc.service_name}</span>
                      <span className="inline-flex items-center gap-1 text-cyan-400">
                        <Play className="h-3 w-3" /> Triage
                      </span>
                    </div>
                  </button>
                ))
              ) : (
                <p className="text-xs text-slate-500">All systems nominal. No open alerts.</p>
              )}
            </div>
          </div>

          <div className="rounded-xl border border-slate-800/80 bg-panel p-4">
            <h2 className="mb-2.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
              Quick Triage Scenarios
            </h2>
            <div className="space-y-2">
              {PRESET_QUERIES.map((pq, i) => (
                <button
                  key={i}
                  type="button"
                  onClick={() => runInvestigation(pq)}
                  className="w-full rounded-lg border border-slate-800 bg-obsidian/60 p-2.5 text-left text-xs text-slate-300 transition hover:border-cyan-500/40 hover:text-white"
                >
                  {pq}
                </button>
              ))}
            </div>
          </div>

          {stats?.counts && (
            <div className="rounded-xl border border-slate-800/80 bg-panel p-4">
              <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
                <Activity className="h-3.5 w-3.5 text-cyan-400" />
                Platform Telemetry Store
              </div>
              <div className="grid grid-cols-2 gap-2 text-xs">
                {Object.entries(stats.counts).map(([k, v]) => (
                  <div
                    key={k}
                    className="rounded-md border border-slate-800/80 bg-obsidian/70 px-2.5 py-2"
                  >
                    <div className="text-[10px] uppercase text-slate-500">
                      {k.replace(/_/g, " ")}
                    </div>
                    <div className="font-mono text-sm font-bold text-slate-200">
                      {v.toLocaleString()}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </aside>

        {/* Right Main Investigation Workspace */}
        <main className="space-y-4 lg:col-span-9">
          {/* Query Input Bar */}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              runInvestigation(query);
            }}
            className="rounded-xl border border-slate-800/80 bg-panel p-3"
          >
            <div className="flex flex-col gap-2 sm:flex-row">
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Describe an active alert, symptom, service, or error code to triage..."
                className="flex-1 rounded-lg border border-slate-800 bg-obsidian px-3.5 py-2.5 text-sm text-slate-100 placeholder-slate-500 focus:border-cyan-500/60 focus:outline-none"
              />
              {isStreaming ? (
                <button
                  type="button"
                  onClick={handleStop}
                  className="inline-flex items-center justify-center gap-2 rounded-lg bg-rose-500/20 px-4 py-2.5 text-sm font-semibold text-rose-300 ring-1 ring-rose-500/40 hover:bg-rose-500/30"
                >
                  <Square className="h-4 w-4" />
                  Stop
                </button>
              ) : (
                <button
                  type="submit"
                  className="inline-flex items-center justify-center gap-2 rounded-lg bg-cyan-500 px-5 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-cyan-400"
                >
                  <Send className="h-4 w-4" />
                  Run Triage
                </button>
              )}
            </div>

            {errorMsg && (
              <div className="mt-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                {errorMsg}
              </div>
            )}
          </form>

          {/* Row 1: Telemetry Chart + Dependency Cascade */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            <div className="xl:col-span-7">
              <TelemetryChart
                chartData={chartData}
                deployMarkers={deployMarkers}
                culpritService={report?.culprit_service}
              />
            </div>
            <div className="xl:col-span-5">
              <DependencyCascade
                edges={dependencyChain}
                culpritService={report?.culprit_service}
                victimServices={report?.victim_services}
              />
            </div>
          </div>

          {/* Row 2: Multi-Hop Reasoning Trace + RCA & HITL Panel */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            <div className="xl:col-span-5">
              <AgentTracePanel
                hops={traceHops}
                isStreaming={isStreaming}
                totalLatencyMs={totalLatencyMs}
              />
            </div>
            <div className="xl:col-span-7">
              <RcaReportPanel
                threadId={threadId}
                report={report}
                pendingApproval={pendingApproval}
                retrievedChunks={retrievedChunks}
                rollbackResult={rollbackResult}
                approvingRollback={approvingRollback}
                onApproveRollback={handleApproveRollback}
                onResolveAndLearn={handleResolveAndLearn}
                resolvingLearn={resolvingLearn}
                resolvedMessage={resolvedMessage}
              />
            </div>
          </div>
        </main>
      </div>

      {/* Eval Summary Modal */}
      {showEvalModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
          <div className="w-full max-w-2xl rounded-xl border border-slate-700 bg-panel p-5">
            <div className="mb-3 flex items-center justify-between">
              <h3 className="text-sm font-bold text-white">
                IncidentIQ 40-Query Evaluation Benchmark
              </h3>
              <button
                type="button"
                onClick={() => setShowEvalModal(false)}
                className="rounded p-1 text-slate-400 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <pre className="max-h-96 overflow-auto rounded-lg border border-slate-800 bg-obsidian p-3 font-mono text-xs text-emerald-300">
              {JSON.stringify(evalSummary, null, 2)}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
}
