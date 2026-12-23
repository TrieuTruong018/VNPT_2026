"""Frozen Pydantic v2 data models & Protocol plug-in contracts for Members 1–5.

Teammate ownership:
- Member 1 (Lead): src/config.py, src/quota.py, src/vnpt_client.py, src/harness.py, predict.py
- Member 2: src/router/         -> implements RouterProtocol
- Member 3: src/retrieval/      -> implements RetrieverProtocol + data_process.py
- Member 4: src/stem/           -> implements StemSandboxProtocol + prompts.py
- Member 5: eval/ + Dockerfile  -> consumes SampleTrace JSONL + submission CSVs
"""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

TaskType = Literal[
    "reading_comprehension",
    "stem_quant",
    "vn_knowledge",
    "safety_refusal",
    "general",
]
ModelTier = Literal["flash", "swift", "pro"]
ContextSource = Literal["rc_rerank", "offline_kb", "none"]


class QuestionSample(BaseModel):
    """Single item from val.json, test.json, or private_test.json."""

    qid: str
    question: str
    choices: list[str] = Field(min_length=2)
    answer: str | None = None

    def valid_labels(self) -> list[str]:
        """Return dynamic option letters covering 2..11+ choices (A, B, ..., K)."""
        return [chr(65 + i) for i in range(len(self.choices))]

    def format_choices(self) -> str:
        """Render choices as compact labeled lines for LLM prompts."""
        return "\n".join(f"{chr(65 + i)}. {text}" for i, text in enumerate(self.choices))


class RouteDecision(BaseModel):
    """Output contract of Member 2's router & safety-trap guard."""

    task_type: TaskType
    target_model: ModelTier
    needs_kb: bool = False
    needs_rc_rerank: bool = False
    needs_stem_tool: bool = False
    is_harmful_intent: bool = False
    refusal_choice_label: str | None = None
    valid_labels: list[str]
    reason: str = ""


class RetrievedContext(BaseModel):
    """Output contract of Member 3's dual-path context retriever & reranker."""

    chunks: list[str] = Field(default_factory=list)
    source: ContextSource = "none"
    scores: list[float] = Field(default_factory=list)

    def render(self, max_chars: int = 3200) -> str:
        if not self.chunks:
            return ""
        parts: list[str] = []
        used = 0
        for idx, chunk in enumerate(self.chunks, start=1):
            piece = f"[{idx}] {chunk.strip()}"
            if used + len(piece) > max_chars and parts:
                break
            parts.append(piece)
            used += len(piece)
        return "\n\n".join(parts)


class StemToolResult(BaseModel):
    """Output contract of Member 4's isolated SymPy/LaTeX sandbox."""

    executed: bool = False
    computed_value: str | None = None
    matched_label: str | None = None
    error: str | None = None


class AnswerOutput(BaseModel):
    """Structured JSON contract expected from VNPT LLM calls."""

    reasoning_brief: str = ""
    answer: str


class SampleTrace(BaseModel):
    """Per-sample execution trace consumed by Member 5's eval & error analysis."""

    qid: str
    final_answer: str
    elapsed_sec: float
    task_type: TaskType
    primary_model: ModelTier
    model_calls: list[ModelTier] = Field(default_factory=list)
    escalated: bool = False
    answer_logprob: float | None = None
    logprob_margin: float | None = None
    stem_tool_used: bool = False
    context_source: ContextSource = "none"
    fallback_used: bool = False
    error: str | None = None


@runtime_checkable
class RouterProtocol(Protocol):
    """Contract implemented by Member 2 (src/router/router.py)."""

    def route(self, sample: QuestionSample) -> RouteDecision: ...

    def parse_answer(self, raw_text: str, valid_labels: list[str]) -> str | None: ...


@runtime_checkable
class RetrieverProtocol(Protocol):
    """Contract implemented by Member 3 (src/retrieval/retriever.py)."""

    def retrieve(
        self,
        sample: QuestionSample,
        route: RouteDecision,
        top_k: int = 4,
    ) -> RetrievedContext: ...


@runtime_checkable
class StemSandboxProtocol(Protocol):
    """Contract implemented by Member 4 (src/stem/sandbox.py)."""

    def evaluate_expression(
        self,
        expression: str,
        timeout_sec: float = 2.5,
    ) -> StemToolResult: ...
