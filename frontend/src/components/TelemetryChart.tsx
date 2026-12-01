"use client";

import React, { useMemo, useState } from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Activity, GitCommit } from "lucide-react";
import type { ChartPoint, DeployMarker } from "@/types/incidentiq";

interface Props {
  chartData: ChartPoint[];
  deployMarkers: DeployMarker[];
  culpritService?: string;
}

function formatTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(11, 16);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

export default function TelemetryChart({
  chartData,
  deployMarkers,
  culpritService,
}: Props) {
  const services = useMemo(
    () => Array.from(new Set(chartData.map((p) => p.service_name))),
    [chartData]
  );

  const [selectedService, setSelectedService] = useState<string>("");

  const activeService = useMemo(() => {
    if (selectedService && services.includes(selectedService)) return selectedService;
    if (culpritService && services.includes(culpritService)) return culpritService;
    return services[0] || "";
  }, [selectedService, services, culpritService]);

  const filteredData = useMemo(() => {
    if (!activeService) return [];
    return chartData
      .filter((p) => p.service_name === activeService)
      .sort((a, b) => new Date(a.recorded_at).getTime() - new Date(b.recorded_at).getTime())
      .map((p) => ({
        ...p,
        timeLabel: formatTime(p.recorded_at),
      }));
  }, [chartData, activeService]);

  const activeMarkers = useMemo(() => {
    if (!activeService || !filteredData.length) return [];
    const dataTimes = filteredData.map((d) => ({
      ts: new Date(d.recorded_at).getTime(),
      label: d.timeLabel,
    }));

    return deployMarkers
      .filter((m) => m.service_name === activeService)
      .map((m) => {
        const mTs = new Date(m.deployed_at).getTime();
        let closest = dataTimes[0];
        let minDiff = Math.abs(mTs - closest.ts);
        for (const pt of dataTimes) {
          const diff = Math.abs(mTs - pt.ts);
          if (diff < minDiff) {
            minDiff = diff;
            closest = pt;
          }
        }
        return { ...m, snapLabel: closest.label };
      });
  }, [deployMarkers, activeService, filteredData]);

  return (
    <div className="rounded-xl border border-slate-800/80 bg-panel p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-cyan-400" />
          <h3 className="text-sm font-semibold text-slate-100">
            Live Telemetry & Deployment Markers
          </h3>
        </div>

        {services.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {services.map((svc) => {
              const isSelected = svc === activeService;
              const isCulprit = svc === culpritService;
              return (
                <button
                  key={svc}
                  type="button"
                  onClick={() => setSelectedService(svc)}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${
                    isSelected
                      ? "bg-cyan-500/20 text-cyan-300 ring-1 ring-cyan-500/50"
                      : "bg-slate-900/80 text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {svc}
                  {isCulprit ? " • culprit" : ""}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {filteredData.length === 0 ? (
        <div className="flex h-60 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
          Run an incident triage query to render p99 latency, error rate, and deploy markers.
        </div>
      ) : (
        <>
          <div className="h-64 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={filteredData} margin={{ top: 10, right: 12, left: 0, bottom: 0 }}>
                <defs>
                  <linearGradient id="p99Grad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#22d3ee" stopOpacity={0.35} />
                    <stop offset="95%" stopColor="#22d3ee" stopOpacity={0.02} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis
                  dataKey="timeLabel"
                  stroke="#64748b"
                  tick={{ fontSize: 11 }}
                  minTickGap={24}
                />
                <YAxis
                  yAxisId="left"
                  stroke="#22d3ee"
                  tick={{ fontSize: 11 }}
                  unit="ms"
                />
                <YAxis
                  yAxisId="right"
                  orientation="right"
                  stroke="#f43f5e"
                  tick={{ fontSize: 11 }}
                  unit="%"
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: "#0f172a",
                    border: "1px solid #334155",
                    borderRadius: "8px",
                    fontSize: "12px",
                  }}
                />
                <Legend wrapperStyle={{ fontSize: "12px" }} />
                <Area
                  yAxisId="left"
                  type="monotone"
                  dataKey="p99_ms"
                  name="p99 Latency (ms)"
                  stroke="#22d3ee"
                  fill="url(#p99Grad)"
                  strokeWidth={2}
                />
                <Line
                  yAxisId="right"
                  type="monotone"
                  dataKey="error_rate_pct"
                  name="Error Rate (%)"
                  stroke="#f43f5e"
                  strokeWidth={2}
                  dot={false}
                />
                {activeMarkers.map((m, idx) => (
                  <ReferenceLine
                    key={`${m.commit_hash}-${idx}`}
                    yAxisId="left"
                    x={m.snapLabel}
                    stroke={m.status === "rolled_back" ? "#10b981" : "#f59e0b"}
                    strokeDasharray="4 4"
                    label={{
                      value: `${m.commit_hash.slice(0, 7)}${m.status === "rolled_back" ? " (RB)" : ""}`,
                      position: "insideTopRight",
                      fill: m.status === "rolled_back" ? "#34d399" : "#fbbf24",
                      fontSize: 10,
                    }}
                  />
                ))}
              </ComposedChart>
            </ResponsiveContainer>
          </div>

          {activeMarkers.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2">
              {activeMarkers.map((m, i) => (
                <div
                  key={`${m.commit_hash}-badge-${i}`}
                  className="flex items-center gap-1.5 rounded-md border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-200"
                >
                  <GitCommit className="h-3.5 w-3.5 text-amber-400" />
                  <span className="font-mono font-semibold">{m.commit_hash}</span>
                  {m.pr_number ? <span className="text-slate-400">PR #{m.pr_number}</span> : null}
                  {m.status === "rolled_back" && (
                    <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-300">
                      ROLLED BACK
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
