"use client";

import React from "react";
import { ArrowRight, GitBranch, AlertTriangle } from "lucide-react";
import type { DependencyNode } from "@/types/incidentiq";

interface Props {
  edges: DependencyNode[];
  culpritService?: string;
  victimServices?: string[];
}

export default function DependencyCascade({
  edges,
  culpritService,
  victimServices = [],
}: Props) {
  return (
    <div className="rounded-xl border border-slate-800/80 bg-panel p-4">
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <GitBranch className="h-4 w-4 text-violet-400" />
          <h3 className="text-sm font-semibold text-slate-100">
            Service Dependency Cascade
          </h3>
        </div>
        <span className="text-[11px] text-slate-400">
          {edges.length} traced {edges.length === 1 ? "edge" : "edges"}
        </span>
      </div>

      {edges.length === 0 ? (
        <div className="flex h-60 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
          Dependency hops appear here when the agent traces upstream/downstream blast radius.
        </div>
      ) : (
        <div className="space-y-2.5 max-h-64 overflow-y-auto pr-1">
          {edges.map((edge, idx) => {
            const upIsVictim = victimServices.includes(edge.upstream_service);
            const downIsCulprit = culpritService === edge.downstream_service;
            const upIsCulprit = culpritService === edge.upstream_service;

            return (
              <div
                key={`${edge.upstream_service}-${edge.downstream_service}-${idx}`}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-obsidian/70 px-3 py-2.5"
              >
                <div className="flex items-center gap-2">
                  <span
                    className={`rounded-md px-2 py-1 text-xs font-mono font-medium ${
                      upIsCulprit
                        ? "bg-rose-500/20 text-rose-300 ring-1 ring-rose-500/50"
                        : upIsVictim
                        ? "bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40"
                        : "bg-slate-800 text-slate-200"
                    }`}
                  >
                    {edge.upstream_service}
                  </span>

                  <div className="flex flex-col items-center">
                    <span className="text-[10px] uppercase tracking-wider text-slate-500">
                      {edge.dependency_type}
                    </span>
                    <ArrowRight className="h-3.5 w-3.5 text-slate-500" />
                  </div>

                  <span
                    className={`rounded-md px-2 py-1 text-xs font-mono font-medium ${
                      downIsCulprit
                        ? "bg-rose-500/25 text-rose-200 ring-1 ring-rose-500/60"
                        : edge.downstream_anomalous
                        ? "bg-orange-500/20 text-orange-300 ring-1 ring-orange-500/40"
                        : "bg-slate-800 text-slate-200"
                    }`}
                  >
                    {edge.downstream_service}
                  </span>
                </div>

                <div className="flex items-center gap-1.5">
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                      edge.criticality === "hard"
                        ? "bg-rose-500/15 text-rose-300"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {edge.criticality}
                  </span>

                  {(edge.downstream_anomalous || downIsCulprit) && (
                    <span className="inline-flex items-center gap-1 rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-rose-300">
                      <AlertTriangle className="h-3 w-3" />
                      {downIsCulprit ? "CULPRIT" : "ANOMALOUS"}
                    </span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
