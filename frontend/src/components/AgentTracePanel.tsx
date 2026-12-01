"use client";

import React, { useState } from "react";
import {
  Brain,
  ChevronDown,
  ChevronRight,
  Clock,
  Database,
  RefreshCw,
  Search,
  Terminal,
  Wrench,
} from "lucide-react";
import type { TraceHop } from "@/types/incidentiq";

interface Props {
  hops: TraceHop[];
  isStreaming: boolean;
  totalLatencyMs?: number;
}

export default function AgentTracePanel({
  hops,
  isStreaming,
  totalLatencyMs,
}: Props) {
  const [expandedSql, setExpandedSql] = useState<Record<string, boolean>>({});

  const toggleSql = (key: string) =>
    setExpandedSql((prev) => ({ ...prev, [key]: !prev[key] }));

  return (
    <div className="rounded-xl border border-slate-800/80 bg-panel p-4">
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Brain className="h-4 w-4 text-emerald-400" />
          <h3 className="text-sm font-semibold text-slate-100">
            Multi-Hop Agent Reasoning Trace
          </h3>
          {isStreaming && (
            <span className="inline-flex items-center gap-1 rounded-full bg-cyan-500/15 px-2 py-0.5 text-[11px] font-medium text-cyan-300">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-cyan-400" />
              Investigating...
            </span>
          )}
        </div>
        {typeof totalLatencyMs === "number" && totalLatencyMs > 0 && (
          <span className="inline-flex items-center gap-1 text-xs font-mono text-slate-400">
            <Clock className="h-3.5 w-3.5" />
            {(totalLatencyMs / 1000).toFixed(2)}s
          </span>
        )}
      </div>

      {hops.length === 0 ? (
        <div className="flex h-64 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
          Agent thought process, Text-to-SQL self-corrections, and hybrid retrieval steps stream live here.
        </div>
      ) : (
        <div className="space-y-3 max-h-[540px] overflow-y-auto pr-1">
          {hops.map((hop) => (
            <div
              key={`hop-${hop.hop}`}
              className="rounded-lg border border-slate-800 bg-obsidian/70 p-3"
            >
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="rounded bg-indigo-500/20 px-2 py-0.5 text-[11px] font-semibold text-indigo-300">
                  HOP {hop.hop}
                </span>
                {hop.planned_tools && hop.planned_tools.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {hop.planned_tools.map((t, i) => (
                      <span
                        key={`${t}-${i}`}
                        className="rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
                      >
                        {t}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <p className="mb-2.5 text-xs leading-relaxed text-slate-300">
                {hop.thought}
              </p>

              <div className="space-y-2">
                {hop.tool_calls.map((tc, idx) => {
                  const key = `${hop.hop}-${idx}-${tc.tool}`;
                  const isSqlOpen = !!expandedSql[key];
                  const isSqlTool = tc.tool.includes("sql") || Boolean(tc.sql);
                  const isSearchTool = tc.tool.includes("search") || tc.tool.includes("knowledge");

                  return (
                    <div
                      key={key}
                      className="rounded-md border border-slate-800/90 bg-panelLight/60 p-2.5 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 font-mono text-cyan-300">
                          {isSqlTool ? (
                            <Database className="h-3.5 w-3.5" />
                          ) : isSearchTool ? (
                            <Search className="h-3.5 w-3.5" />
                          ) : (
                            <Wrench className="h-3.5 w-3.5" />
                          )}
                          <span>{tc.tool}</span>
                        </div>

                        <div className="flex items-center gap-1.5">
                          {tc.self_corrected && (
                            <span className="inline-flex items-center gap-1 rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
                              <RefreshCw className="h-2.5 w-2.5" />
                              SQL Self-Corrected
                            </span>
                          )}
                          {tc.grader_retried && (
                            <span className="inline-flex items-center gap-1 rounded bg-violet-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-violet-300">
                              <RefreshCw className="h-2.5 w-2.5" />
                              Grader Rewrote Query
                            </span>
                          )}
                          {typeof tc.latency_ms === "number" && (
                            <span className="font-mono text-[10px] text-slate-400">
                              {Math.round(tc.latency_ms)}ms
                            </span>
                          )}
                        </div>
                      </div>

                      <p className="mt-1.5 text-[11px] text-slate-300">{tc.summary}</p>

                      {tc.rewritten_query && (
                        <p className="mt-1 text-[11px] text-violet-300">
                          Rewritten query: <span className="font-mono">{tc.rewritten_query}</span>
                        </p>
                      )}

                      {tc.sql && (
                        <div className="mt-2">
                          <button
                            type="button"
                            onClick={() => toggleSql(key)}
                            className="inline-flex items-center gap-1 text-[11px] font-medium text-cyan-400 hover:text-cyan-300"
                          >
                            {isSqlOpen ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                            <Terminal className="h-3 w-3" />
                            {isSqlOpen ? "Hide Generated SQL" : "Inspect Generated SQL"}
                          </button>
                          {isSqlOpen && (
                            <pre className="mt-1.5 overflow-x-auto rounded bg-obsidian p-2 font-mono text-[11px] text-emerald-300 border border-slate-800">
                              {tc.sql}
                            </pre>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
