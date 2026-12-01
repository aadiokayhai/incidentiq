from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.embeddings import chunk_text, embed_query, embed_texts, rerank_pairs
from app.models import KnowledgeChunk


class RetrievedChunkTrace(BaseModel):
    chunk_id: int
    doc_id: str
    doc_type: str
    service_name: str
    severity: Optional[str] = None
    title: str
    content: str
    source_url: str = ""
    dense_rank: Optional[int] = None
    lexical_rank: Optional[int] = None
    rrf_score: float = 0.0
    rerank_score: float = 0.0


class GraderDecision(BaseModel):
    relevant: bool = Field(
        description="True if retrieved chunks provide actionable root-cause or mitigation evidence."
    )
    rewritten_query: str = Field(
        default="",
        description="Broadened search query if relevant is False.",
    )
    drop_filters: bool = Field(
        default=False,
        description="True if metadata filters were too restrictive.",
    )


@dataclass
class HybridSearchResult:
    chunks: list[RetrievedChunkTrace] = field(default_factory=list)
    grader_retried: bool = False
    rewritten_query: Optional[str] = None
    initial_query: str = ""


_HYBRID_CTE_SQL = text("""
WITH filtered AS (
    SELECT id, doc_id, doc_type, service_name, severity, title, content, source_url, embedding, tsv
    FROM knowledge_chunks
    WHERE (CAST(:service_name AS text) IS NULL OR service_name = CAST(:service_name AS text))
      AND (CAST(:doc_type AS text) IS NULL OR doc_type = CAST(:doc_type AS text))
      AND (CAST(:severity AS text) IS NULL OR severity = CAST(:severity AS text))
),
dense AS (
    SELECT id, ROW_NUMBER() OVER (ORDER BY embedding <=> CAST(:query_vec AS vector)) AS dense_rank
    FROM filtered
    ORDER BY embedding <=> CAST(:query_vec AS vector)
    LIMIT 30
),
lexical AS (
    SELECT id, ROW_NUMBER() OVER (
        ORDER BY ts_rank_cd(tsv, websearch_to_tsquery('english', :query_text)) DESC
    ) AS lexical_rank
    FROM filtered
    WHERE tsv @@ websearch_to_tsquery('english', :query_text)
    ORDER BY ts_rank_cd(tsv, websearch_to_tsquery('english', :query_text)) DESC
    LIMIT 30
),
fused AS (
    SELECT
        COALESCE(d.id, l.id) AS id,
        d.dense_rank,
        l.lexical_rank,
        COALESCE(1.0 / (60.0 + d.dense_rank), 0.0) + COALESCE(1.0 / (60.0 + l.lexical_rank), 0.0) AS rrf_score
    FROM dense d
    FULL OUTER JOIN lexical l ON d.id = l.id
    ORDER BY rrf_score DESC
    LIMIT 15
)
SELECT f.id AS chunk_id, f.doc_id, f.doc_type, f.service_name, f.severity, f.title, f.content, f.source_url,
       fu.dense_rank, fu.lexical_rank, fu.rrf_score
FROM fused fu
JOIN filtered f ON f.id = fu.id
ORDER BY fu.rrf_score DESC
""")


def _format_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def _single_pass_hybrid(
    db: Session,
    query: str,
    service_name: Optional[str] = None,
    doc_type: Optional[str] = None,
    severity: Optional[str] = None,
    top_k: int = 4,
) -> list[RetrievedChunkTrace]:
    q_vec = _format_pgvector(embed_query(query))
    rows = db.execute(
        _HYBRID_CTE_SQL,
        {
            "query_vec": q_vec,
            "query_text": query,
            "service_name": service_name,
            "doc_type": doc_type,
            "severity": severity,
        },
    ).mappings().all()
    if not rows:
        return []
    docs = [f"{r['title']}\n{r['content']}" for r in rows]
    rerank_scores = rerank_pairs(query, docs)
    scored: list[RetrievedChunkTrace] = []
    for row, r_score in zip(rows, rerank_scores):
        scored.append(
            RetrievedChunkTrace(
                chunk_id=int(row["chunk_id"]),
                doc_id=str(row["doc_id"]),
                doc_type=str(row["doc_type"]),
                service_name=str(row["service_name"]),
                severity=row["severity"],
                title=str(row["title"]),
                content=str(row["content"]),
                source_url=str(row["source_url"] or ""),
                dense_rank=int(row["dense_rank"]) if row["dense_rank"] is not None else None,
                lexical_rank=int(row["lexical_rank"]) if row["lexical_rank"] is not None else None,
                rrf_score=round(float(row["rrf_score"]), 5),
                rerank_score=round(float(r_score), 4),
            )
        )
    scored.sort(key=lambda c: c.rerank_score, reverse=True)
    return scored[:top_k]


