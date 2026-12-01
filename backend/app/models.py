from datetime import datetime
from typing import Optional

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    desc,
    func,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Service(Base):
    __tablename__ = "services"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True, nullable=False)
    tier: Mapped[str] = mapped_column(String(32), nullable=False)  # critical | high | medium
    owner_team: Mapped[str] = mapped_column(String(120), nullable=False)
    repo_url: Mapped[str] = mapped_column(String(255), nullable=False)
    sla_p99_ms: Mapped[float] = mapped_column(Float, nullable=False)

    deployments: Mapped[list["Deployment"]] = relationship(back_populates="service")
    metrics: Mapped[list["ServiceMetric"]] = relationship(back_populates="service")
    incidents: Mapped[list["Incident"]] = relationship(back_populates="service")


class ServiceDependency(Base):
    __tablename__ = "service_dependencies"
    __table_args__ = (
        UniqueConstraint("upstream_service_id", "downstream_service_id", name="uq_service_dep_pair"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    upstream_service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), nullable=False, index=True)
    downstream_service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), nullable=False, index=True)
    dependency_type: Mapped[str] = mapped_column(String(32), nullable=False)  # sync_http | grpc | redis_cache | kafka_async
    criticality: Mapped[str] = mapped_column(String(16), nullable=False)  # hard | soft

    upstream_service: Mapped["Service"] = relationship(foreign_keys=[upstream_service_id])
    downstream_service: Mapped["Service"] = relationship(foreign_keys=[downstream_service_id])


class Deployment(Base):
    __tablename__ = "deployments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), nullable=False, index=True)
    commit_hash: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    author: Mapped[str] = mapped_column(String(120), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    rollback_command: Mapped[str] = mapped_column(Text, nullable=False)
    deployed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="success")  # success | rolled_back | failed

    service: Mapped["Service"] = relationship(back_populates="deployments")


class ServiceMetric(Base):
    __tablename__ = "service_metrics"
    __table_args__ = (
        Index("ix_service_metrics_service_recorded_desc", "service_id", desc("recorded_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    p50_ms: Mapped[float] = mapped_column(Float, nullable=False)
    p95_ms: Mapped[float] = mapped_column(Float, nullable=False)
    p99_ms: Mapped[float] = mapped_column(Float, nullable=False)
    error_rate_pct: Mapped[float] = mapped_column(Float, nullable=False)
    cpu_pct: Mapped[float] = mapped_column(Float, nullable=False)
    memory_pct: Mapped[float] = mapped_column(Float, nullable=False)
    rps: Mapped[float] = mapped_column(Float, nullable=False)

    service: Mapped["Service"] = relationship(back_populates="metrics")


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # SEV1 | SEV2 | SEV3
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # open | mitigated | resolved
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    root_cause_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    resolution_action: Mapped[str] = mapped_column(Text, nullable=False, default="")
    caused_by_deployment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True
    )

    service: Mapped["Service"] = relationship(back_populates="incidents")
    caused_by_deployment: Mapped[Optional["Deployment"]] = relationship()


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        Index(
            "ix_knowledge_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_knowledge_chunks_tsv_gin", "tsv", postgresql_using="gin"),
        Index("ix_knowledge_chunks_meta", "service_name", "doc_type", "severity"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    doc_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    doc_type: Mapped[str] = mapped_column(String(32), nullable=False)  # postmortem | runbook | pr_description
    service_name: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    severity: Mapped[Optional[str]] = mapped_column(String(16), index=True, nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(384), nullable=False)
    tsv: Mapped[Optional[str]] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(content, ''))",
            persisted=True,
        ),
    )
