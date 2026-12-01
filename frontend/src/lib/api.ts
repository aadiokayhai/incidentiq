import type {
  ApproveRollbackResponse,
  HealthResponse,
  StatsResponse,
  StreamCallbacks,
  TriageResponse,
} from "@/types/incidentiq";

const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || "http://localhost:8000";

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const text = await res.text().catch(() => res.statusText);
    throw new Error(text || `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export const getHealth = () => apiFetch<HealthResponse>("/api/health");
export const getStats = () => apiFetch<StatsResponse>("/api/stats");
export const getEvalSummary = () =>
  apiFetch<Record<string, unknown>>("/api/eval-summary");

export const approveRollback = (threadId: string) =>
  apiFetch<ApproveRollbackResponse>(
    `/api/triage/${encodeURIComponent(threadId)}/approve-rollback`,
    { method: "POST" }
  );

export const simulateOutage = (scenario: string) =>
  apiFetch<Record<string, unknown>>("/api/simulate/outage", {
    method: "POST",
    body: JSON.stringify({ scenario }),
  });

export const ingestKnowledge = (payload: {
  doc_id: string;
  doc_type: "postmortem" | "runbook" | "pr_description";
  service_name: string;
  title: string;
  content: string;
  severity?: "SEV1" | "SEV2" | "SEV3";
}) =>
  apiFetch<Record<string, unknown>>("/api/knowledge/ingest", {
    method: "POST",
    body: JSON.stringify(payload),
  });

export const resolveAndLearn = (
  incidentId: number,
  payload: {
    root_cause_summary: string;
    resolution_action: string;
    culprit_service: string;
    mitigation_steps: string[];
  }
) =>
  apiFetch<Record<string, unknown>>(
    `/api/incidents/${incidentId}/resolve-and-learn`,
    { method: "POST", body: JSON.stringify(payload) }
  );

export async function streamTriage(
  query: string,
  callbacks: StreamCallbacks,
  signal?: AbortSignal
): Promise<void> {
  const res = await fetch(`${API_BASE}/api/triage/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query }),
    signal,
  });

  if (!res.ok || !res.body) {
    const errText = await res.text().catch(() => "Stream connection failed");
    callbacks.onError?.(errText);
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const frames = buffer.split("\n\n");
    buffer = frames.pop() || "";

    for (const frame of frames) {
      let eventName = "message";
      const dataLines: string[] = [];

      for (const line of frame.split("\n")) {
        if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trim());
        }
      }

      if (!dataLines.length) continue;
      try {
        const parsed = JSON.parse(dataLines.join("\n"));
        if (eventName === "hop_start") {
          callbacks.onHopStart?.(parsed);
        } else if (eventName === "tool_end") {
          callbacks.onToolEnd?.(parsed);
        } else if (eventName === "hitl_required") {
          callbacks.onHitlRequired?.(parsed);
        } else if (eventName === "final") {
          callbacks.onFinal?.(parsed as TriageResponse);
        } else if (eventName === "error") {
          callbacks.onError?.(parsed.detail || "Agent execution error");
        }
      } catch {
        // Ignore malformed partial frame
      }
    }
  }
}
