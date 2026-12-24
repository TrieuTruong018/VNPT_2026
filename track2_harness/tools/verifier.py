"""Pre-finish output verifier gate (Terminus-KIRA double-confirmation pattern).

Owner: Phan Thanh Tâm (@tampth-de) — branch: feat/shell-verifier

Nhiệm vụ của module này:
- Trước khi chấp nhận `finish_task(summary)`, tự động chạy script kiểm tra trong container:
  1. Liệt kê các tệp đã tạo trong `/app/output/` (kích thước, không được rỗng).
  2. Kiểm tra cú pháp mọi file `.json` (`json.load`) và `.csv` (UTF-8, đọc được header & dòng).
  3. Kiểm tra `.xlsx` (TODO Thanh Tâm: nếu có `libreoffice`, chạy convert/recalc vào `/tmp` để bắt lỗi công thức `#REF!`, `#NAME?`, `#VALUE!`).
  4. Kiểm tra các thư mục read-only (nếu task nêu không được sửa `/app/files`, `/app/du_lieu_cu`, `/app/chia_se`).
- Trả báo cáo ngắn gọn cho model rà soát cuối cùng trước khi kết thúc lượt.
"""

from __future__ import annotations

from track2_harness.protocols import EnvAdapter, ToolResult, ToolSpec

FINISH_TASK_SPEC = ToolSpec(
    name="finish_task",
    description=(
        "Gọi công cụ này khi bạn tin rằng đã hoàn tất toàn bộ yêu cầu và đã lưu kết quả đúng định dạng. "
        "Hệ thống sẽ tự động kiểm tra sơ bộ các tệp trong /app/output/ trước khi đóng nhiệm vụ."
    ),
    parameters={
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "Tóm tắt ngắn những gì đã hoàn thành và kiểm chứng."}
        },
        "required": ["summary"],
    },
)

VERIFY_SCRIPT = r"""python3 - <<'PY'
import csv, json, pathlib, sys
out = pathlib.Path("/app/output")
if not out.exists():
    print("WARN: /app/output does not exist")
    sys.exit(0)
files = sorted(p for p in out.rglob("*") if p.is_file())
print(f"OUTPUT_FILES={len(files)}")
errors = []
for p in files:
    sz = p.stat().st_size
    print(f" - {p} ({sz} bytes)")
    if sz == 0:
        errors.append(f"EMPTY_FILE: {p}")
    elif p.suffix.lower() == ".json":
        try:
            json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"INVALID_JSON: {p} ({exc})")
    elif p.suffix.lower() == ".csv":
        try:
            with p.open("r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            if not rows:
                errors.append(f"EMPTY_CSV: {p}")
        except Exception as exc:
            errors.append(f"INVALID_CSV: {p} ({exc})")
if errors:
    print("ERRORS:")
    for e in errors:
        print(" !", e)
    sys.exit(2)
print("VERIFY_OK")
PY
"""


class OutputVerifier:
    """Default `finish_task` verifier implementing `VerifierToolProtocol`."""

    async def verify_outputs(
        self,
        env: EnvAdapter,
        summary: str,
        read_only_dirs: tuple[str, ...] = (),
    ) -> ToolResult:
        res = await env.exec(VERIFY_SCRIPT, timeout_sec=30)
        # TODO (Thanh Tâm): add LibreOffice formula recalculation check for .xlsx outputs
        # and optional snapshot integrity check for `read_only_dirs`.
        ok = res.exit_code == 0 and not res.timed_out
        msg = f"[finish_verify ok={ok}]\n{res.stdout.strip()}"
        if res.stderr.strip():
            msg += f"\n[STDERR]\n{res.stderr.strip()}"
        return ToolResult(
            output=msg,
            is_error=not ok,
            metadata={"verified_ok": ok, "summary": summary, "checked_dirs": list(read_only_dirs)},
        )
