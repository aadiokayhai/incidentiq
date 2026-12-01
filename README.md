# IncidentIQ

**Multi-hop SRE incident triage agent combining Hybrid RAG, Self-Correcting Text-to-SQL, time-windowed telemetry diagnostics, and dependency cascade tracing.**

IncidentIQ automates root-cause analysis (RCA) across noisy microservice topologies. Instead of dumping raw logs into a single prompt, a stateful triage agent decomposes alerts, queries structured telemetry via SQL, retrieves runbooks and postmortems through a self-reflective hybrid search pipeline, isolates historical windows from live outage noise, and outputs citation-grounded RCA reports in a real-time observability UI.

---

## Evaluation Benchmark (40-Query Suite)

Evaluated end-to-end via [`backend/eval/run_eval.py`](backend/eval/run_eval.py) against [`backend/eval/benchmark_queries.json`](backend/eval/benchmark_queries.json) (results logged in [`backend/eval/eval_results.json`](backend/eval/eval_results.json)):

| Metric | Baseline / First-Pass | IncidentIQ Final |
| :--- | :---: | :---: |
| **Text-to-SQL Execution Accuracy (15q)** | 100.0% (First-Pass) | **100.0%** (Post-Self-Correction) |
| **Retrieval Recall@5 (15q)** | 80.0% (Dense) / 46.7% (FTS) | **96.7%** (Hybrid RRF + Rerank + Grader) |
| **Retrieval MRR (15q)** | 0.800 (Dense) / 0.800 (FTS) | **0.967** (Hybrid RRF + Rerank + Grader) |
| **Multi-Hop Culprit Accuracy (10q)** | — | **100.0%** (10/10) |
| **Citation Faithfulness (10q)** | — | **100.0%** |
| **End-to-End Triage Latency (P50 / P95)** | — | **16.99s / 79.36s** |

*Note: On the 15-query retrieval benchmark, the self-reflective relevance grader triggered 3 query-rewrite retries to recover hard edge cases.*

---

## Architecture

```text
+-------------------------------------------------------------------+
|               Next.js + Tailwind Observability UI                 |
|  AgentTracePanel | DependencyCascade | TelemetryChart | RcaReport |
+---------------------------------+---------------------------------+
                                  | REST / Streaming API
                                  v
+-------------------------------------------------------------------+
|                     FastAPI Backend (app/main.py)                 |
|              Multi-Hop Triage Agent (app/agent.py)                |
+-------+-------------------------+-------------------------+-------+
        |                         |                         |
        v                         v                         v
+---------------+       +-------------------+       +-----------------------+
| Hybrid RAG    |       | Text-to-SQL Tool  |       | Diagnostic Tools      |
| (retrieval.py)|       | (sql_tool.py)     |       | (diagnostic_tools.py) |
| - Dense + FTS |       | - Schema-aware    |       | - hours_ago windowing |
| - RRF Fusion  |       | - Self-correction |       | - 14d trimmed baseline|
| - Reranking   |       |   retry loop      |       | - Dependency cascade  |
| - RAG Grader  |       +-------------------+       +-----------------------+
+---------------+
```

### Key Engineering Highlights
- **Time-Windowed Diagnostics:** `hours_ago` lookback windows + 14-day trimmed baselines isolate historical incidents from live outage noise.
- **Self-Reflective Hybrid RAG:** Dense + FTS search fused via RRF, reranked, and verified by a relevance grader with query rewriting.
- **Grounded RCA Reports:** Every culprit service, blast radius, and fix cites verified tool outputs (`100%` citation faithfulness).

## Quick Start
```bash
git clone [https://github.com/aadiokayhai/incidentiq.git](https://github.com/aadiokayhai/incidentiq.git) && cd incidentiq
cp .env.example .env
docker compose up --build
```

- **Frontend:** `http://localhost:3000` | **Backend:** `http://localhost:8000`
- **Benchmark:** `cd backend && PYTHONPATH=. python3 eval/run_eval.py`
