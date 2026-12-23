"""Central configuration loaded from environment / .env via pydantic-settings."""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from src.schemas import ModelTier


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Official 2026 BTC environment variables (VNPT-AI-Hackathon-2026_LLM-API-Integration_v1.0.pdf)
    vnptai_api_key: str = ""
    vnptai_base_url: str = ""
    vnptai_models: str = (
        "vnptai-hackathon-2026/v-swift,"
        "vnptai-hackathon-2026/v-flash,"
        "vnptai-hackathon-2026/v-pro"
    )

    # VNPT Auth & Endpoint (supports both 2026 OpenAI-compatible gateway & legacy mode)
    vnpt_llm_virtual_key: str = ""
    vnpt_token_id: str = ""
    vnpt_token_key: str = ""
    vnpt_auth_mode: Literal["virtual_key", "legacy_headers"] = "virtual_key"
    vnpt_api_base_url: str = "https://api.genai.vnpt.vn/llm/v1"
    vnpt_path_rewrite: bool = False

    # 3 official 2026 models (+ legacy aliases for backwards compatibility)
    vnpt_flash_model: str = "vnptai-hackathon-2026/v-flash"
    vnpt_swift_model: str = "vnptai-hackathon-2026/v-swift"
    vnpt_pro_model: str = "vnptai-hackathon-2026/v-pro"
    vnpt_small_model: str = ""
    vnpt_large_model: str = ""
    vnpt_embedding_model: str = "vnptai_hackathon_embedding"

    # Relaxed 2026 local quota caps (gateway enforces real limits via HTTP 429)
    flash_hourly_limit: int = 300
    flash_daily_limit: int = 3000
    swift_hourly_limit: int = 300
    swift_daily_limit: int = 3000
    pro_hourly_limit: int = 300
    pro_daily_limit: int = 3000

    # Reasoning & context control (Wave 2 accuracy-first defaults)
    pro_reasoning_effort: Literal["low", "medium", "xhigh", "none"] = "medium"
    pro_max_tokens: int = 8192
    fast_enable_thinking: bool = True
    fast_max_tokens: int = 8192
    rc_pass_full_context: bool = True

    # Agent turns & STEM tool toggle (Image 1 Req #1 & #3)
    pro_tool_max_turns: int = 8
    default_max_turns: int = 3
    enable_stem_tool: bool = False  # A/B verdict on 30 val STEM: OFF=30/30 (3.86s) vs ON=30/30 (7.05s)

    # Retry / backoff policy for HTTP 429 & transient errors
    retry_max_attempts: int = 4
    retry_min_wait_sec: float = 5.0
    retry_max_wait_sec: float = 30.0

    # Verify & Escalate gate
    min_answer_logprob_margin: float = 0.65
    max_escalations_per_sample: int = 1
    request_timeout_sec: float = 90.0
    use_mock_llm: bool = False
    openai_agents_disable_tracing: bool = True

    # Offline local models & KB (Members 3 & 5)
    offline_embedding_model: str = "AITeamVN/Vietnamese_Embedding_v2"
    offline_reranker_model: str = "AITeamVN/Vietnamese_Reranker"
    offline_kb_dir: str = "artifacts/offline_kb"

    def effective_api_key(self) -> str:
        """Prefer official 2026 VNPTAI_API_KEY, falling back to VNPT_LLM_VIRTUAL_KEY."""
        return (self.vnptai_api_key or self.vnpt_llm_virtual_key).strip()

    def resolved_chat_base_url(self) -> str:
        """Normalize base URL so AsyncOpenAI posts to /chat/completions cleanly."""
        raw = (self.vnptai_base_url or self.vnpt_api_base_url).rstrip("/")
        if self.vnpt_path_rewrite and raw.endswith("/data-service"):
            return f"{raw}/v1"
        return raw

    def model_name_for_tier(self, tier: ModelTier) -> str:
        if tier == "flash":
            return self.vnpt_flash_model
        if tier == "swift":
            return self.vnpt_swift_model or self.vnpt_small_model or "vnptai-hackathon-2026/v-swift"
        return self.vnpt_pro_model or self.vnpt_large_model or "vnptai-hackathon-2026/v-pro"

    def endpoint_slug_for_model(self, model_name: str) -> str:
        """Map legacy model identifier (underscore or hyphen) to VNPT URL slug."""
        low = model_name.lower()
        if "large" in low:
            return (self.vnpt_large_model or "vnptai_hackathon_large").replace("_", "-")
        if "small" in low:
            return (self.vnpt_small_model or "vnptai_hackathon_small").replace("_", "-")
        return model_name.replace("_", "-")
