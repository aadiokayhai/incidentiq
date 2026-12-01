from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agent import run_triage
from app.database import SessionLocal
from app.embeddings import embed_query
from app.retrieval import _format_pgvector, hybrid_search_with_grader
from app.sql_tool import run_text_to_sql


def _normalize_scalar(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return round(float(val), 2)
    s = str(val).strip()
    try:
        return round(float(s), 2)
    except ValueError:
        return s.lower()


def _extract_first_value(rows: List[Dict[str, Any]]) -> Any:
    if not rows:
        return None
    first_row = rows[0]
    if not first_row:
        return None
    return next(iter(first_row.values()))


def _values_match(pred: Any, gold: Any) -> bool:
    p = _normalize_scalar(pred)
    g = _normalize_scalar(gold)
    if p is None or g is None:
        return False
    if isinstance(p, float) and isinstance(g, float):
        return abs(p - g) <= max(0.5, abs(g) * 0.03)
    return str(p) == str(g)


def _dense_only_doc_ids(db: Session, query: str, service_name: str | None, top_k: int = 5) -> List[str]:
    q_vec = _format_pgvector(embed_query(query))
    sql = text("""
        SELECT doc_id
        FROM knowledge_chunks
        WHERE (CAST(:service_name AS text) IS NULL OR service_name = CAST(:service_name AS text))
        ORDER BY embedding <=> CAST(:query_vec AS vector)
        LIMIT :top_k
    """)
    rows = db.execute(sql, {"query_vec": q_vec, "service_name": service_name, "top_k": top_k}).all()
    return list(dict.fromkeys(str(r[0]) for r in rows))


def _fts_only_doc_ids(db: Session, query: str, service_name: str | None, top_k: int = 5) -> List[str]:
    sql = text("""
        SELECT doc_id
        FROM knowledge_chunks
        WHERE (CAST(:service_name AS text) IS NULL OR service_name = CAST(:service_name AS text))
          AND tsv @@ websearch_to_tsquery('english', :query_text)
        ORDER BY ts_rank_cd(tsv, websearch_to_tsquery('english', :query_text)) DESC
        LIMIT :top_k
    """)
    rows = db.execute(sql, {"query_text": query, "service_name": service_name, "top_k": top_k}).all()
    return list(dict.fromkeys(str(r[0]) for r in rows))


def _recall_and_mrr(retrieved_ids: List[str], expected_ids: List[str]) -> tuple[float, float]:
    if not expected_ids:
        return 1.0, 1.0
    hits = sum(1 for eid in expected_ids if eid in retrieved_ids[:5])
    recall = hits / len(expected_ids)
    rr = 0.0
    for rank, did in enumerate(retrieved_ids[:5], start=1):
        if did in expected_ids:
            rr = 1.0 / rank
            break
    return recall, rr


def run_benchmark() -> Dict[str, Any]:
    eval_dir = Path(__file__).resolve().parent
    suite = json.loads((eval_dir / "benchmark_queries.json").read_text(encoding="utf-8"))
    db = SessionLocal()

    try:
        # 1. Text-to-SQL Evaluation (15 queries)
        sql_first_pass = 0
        sql_post_corr = 0
        sql_details = []
        for item in suite["sql_queries"]:
            gold_row = db.execute(text(item["ground_truth_sql"])).mappings().first()
            gold_val = _extract_first_value([dict(gold_row)]) if gold_row else None

            res = run_text_to_sql(db, item["question"], max_retries=2)
            pred_val = _extract_first_value(res.get("rows", [])) if res.get("success") else None
            matched = _values_match(pred_val, gold_val)
            self_corrected = bool(res.get("self_corrected"))

            if matched:
                sql_post_corr += 1
                if not self_corrected:
                    sql_first_pass += 1

            sql_details.append({
                "id": item["id"],
                "matched": matched,
                "self_corrected": self_corrected,
                "gold": gold_val,
                "pred": pred_val,
            })

        total_sql = len(suite["sql_queries"])
        sql_first_acc = round((sql_first_pass / total_sql) * 100, 1)
        sql_final_acc = round((sql_post_corr / total_sql) * 100, 1)

        print("[Eval] Stage 1 (SQL) complete. Starting Stage 2 (Retrieval)...", flush=True)
        # 2. Hybrid Retrieval Evaluation (15 queries)
        dense_recalls, dense_mrrs = [], []
        fts_recalls, fts_mrrs = [], []
        hybrid_recalls, hybrid_mrrs = [], []
        grader_retries = 0

        for item in suite["retrieval_queries"]:
            q = item["query"]
            svc = item.get("service_name")
            expected = item["expected_doc_ids"]

            d_ids = _dense_only_doc_ids(db, q, svc, top_k=5)
            f_ids = _fts_only_doc_ids(db, q, svc, top_k=5)
            h_res = hybrid_search_with_grader(db, q, service_name=svc, top_k=5, enable_grader=True)
            h_ids = list(dict.fromkeys(c.doc_id for c in h_res.chunks))
            if h_res.grader_retried:
                grader_retries += 1

            dr, dm = _recall_and_mrr(d_ids, expected)
            fr, fm = _recall_and_mrr(f_ids, expected)
            hr, hm = _recall_and_mrr(h_ids, expected)
            dense_recalls.append(dr); dense_mrrs.append(dm)
            fts_recalls.append(fr); fts_mrrs.append(fm)
            hybrid_recalls.append(hr); hybrid_mrrs.append(hm)

        db.commit()
        print("[Eval] Stage 2 (Retrieval) complete. Starting Stage 3 (E2E Triage)...", flush=True)
        # 3. End-to-End Multi-Hop Cascading RCA Evaluation (10 queries)
        culprit_hits = 0
        total_citations = 0
        faithful_citations = 0
        e2e_latencies_sec: List[float] = []
        e2e_details = []

        for idx, item in enumerate(suite["e2e_queries"], 1):
            print(f"[Eval] E2E [{idx}/{len(suite['e2e_queries'])}] {item['id']}...", flush=True)
            t0 = time.perf_counter()
            triage = run_triage(query=item["query"])
            elapsed_s = round(time.perf_counter() - t0, 2)
            e2e_latencies_sec.append(elapsed_s)

            report = triage.report
            pred_culprit = (report.culprit_service if report else "").strip().lower()
            expected_culprit = item["expected_culprit"].strip().lower()
            culprit_ok = pred_culprit == expected_culprit
            if culprit_ok:
                culprit_hits += 1

            retrieved_ids = {c.get("doc_id") for c in triage.retrieved_chunks}
            cited_ids = [p.doc_id for p in (report.historical_precedents if report else [])]
            removed_ungrounded = report.ungrounded_citations_removed if report else []

            total_citations += len(cited_ids) + len(removed_ungrounded)
            faithful_citations += sum(1 for cid in cited_ids if cid in retrieved_ids)

            e2e_details.append({
                "id": item["id"],
                "expected_culprit": expected_culprit,
                "predicted_culprit": pred_culprit,
                "culprit_correct": culprit_ok,
                "latency_s": elapsed_s,
            })

        total_e2e = len(suite["e2e_queries"])
        culprit_acc = round((culprit_hits / total_e2e) * 100, 1)
        citation_faith = round((faithful_citations / max(1, total_citations)) * 100, 1)
        sorted_lat = sorted(e2e_latencies_sec)
        p50_s = round(statistics.median(sorted_lat), 2)
        p95_idx = min(len(sorted_lat) - 1, int(round(0.95 * (len(sorted_lat) - 1))))
        p95_s = round(sorted_lat[p95_idx], 2)

        results = {
            "status": "completed",
            "total_queries": total_sql + len(suite["retrieval_queries"]) + total_e2e,
            "sql_metrics": {
                "query_count": total_sql,
                "first_pass_accuracy_pct": sql_first_acc,
                "post_self_correction_accuracy_pct": sql_final_acc,
                "details": sql_details,
            },
            "retrieval_metrics": {
                "query_count": len(suite["retrieval_queries"]),
                "dense_only": {
                    "recall_at_5": round(statistics.mean(dense_recalls) * 100, 1),
                    "mrr": round(statistics.mean(dense_mrrs), 3),
                },
                "fts_only": {
                    "recall_at_5": round(statistics.mean(fts_recalls) * 100, 1),
                    "mrr": round(statistics.mean(fts_mrrs), 3),
                },
                "hybrid_rrf_rerank_grader": {
                    "recall_at_5": round(statistics.mean(hybrid_recalls) * 100, 1),
                    "mrr": round(statistics.mean(hybrid_mrrs), 3),
                    "grader_retries_triggered": grader_retries,
                },
            },
            "e2e_metrics": {
                "query_count": total_e2e,
                "culprit_identification_accuracy_pct": culprit_acc,
                "citation_faithfulness_pct": citation_faith,
                "latency_p50_sec": p50_s,
                "latency_p95_sec": p95_s,
                "details": e2e_details,
            },
        }

        out_path = eval_dir / "eval_results.json"
        out_path.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")

        md = f"""
### IncidentIQ Evaluation Benchmark Summary (40 Queries)

| Metric | Baseline / First-Pass | IncidentIQ Final |
| :--- | :---: | :---: |
| **Text-to-SQL Execution Accuracy (15q)** | {sql_first_acc}% (First-Pass) | **{sql_final_acc}%** (Post-Self-Correction) |
| **Retrieval Recall@5 (15q)** | {results['retrieval_metrics']['dense_only']['recall_at_5']}% (Dense) / {results['retrieval_metrics']['fts_only']['recall_at_5']}% (FTS) | **{results['retrieval_metrics']['hybrid_rrf_rerank_grader']['recall_at_5']}%** (Hybrid + Rerank + Grader) |
| **Retrieval MRR (15q)** | {results['retrieval_metrics']['dense_only']['mrr']} (Dense) / {results['retrieval_metrics']['fts_only']['mrr']} (FTS) | **{results['retrieval_metrics']['hybrid_rrf_rerank_grader']['mrr']}** (Hybrid + Rerank + Grader) |
| **Multi-Hop Culprit Accuracy (10q)** | — | **{culprit_acc}%** |
| **Citation Faithfulness (10q)** | — | **{citation_faith}%** |
| **End-to-End Triage Latency (P50 / P95)** | — | **{p50_s}s / {p95_s}s** |
"""
        print(md)
        return results
    finally:
        try:
            db.close()
        except Exception:
            pass


if __name__ == "__main__":
    run_benchmark()
