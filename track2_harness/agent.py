"""Harbor BaseAgent entrypoint for the VNPT AI Hackathon 2026 Track 2 harness.

Owner: Lac Anh Doan Tran (Lead) — branch: feat/core-loop
Kết nối các module độc lập của 5 thành viên qua `track2_harness/protocols.py`.
"""

from __future__ import annotations

from typing import Any

try:
    from harbor.agents.base import AgentCapabilities, BaseAgent
    from harbor.agents.terminus_2.terminus_2 import Terminus2
except ImportError:
    class AgentCapabilities:  # type: ignore[no-redef]
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    class Terminus2:  # type: ignore[no-redef]
        MODEL_CONNECTION = None

    class BaseAgent:  # type: ignore[no-redef]
        pass


class VNPTAgent(BaseAgent):
    """Adaptive Track 2 harness (native tool calling + VProPacer + observation masking)."""

    MODEL_CONNECTION = Terminus2.MODEL_CONNECTION
    capabilities = AgentCapabilities(base_url=True, atif=True)

    @staticmethod
    def name() -> str:
        return "vnpt-track2-harness"

    def version(self) -> str:
        return "0.1.0"

    async def setup(self, environment: Any) -> None:
        return None

    async def run(self, instruction: str, environment: Any, context: Any) -> None:
        # TODO (Lead - feat/core-loop):
        # 1. Read self.model_connection (resolved_base_url, api_key) & os.environ["VNPTAI_MODELS"].
        # 2. Run Bootstrapper().inspect(env) to capture Turn 0 environment snapshot.
        # 3. Build active tools (add gui_action only when bootstrap.gui_mode != "none").
        # 4. Run bounded native tool-calling loop:
        #    - Route Turn 1 / gui_action / retry-after-2-errors / finish verify -> v-pro (effort="medium") via VProPacer
        #    - Route routine shell / Python / OCR / parallel tools -> v-swift (enable_thinking=False)
        #    - Route context compaction (>44K) -> v-flash (128K)
        # 5. Flush TrajectoryWriter (ATIF v1.8, raw base64 stripped) after every step.
        # 6. Let Harbor INFRA_ERRORS bubble when retries are exhausted.
        raise NotImplementedError("VNPTAgent.run() will be wired once parallel PRs merge.")
