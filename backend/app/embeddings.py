from __future__ import annotations

import os
import threading
from typing import Sequence

import numpy as np
from fastembed import TextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder

from app.config import get_settings

_embed_lock = threading.Lock()
_rerank_lock = threading.Lock()
_dense_model: TextEmbedding | None = None
_reranker_model: TextCrossEncoder | None = None


def _ensure_cache_dir() -> str:
    settings = get_settings()
    os.makedirs(settings.FASTEMBED_CACHE_PATH, exist_ok=True)
    return settings.FASTEMBED_CACHE_PATH


def get_dense_model() -> TextEmbedding:
    global _dense_model
    if _dense_model is None:
        with _embed_lock:
            if _dense_model is None:
                settings = get_settings()
                _dense_model = TextEmbedding(
                    model_name=settings.EMBEDDING_MODEL,
                    cache_dir=_ensure_cache_dir(),
                )
    return _dense_model


def get_reranker_model() -> TextCrossEncoder:
    global _reranker_model
    if _reranker_model is None:
        with _rerank_lock:
            if _reranker_model is None:
                settings = get_settings()
                _reranker_model = TextCrossEncoder(
                    model_name=settings.RERANKER_MODEL,
                    cache_dir=_ensure_cache_dir(),
                )
    return _reranker_model


def is_dense_ready() -> bool:
    return _dense_model is not None


def is_reranker_ready() -> bool:
    return _reranker_model is not None


def embed_texts(texts: Sequence[str], batch_size: int = 32) -> list[list[float]]:
    if not texts:
        return []
    vectors: list[list[float]] = []
    for vec in get_dense_model().embed(list(texts), batch_size=batch_size):
        arr = np.asarray(vec, dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        if norm > 0:
            arr = arr / norm
        vectors.append(arr.tolist())
    return vectors


def embed_query(query: str) -> list[float]:
    vecs = embed_texts([query], batch_size=1)
    return vecs[0] if vecs else [0.0] * get_settings().EMBEDDING_DIM


def rerank_pairs(query: str, documents: Sequence[str]) -> list[float]:
    if not documents:
        return []
    scores = list(get_reranker_model().rerank(query, list(documents)))
    return [float(s) for s in scores]


def chunk_text(text: str, max_words: int = 280, overlap_words: int = 45) -> list[str]:
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return []
    words = cleaned.split(" ")
    if len(words) <= max_words:
        return [cleaned]
    chunks: list[str] = []
    step = max(1, max_words - overlap_words)
    for start in range(0, len(words), step):
        piece = " ".join(words[start : start + max_words])
        if piece:
            chunks.append(piece)
        if start + max_words >= len(words):
            break
    return chunks
