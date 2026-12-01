"use client";

import React, { useState } from "react";
import {
  AlertOctagon,
  BookOpen,
  CheckCircle2,
  Clipboard,
  ClipboardCheck,
  RotateCcw,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import type {
  ApproveRollbackResponse,
  RcaReport,
  RetrievedChunk,
  RollbackProposal,
} from "@/types/incidentiq";

interface Props {
  threadId: string | null;
  report: RcaReport | null;
  pendingApproval: RollbackProposal | null;
  retrievedChunks: RetrievedChunk[];
  rollbackResult: ApproveRollbackResponse | null;
  approvingRollback: boolean;
  onApproveRollback: () => void;
  onResolveAndLearn?: () => void;
  resolvingLearn?: boolean;
  resolvedMessage?: string | null;
}

export default function RcaReportPanel({
  report,
  pendingApproval,
  retrievedChunks,
  rollbackResult,
  approvingRollback,
  onApproveRollback,
  onResolveAndLearn,
  resolvingLearn,
  resolvedMessage,
}: Props) {
  const [copiedSlack, setCopiedSlack] = useState(false);
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);

  const handleCopySlack = async () => {
    if (!report?.slack_update_draft) return;
    try {
      await navigator.clipboard.writeText(report.slack_update_draft);
      setCopiedSlack(true);
      setTimeout(() => setCopiedSlack(false), 2000);
    } catch {
      // Ignore clipboard permission errors
    }
  };

  const selectedChunk = retrievedChunks.find((c) => c.doc_id === selectedDocId);

  return (
    <div className="rounded-xl border border-slate-800/80 bg-panel p-4">
      <div className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 text-rose-400" />
          <h3 className="text-sm font-semibold text-slate-100">
            Root Cause Analysis & HITL Remediation
          </h3>
        </div>
        {report && (
          <div className="flex items-center gap-2">
            <span
              className={`rounded px-2 py-0.5 text-xs font-bold ${
                report.severity === "SEV1"
                  ? "bg-rose-500/20 text-rose-300 ring-1 ring-rose-500/50"
                  : report.severity === "SEV2"
                  ? "bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40"
                  : "bg-sky-500/20 text-sky-300"
              }`}
            >
              {report.severity}
            </span>
            <span className="rounded bg-emerald-500/15 px-2 py-0.5 font-mono text-xs text-emerald-300">
              {Math.round(report.confidence_score * 100)}% conf
            </span>
          </div>
        )}
      </div>

      {/* HITL Rollback Approval Gate */}
      {pendingApproval && !rollbackResult && (
        <div className="mb-4 rounded-lg border border-amber-500/50 bg-amber-500/10 p-3.5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="space-y-1">
              <div className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wide text-amber-300">
                <AlertOctagon className="h-4 w-4" />
                Human-in-the-Loop Rollback Approval Required
              </div>
              <p className="text-xs text-slate-200">{pendingApproval.rationale}</p>
              <div className="mt-1 rounded bg-obsidian px-2.5 py-1.5 font-mono text-[11px] text-amber-200 border border-amber-500/20">
                $ {pendingApproval.rollback_command}
              </div>
            </div>

            <button
              type="button"
              disabled={approvingRollback}
              onClick={onApproveRollback}
              className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:bg-amber-400 disabled:opacity-50"
            >
              <RotateCcw className={`h-3.5 w-3.5 ${approvingRollback ? "animate-spin" : ""}`} />
              {approvingRollback ? "Executing Rollback..." : "Approve & Execute Rollback"}
            </button>
          </div>
        </div>
      )}

      {/* Rollback Executed Confirmation */}
      {rollbackResult && (
        <div className="mb-4 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-3.5">
          <div className="flex items-center gap-2 text-xs font-bold text-emerald-300">
            <CheckCircle2 className="h-4 w-4" />
            Rollback Executed — {rollbackResult.service_name} ({rollbackResult.commit_hash})
          </div>
          <p className="mt-1 text-xs text-slate-200">{rollbackResult.summary}</p>
          <p className="mt-1 font-mono text-[11px] text-emerald-200/80">
            Injected {rollbackResult.recovery_points_added} post-rollback recovery telemetry points. Chart updated.
          </p>
        </div>
      )}

      {!report ? (
        <div className="flex h-64 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
          Verified RCA findings, grounded citations, Slack update draft, and rollback approvals render here.
        </div>
      ) : (
        <div className="space-y-4 max-h-[540px] overflow-y-auto pr-1 text-xs">
          {/* Culprit & Victims */}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-rose-300/80">
                Root Culprit Service
              </div>
              <div className="mt-0.5 font-mono text-sm font-bold text-rose-200">
                {report.culprit_service}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-obsidian/70 p-2.5">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">
                Impacted Victim Services
              </div>
              <div className="mt-0.5 font-mono text-sm font-medium text-slate-200">
                {report.victim_services && report.victim_services.length > 0
                  ? report.victim_services.join(", ")
                  : "Isolated to culprit"}
              </div>
            </div>
          </div>

          {/* Executive Summary */}
          <div>
            <h4 className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Executive Summary
            </h4>
            <p className="leading-relaxed text-slate-200">{report.executive_summary}</p>
          </div>

          {/* Telemetry & Deployment Evidence */}
          {report.metric_and_deployment_evidence.length > 0 && (
            <div>
              <h4 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Metric & Deployment Evidence
              </h4>
              <ul className="space-y-1 text-slate-300">
                {report.metric_and_deployment_evidence.map((ev, i) => (
                  <li key={i} className="flex gap-2">
                    <span className="text-cyan-400">•</span>
                    <span>{ev}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* Grounded Historical Precedents */}
          {report.historical_precedents.length > 0 && (
            <div>
              <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                <BookOpen className="h-3.5 w-3.5 text-violet-400" />
                Grounded Citations (Click to Inspect)
              </h4>
              <div className="space-y-1.5">
                {report.historical_precedents.map((p) => (
                  <button
                    key={p.doc_id}
                    type="button"
                    onClick={() =>
                      setSelectedDocId(selectedDocId === p.doc_id ? null : p.doc_id)
                    }
                    className={`w-full rounded-lg border p-2 text-left transition ${
                      selectedDocId === p.doc_id
                        ? "border-violet-500/60 bg-violet-500/15"
                        : "border-slate-800 bg-obsidian/70 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-mono font-semibold text-violet-300">
                        [{p.doc_id}]
                      </span>
                      <span className="text-[10px] text-slate-400">
                        {selectedDocId === p.doc_id ? "Hide excerpt" : "View chunk"}
                      </span>
                    </div>
                    <p className="mt-0.5 text-slate-300">{p.relevance}</p>
                  </button>
                ))}
              </div>

              {selectedChunk && (
                <div className="mt-2 rounded-lg border border-violet-500/40 bg-obsidian p-3">
                  <div className="mb-1 flex items-center justify-between">
                    <span className="font-mono font-semibold text-violet-300">
                      {selectedChunk.doc_id} — {selectedChunk.title}
                    </span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                      {selectedChunk.doc_type}
                    </span>
                  </div>
                  <p className="whitespace-pre-wrap text-[11px] leading-relaxed text-slate-300">
                    {selectedChunk.content}
                  </p>
                </div>
              )}
            </div>
          )}

          {/* Mitigation Steps */}
          {report.mitigation_steps.length > 0 && (
            <div>
              <h4 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Recommended Mitigation Steps
              </h4>
              <ol className="space-y-1.5 text-slate-200">
                {report.mitigation_steps.map((step, idx) => (
                  <li key={idx} className="flex gap-2">
                    <span className="font-mono font-semibold text-emerald-400">
                      {idx + 1}.
                    </span>
                    <span>{step}</span>
                  </li>
                ))}
              </ol>
            </div>
          )}

          {/* Slack Update Draft */}
          {report.slack_update_draft && (
            <div className="rounded-lg border border-slate-800 bg-obsidian/80 p-3">
              <div className="mb-1.5 flex items-center justify-between">
                <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  #incident-war-room Slack Draft
                </span>
                <button
                  type="button"
                  onClick={handleCopySlack}
                  className="inline-flex items-center gap-1 rounded bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
                >
                  {copiedSlack ? (
                    <>
                      <ClipboardCheck className="h-3.5 w-3.5 text-emerald-400" />
                      Copied
                    </>
                  ) : (
                    <>
                      <Clipboard className="h-3.5 w-3.5" />
                      Copy
                    </>
                  )}
                </button>
              </div>
              <pre className="whitespace-pre-wrap font-sans text-xs leading-relaxed text-slate-300">
                {report.slack_update_draft}
              </pre>
            </div>
          )}

          {/* Continuous Learning Loop Action */}
          {onResolveAndLearn && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-3">
              <span className="text-[11px] text-slate-400">
                {resolvedMessage || "Save this verified RCA into pgvector as a new postmortem."}
              </span>
              <button
                type="button"
                disabled={resolvingLearn || Boolean(resolvedMessage)}
                onClick={onResolveAndLearn}
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-medium text-emerald-300 transition hover:bg-emerald-500/25 disabled:opacity-50"
              >
                <Sparkles className="h-3.5 w-3.5" />
                {resolvingLearn
                  ? "Indexing Postmortem..."
                  : resolvedMessage
                  ? "Indexed into Memory"
                  : "Resolve & Learn (Index Postmortem)"}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