def _grade_and_rewrite(query: str, chunks: list[RetrievedChunkTrace], has_filters: bool) -> GraderDecision:
    if not chunks:
        broadened = re.sub(r"\b(INC-\d+-\d+|PR-\d+|[0-9a-f]{7,40})\b", "", query).strip()
        return GraderDecision(relevant=False, rewritten_query=broadened or query, drop_filters=has_filters)
    top_score = max(c.rerank_score for c in chunks)
    threshold = get_settings().RETRIEVAL_RERANK_THRESHOLD
    try:
        from app.llm import get_llm

        llm = get_llm(temperature=0.0).with_structured_output(GraderDecision)
        preview = "\n---\n".join(
            f"[{c.doc_id}] ({c.service_name}, {c.doc_type}, score={c.rerank_score}): {c.title} - {c.content[:320]}"
            for c in chunks[:3]
        )
        prompt = (
            "You are a strict SRE Retrieval Grader. Decide if the retrieved chunks contain relevant "
            "root-cause, error-code, or runbook mitigation evidence for the query.\n"
            f"Query: {query}\nFilters active: {has_filters}\nChunks:\n{preview}\n"
            "If off-topic or missing the error, set relevant=False, write a broader rewritten_query, "
            "and set drop_filters=True if filters hid cross-service postmortems."
        )
        decision = llm.invoke(prompt)
        if isinstance(decision, GraderDecision):
            return decision
    except Exception:
        pass
    if top_score < threshold:
        return GraderDecision(relevant=False, rewritten_query=f"{query} root cause mitigation runbook", drop_filters=has_filters)
    return GraderDecision(relevant=True)


def hybrid_search_with_grader(
    db: Session,
    query: str,
    service_name: Optional[str] = None,
    doc_type: Optional[str] = None,
    severity: Optional[str] = None,
    top_k: int = 4,
    enable_grader: bool = True,
) -> HybridSearchResult:
    initial_chunks = _single_pass_hybrid(db, query, service_name, doc_type, severity, top_k)
    if not enable_grader:
        return HybridSearchResult(chunks=initial_chunks, initial_query=query)
    has_filters = any(v is not None for v in (service_name, doc_type, severity))
    decision = _grade_and_rewrite(query, initial_chunks, has_filters=has_filters)
    if decision.relevant:
        return HybridSearchResult(chunks=initial_chunks, initial_query=query)
    retry_query = (decision.rewritten_query or query).strip()
    retried = _single_pass_hybrid(
        db,
        retry_query,
        None if decision.drop_filters else service_name,
        None if decision.drop_filters else doc_type,
        None if decision.drop_filters else severity,
        top_k,
    )
    return HybridSearchResult(
        chunks=retried if retried else initial_chunks,
        grader_retried=True,
        rewritten_query=retry_query,
        initial_query=query,
    )


def ingest_document(
    db: Session,
    doc_id: str,
    doc_type: str,
    service_name: str,
    title: str,
    content: str,
    severity: Optional[str] = None,
    source_url: str = "",
) -> int:
    pieces = chunk_text(content)
    if not pieces:
        return 0
    vectors = embed_texts(pieces)
    rows = [
        KnowledgeChunk(
            doc_id=doc_id,
            doc_type=doc_type,
            service_name=service_name,
            severity=severity,
            title=title if idx == 0 else f"{title} (Part {idx + 1})",
            content=piece,
            source_url=source_url,
            embedding=vec,
        )
        for idx, (piece, vec) in enumerate(zip(pieces, vectors))
    ]
    db.add_all(rows)
    db.commit()
    return len(rows)
