"""Composition root wiring all 5 team modules into a 3-model HarnessController."""

from __future__ import annotations

import httpx

from src.config import Settings
from src.harness import HarnessController
from src.quota import QuotaManager
from src.retrieval import DualPathRetriever
from src.router import DefaultRouter
from src.stem import StemSandbox
from src.vnpt_client import MockVNPTTransport, build_vnpt_models


def build_harness(
    settings: Settings | None = None,
    mock_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[HarnessController, httpx.AsyncClient]:
    """Assemble HarnessController from .env Settings + team module implementations."""
    cfg = settings or Settings()
    effective_mock = mock_transport
    if effective_mock is None and cfg.use_mock_llm:
        effective_mock = MockVNPTTransport()

    models, http_client = build_vnpt_models(cfg, mock_transport=effective_mock)
    quota = QuotaManager(cfg)
    router = DefaultRouter(rc_pass_full_context=cfg.rc_pass_full_context)
    retriever = DualPathRetriever(
        kb_dir=cfg.offline_kb_dir,
        embedding_model=cfg.offline_embedding_model,
        reranker_model=cfg.offline_reranker_model,
    )
    stem_sandbox = StemSandbox()

    controller = HarnessController(
        settings=cfg,
        models=models,
        quota=quota,
        router=router,
        retriever=retriever,
        stem_sandbox=stem_sandbox,
    )
    return controller, http_client
