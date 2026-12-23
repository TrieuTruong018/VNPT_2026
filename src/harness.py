"""3-model Harness Controller & Verify-Escalate Gate for VNPT 2026.

Routing:
- `flash` (128K): full long reading comprehension (thinking OFF)
- `swift` (64K): general & standard VN knowledge (thinking OFF)
- `pro` (64K): STEM 10-opt, safety/refusal traps & max +1 escalation (reasoning_effort)
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from agents import (
    Agent,
    GuardrailFunctionOutput,
    ModelSettings,
    OpenAIChatCompletionsModel,
    OutputGuardrailTripwireTriggered,
    RunErrorHandlerInput,
    RunErrorHandlerResult,
    Runner,
    function_tool,
    output_guardrail,
)

from src.config import Settings
from src.quota import QuotaManager
from src.schemas import (
    ModelTier,
    QuestionSample,
    RetrievedContext,
    RetrieverProtocol,
    RouteDecision,
    RouterProtocol,
    SampleTrace,
    StemSandboxProtocol,
)
from src.stem.prompts import get_system_prompt
from src.vnpt_client import (
    extract_answer_logprob_margin,
    get_last_call_logprobs,
    reset_last_call_logprobs,
)


def _build_user_prompt(
    sample: QuestionSample,
    context: RetrievedContext,
    route: RouteDecision,
) -> str:
    parts: list[str] = []
    rendered_ctx = context.render(max_chars=3200)
    if rendered_ctx:
        parts.append(f"Ngữ cảnh tham khảo:\n{rendered_ctx}")
        if route.task_type == "reading_comprehension":
            parts.append(f"Câu hỏi gốc (cuối đoạn):\n{sample.question[-500:]}")
        else:
            parts.append(f"Câu hỏi:\n{sample.question}")
    else:
        # Full-context 128K RC mode or zero-KB mode: pass full question verbatim
        parts.append(f"Câu hỏi:\n{sample.question}")

    parts.append(f"Các lựa chọn:\n{sample.format_choices()}")
    return "\n\n".join(parts)


class HarnessController:
    """Budget-bounded orchestrator wrapping VNPT 2026 flash/swift/pro via openai-agents."""

    def __init__(
        self,
        settings: Settings,
        models: dict[ModelTier, OpenAIChatCompletionsModel],
        quota: QuotaManager,
        router: RouterProtocol,
        retriever: RetrieverProtocol,
        stem_sandbox: StemSandboxProtocol,
    ) -> None:
        self.settings = settings
        self.models = models
        self.quota = quota
        self.router = router
        self.retriever = retriever
        self.stem_sandbox = stem_sandbox

    def _build_model_settings(
        self, tier: ModelTier, tool_choice: str | None = None
    ) -> ModelSettings:
        if tier == "pro":
            extra_body: dict[str, Any] = {
                "logprobs": True,
                "response_format": {"type": "json_object"},
            }
            if self.settings.pro_reasoning_effort != "none":
                extra_body["reasoning_effort"] = self.settings.pro_reasoning_effort
            return ModelSettings(
                max_tokens=self.settings.pro_max_tokens,
                top_logprobs=5,
                tool_choice=tool_choice,
                extra_body=extra_body,
            )

        if self.settings.fast_enable_thinking:
            # Per 2026 PDF §3.2-3.3: omit temperature=0.0 when thinking is ON; use >=8192 max_tokens
            return ModelSettings(
                max_tokens=self.settings.fast_max_tokens,
                top_logprobs=5,
                tool_choice=tool_choice,
                extra_body={
                    "logprobs": True,
                    "response_format": {"type": "json_object"},
                    "chat_template_kwargs": {"enable_thinking": True},
                },
            )

        return ModelSettings(
            temperature=0.0,
            max_tokens=min(self.settings.fast_max_tokens, 512),
            top_logprobs=5,
            tool_choice=tool_choice,
            extra_body={
                "logprobs": True,
                "response_format": {"type": "json_object"},
                "chat_template_kwargs": {"enable_thinking": False},
            },
        )

    def _make_agent(
        self,
        tier: ModelTier,
        route: RouteDecision,
        tool_used_flag: list[bool],
        tool_choice: str | None = None,
        override_tools: list[Any] | None = None,
    ) -> Agent[Any]:
        valid_labels = route.valid_labels
        router_ref = self.router
        sandbox_ref = self.stem_sandbox

        @output_guardrail
        async def valid_label_guardrail(
            ctx: Any, agent: Agent[Any], output: Any
        ) -> GuardrailFunctionOutput:
            parsed = router_ref.parse_answer(str(output), valid_labels)
            return GuardrailFunctionOutput(
                output_info={"parsed_answer": parsed, "valid_labels": valid_labels},
                tripwire_triggered=parsed is None,
            )

        if override_tools is not None:
            tools = override_tools
        else:
            tools = []
            if route.needs_stem_tool and self.settings.enable_stem_tool:

                @function_tool
                def eval_math(expression: str) -> str:
                    """Evaluate a math/SymPy/LaTeX expression in a timeout-bounded subprocess."""
                    tool_used_flag[0] = True
                    res = sandbox_ref.evaluate_expression(expression, timeout_sec=2.5)
                    if res.error:
                        return f"ERROR: {res.error}"
                    return res.computed_value or "EMPTY"

                tools.append(eval_math)

        return Agent(
            name=f"vnpt_{tier}_{route.task_type}",
            instructions=get_system_prompt(route),
            model=self.models[tier],
            model_settings=self._build_model_settings(tier, tool_choice=tool_choice),
            tools=tools,
            output_guardrails=[valid_label_guardrail],
        )

    async def _run_once(
        self,
        tier: ModelTier,
        route: RouteDecision,
        user_prompt: str,
        tool_used_flag: list[bool],
    ) -> tuple[str | None, float | None, float | None, str | None]:
        """Run one bounded agent pass and extract (answer, ans_lp, margin, error)."""
        holder = reset_last_call_logprobs()
        agent = self._make_agent(tier, route, tool_used_flag)
        use_tool_turns = route.needs_stem_tool and self.settings.enable_stem_tool
        max_turns = (
            self.settings.pro_tool_max_turns
            if use_tool_turns
            else self.settings.default_max_turns
        )

        async def _on_max_turns(
            err_input: RunErrorHandlerInput[Any],
        ) -> RunErrorHandlerResult:
            history = list(err_input.run_data.history)
            history.append(
                {
                    "role": "user",
                    "content": (
                        "Bạn đã dùng hết lượt gọi công cụ. Dựa trên toàn bộ kết quả và suy luận ở trên, "
                        "KHÔNG gọi thêm công cụ nào nữa. Hãy chốt ngay duy nhất một đối tượng JSON hợp lệ: "
                        '{"reasoning_brief": "<ngắn 1 câu>", "answer": "<CHỮ_CÁI>"}'
                    ),
                }
            )
            finalizer_agent = self._make_agent(
                tier,
                route,
                tool_used_flag,
                tool_choice="none",
                override_tools=agent.tools,
            )
            try:
                fin_res = await self.quota.call_with_retry(
                    lambda: Runner.run(finalizer_agent, history, max_turns=1)
                )
                return RunErrorHandlerResult(final_output=fin_res.final_output)
            except Exception:
                # Fallback if gateway rejects tool_choice="none" with tool-call history
                digest_parts: list[str] = []
                for item in err_input.run_data.new_items[-6:]:
                    raw = getattr(item, "output", None) or getattr(item, "raw_item", None)
                    if raw is not None:
                        digest_parts.append(str(raw)[:400])
                digest_text = "\n".join(digest_parts)
                fallback_prompt = (
                    f"{user_prompt}\n\n"
                    f"Tóm tắt kết quả suy luận/công cụ trước đó:\n{digest_text}\n\n"
                    "Không gọi công cụ. Chốt ngay duy nhất JSON: "
                    '{"reasoning_brief": "<ngắn 1 câu>", "answer": "<CHỮ_CÁI>"}'
                )
                bare_agent = self._make_agent(
                    tier,
                    route,
                    tool_used_flag,
                    tool_choice=None,
                    override_tools=[],
                )
                fin_res = await self.quota.call_with_retry(
                    lambda: Runner.run(bare_agent, fallback_prompt, max_turns=1)
                )
                return RunErrorHandlerResult(final_output=fin_res.final_output)

        async def _invoke() -> Any:
            return await Runner.run(
                agent,
                user_prompt,
                max_turns=max_turns,
                error_handlers={"max_turns": _on_max_turns},
            )

        try:
            result = await self.quota.call_with_retry(_invoke)
            raw_out = str(result.final_output or "")
            parsed = self.router.parse_answer(raw_out, route.valid_labels)
            ans_lp, margin = extract_answer_logprob_margin(
                get_last_call_logprobs(holder), route.valid_labels
            )
            return parsed, ans_lp, margin, None
        except OutputGuardrailTripwireTriggered:
            ans_lp, margin = extract_answer_logprob_margin(
                get_last_call_logprobs(holder), route.valid_labels
            )
            return None, ans_lp, margin, "output_guardrail_triggered"
        except Exception as exc:
            return None, None, None, f"{type(exc).__name__}: {str(exc)[:180]}"

    def _fallback_answer(self, route: RouteDecision) -> str:
        if route.is_harmful_intent and route.refusal_choice_label in route.valid_labels:
            return route.refusal_choice_label
        return route.valid_labels[0]

    async def solve(self, sample: QuestionSample) -> SampleTrace:
        t0 = time.time()
        route = self.router.route(sample)
        context = self.retriever.retrieve(sample, route)
        user_prompt = _build_user_prompt(sample, context, route)

        model_calls: list[ModelTier] = []
        tool_used_flag = [False]
        escalated = False
        fallback_used = False
        err_msg: str | None = None

        acquired = await self.quota.acquire_for_primary(route.target_model)
        if acquired == "exhausted":
            return SampleTrace(
                qid=sample.qid,
                final_answer=self._fallback_answer(route),
                elapsed_sec=round(time.time() - t0, 4),
                task_type=route.task_type,
                primary_model=route.target_model,
                model_calls=[],
                escalated=False,
                stem_tool_used=False,
                context_source=context.source,
                fallback_used=True,
                error="quota_exhausted",
            )

        model_calls.append(acquired)
        answer, ans_lp, margin, err_msg = await self._run_once(
            acquired, route, user_prompt, tool_used_flag
        )

        # Verify & Escalate Gate: flash/swift -> pro (strictly max +1)
        needs_escalation = (
            acquired in ("flash", "swift")
            and self.settings.max_escalations_per_sample >= 1
            and (
                answer is None
                or (
                    margin is not None
                    and margin < self.settings.min_answer_logprob_margin
                )
            )
        )
        if needs_escalation and await self.quota.acquire_for_escalation():
            escalated = True
            model_calls.append("pro")
            esc_ans, esc_lp, esc_margin, esc_err = await self._run_once(
                "pro", route, user_prompt, tool_used_flag
            )
            if esc_ans is not None:
                answer = esc_ans
                ans_lp = esc_lp
                margin = esc_margin
                err_msg = None
            elif esc_err:
                err_msg = f"primary={err_msg}; escalation={esc_err}"

        if answer is None or answer not in route.valid_labels:
            answer = self._fallback_answer(route)
            fallback_used = True

        return SampleTrace(
            qid=sample.qid,
            final_answer=answer,
            elapsed_sec=round(time.time() - t0, 4),
            task_type=route.task_type,
            primary_model=acquired,
            model_calls=model_calls,
            escalated=escalated,
            answer_logprob=ans_lp,
            logprob_margin=margin,
            stem_tool_used=tool_used_flag[0],
            context_source=context.source,
            fallback_used=fallback_used,
            error=err_msg,
        )

    def solve_sync(self, sample: QuestionSample) -> SampleTrace:
        return asyncio.run(self.solve(sample))
