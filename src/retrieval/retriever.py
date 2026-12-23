"""Member 3 — Dual-Path Context Retriever & GPU fp16 Vietnamese Reranker.

Implements `RetrieverProtocol` from `src/schemas.py`.

TODO (Member 3):
1. `rerank_rc_passages`: replace the Day-1 lexical overlap scorer with
   `AITeamVN/Vietnamese_Reranker` (CUDA 12.2, fp16, MAX_LENGTH=2304, loaded once).
2. `query_offline_kb`: wire `bm25s` + `underthesea` word segmentation fused with
   `AITeamVN/Vietnamese_Embedding_v2` + FAISS index built by `data_process.py --build`,
   then rerank top-20 candidates to `top_k` using `AITeamVN/Vietnamese_Reranker`.
"""

from __future__ import annotations

import re
from pathlib import Path

from src.schemas import QuestionSample, RetrievedContext, RouteDecision


def _tokenize_simple(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def split_rc_passages(text: str) -> list[str]:
    """Split multi-passage Vietnamese reading comprehension text into clean chunks."""
    # Common dataset delimiters: [1], -- Đoạn văn 1 --, -- Document 1 --
    markers = r"(?=\[\d+\]\s*(?:Tiêu đề|Title)|--\s*(?:Đoạn văn|Document)\s*\d+\s*--)"
    parts = [p.strip() for p in re.split(markers, text) if p.strip()]
    if len(parts) > 1:
        return parts
    # Fallback: split by double newlines or fixed overlapping windows
    paras = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    if len(paras) > 1:
        return paras
    win, stride = 1200, 900
    chunks: list[str] = []
    for start in range(0, len(text), stride):
        chunk = text[start : start + win].strip()
        if chunk:
            chunks.append(chunk)
        if start + win >= len(text):
            break
    return chunks


class DualPathRetriever:
    """Day-1 baseline dual-path retriever ready for Member 3's ML stack."""

    def __init__(
        self,
        kb_dir: str | Path = "artifacts/offline_kb",
        embedding_model: str = "AITeamVN/Vietnamese_Embedding_v2",
        reranker_model: str = "AITeamVN/Vietnamese_Reranker",
    ) -> None:
        self.kb_dir = Path(kb_dir)
        self.embedding_model = embedding_model
        self.reranker_model = reranker_model
        self._kb_ready = (self.kb_dir / "manifest.json").exists()

    def rerank_rc_passages(self, question: str, top_k: int = 4) -> RetrievedContext:
        """Compress long RC prompt (3K-8.7K chars) to top_k most relevant passages.

        Baseline uses fast token overlap; Member 3 swaps in `AITeamVN/Vietnamese_Reranker` fp16.
        """
        passages = split_rc_passages(question)
        if len(passages) <= top_k:
            return RetrievedContext(
                chunks=passages,
                source="rc_rerank",
                scores=[1.0] * len(passages),
            )

        # Assume actual query sits near the end of RC text when separated
        tail_query = question[-400:]
        q_tokens = _tokenize_simple(tail_query)
        scored: list[tuple[float, str]] = []
        for idx, p in enumerate(passages):
            p_tokens = _tokenize_simple(p)
            overlap = len(q_tokens & p_tokens) / max(len(q_tokens), 1)
            # Keep slight preference for trailing question chunk if present
            if idx == len(passages) - 1:
                overlap += 0.2
            scored.append((overlap, p))

        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[:top_k]
        return RetrievedContext(
            chunks=[c for _, c in top],
            source="rc_rerank",
            scores=[round(s, 4) for s, _ in top],
        )

    def query_offline_kb(self, query: str, top_k: int = 4) -> RetrievedContext:
        """Query pre-built Offline Hybrid KB (bm25s+underthesea + Embedding v2 + Reranker).

        Returns empty context safely until Member 3 runs `data_process.py --build`.
        """
        if not self._kb_ready:
            return RetrievedContext(chunks=[], source="none", scores=[])

        # TODO (Member 3): Load bm25s + FAISS index from self.kb_dir, fuse with RRF, rerank.
        return RetrievedContext(chunks=[], source="offline_kb", scores=[])

    def retrieve(
        self,
        sample: QuestionSample,
        route: RouteDecision,
        top_k: int = 4,
    ) -> RetrievedContext:
        if route.needs_rc_rerank:
            query_with_choices = f"{sample.question}\n{sample.format_choices()}"
            return self.rerank_rc_passages(query_with_choices, top_k=top_k)
        if route.needs_kb:
            return self.query_offline_kb(sample.question, top_k=top_k)
        return RetrievedContext(chunks=[], source="none", scores=[])
