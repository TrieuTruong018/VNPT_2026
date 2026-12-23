"""BTC Track 2 sequential inference entrypoint with per-item flush & --resume."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import time
from pathlib import Path

from src.config import Settings
from src.registry import build_harness
from src.schemas import QuestionSample, SampleTrace
from src.vnpt_client import MockVNPTTransport


def _load_resumed_traces(trace_out: Path | None) -> dict[str, SampleTrace]:
    resumed: dict[str, SampleTrace] = {}
    if not trace_out or not trace_out.exists():
        return resumed
    with trace_out.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                tr = SampleTrace.model_validate_json(line)
                resumed[tr.qid] = tr
            except Exception:
                continue
    return resumed


async def run_pipeline(
    input_path: Path,
    output_dir: Path,
    trace_out: Path | None = None,
    use_mock: bool = False,
    limit: int | None = None,
    resume: bool = False,
) -> dict:
    raw_items = json.loads(input_path.read_text(encoding="utf-8"))
    if limit is not None:
        raw_items = raw_items[:limit]
    samples = [QuestionSample(**item) for item in raw_items]

    resumed_map = _load_resumed_traces(trace_out) if resume else {}

    settings = Settings()
    if use_mock:
        settings = settings.model_copy(update={"use_mock_llm": True})
    mock_transport = MockVNPTTransport() if use_mock else None

    controller, http_client = build_harness(settings=settings, mock_transport=mock_transport)
    output_dir.mkdir(parents=True, exist_ok=True)
    sub_path = output_dir / "submission.csv"
    time_path = output_dir / "submission_time.csv"
    if trace_out:
        trace_out.parent.mkdir(parents=True, exist_ok=True)

    reused_count = 0
    trace_mode = "a" if (resume and trace_out and trace_out.exists()) else "w"
    trace_file = trace_out.open(trace_mode, encoding="utf-8") if trace_out else None
    try:
        with (
            sub_path.open("w", encoding="utf-8", newline="") as f_sub,
            time_path.open("w", encoding="utf-8", newline="") as f_time,
        ):
            w_sub = csv.writer(f_sub)
            w_time = csv.writer(f_time)
            w_sub.writerow(["qid", "answer"])
            w_time.writerow(["qid", "answer", "time"])

            for idx, sample in enumerate(samples, start=1):
                is_reused = sample.qid in resumed_map
                if is_reused:
                    trace = resumed_map[sample.qid]
                    elapsed = trace.elapsed_sec
                    reused_count += 1
                else:
                    start = time.time()
                    trace = await controller.solve(sample)
                    elapsed = round(time.time() - start, 4)

                w_sub.writerow([sample.qid, trace.final_answer])
                w_time.writerow([sample.qid, trace.final_answer, f"{elapsed:.4f}"])
                f_sub.flush()
                f_time.flush()
                if trace_file and not is_reused:
                    trace_file.write(trace.model_dump_json() + "\n")
                    trace_file.flush()

                if idx % 15 == 0 or idx == len(samples):
                    print(
                        f"[predict] {idx}/{len(samples)} done "
                        f"(reused={reused_count}, calls={controller.quota.calls_used})",
                        flush=True,
                    )
    finally:
        if trace_file:
            trace_file.close()
        await http_client.aclose()

    return {
        "samples": len(samples),
        "reused_from_resume": reused_count,
        "submission_csv": str(sub_path),
        "submission_time_csv": str(time_path),
        "calls_used": controller.quota.calls_used,
        "escalations_skipped_quota": controller.quota.escalations_skipped_quota,
        "primary_downgrades": controller.quota.primary_downgrades,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="VNPT AI Track 2 Predict Entrypoint")
    parser.add_argument("--input", type=Path, default=Path("/code/private_test.json"))
    parser.add_argument("--output-dir", type=Path, default=Path("."))
    parser.add_argument("--trace-out", type=Path, default=None)
    parser.add_argument("--mock", action="store_true", help="Run offline with MockVNPTTransport")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--resume", action="store_true", help="Skip qids already in --trace-out")
    args = parser.parse_args()

    stats = asyncio.run(
        run_pipeline(
            input_path=args.input,
            output_dir=args.output_dir,
            trace_out=args.trace_out,
            use_mock=args.mock,
            limit=args.limit,
            resume=args.resume,
        )
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
