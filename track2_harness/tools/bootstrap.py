"""Turn 0 environment bootstrapper (Meta-Harness pattern, 0 LLM token).

Owner: Phan Thanh Tâm (@tampth-de) — branch: feat/shell-verifier

Nhiệm vụ của module này:
- Trước khi gọi LLM lần đầu (Turn 0), chạy 1 lệnh shell nhẹ duy nhất trong container để chụp:
  1. Thư mục hiện tại (`pwd`) và cây file trong `/app` (`/app/files`, `/app/du_lieu_cu`, `/app/chia_se`, `/app/output`).
  2. File credential có sẵn: `/app/.session` (HTTP cookie ERP/Mail) và `/app/.gui_token` (HTTP Desktop GUI).
  3. Chế độ GUI: `"http"` (có `/app/.gui_token` hoặc `gui.local`), `"x11"` (có `DISPLAY=:99` / `/tmp/.X11-unix/X99`), hay `"none"`.
  4. Các dịch vụ nội bộ đang chạy (`shop.local`, `mail.local`, `erp.local`, `gui.local`).
  5. Danh sách công cụ CLI & Python library CÓ SẴN (`python3`, `pdftotext`, `libreoffice`, `curl`,
     `xdotool`, `import`, `xclip`, `openpyxl`, `requests`, `PIL`, `pypdf`) để model KHÔNG lãng phí turn đi cài.
"""

from __future__ import annotations

from track2_harness.protocols import BootstrapInfo, EnvAdapter

PROBE_COMMAND = r"""
echo "===CWD==="; pwd
echo "===TREE==="; find /app -maxdepth 3 -not -path '*/.*' 2>/dev/null | sort | head -n 120
echo "===TOKENS==="
[ -f /app/.session ] && echo "SESSION=1" || echo "SESSION=0"
[ -f /app/.gui_token ] && echo "GUI_TOKEN=1" || echo "GUI_TOKEN=0"
[ -e /tmp/.X11-unix/X99 ] && echo "X11_99=1" || echo "X11_99=0"
echo "===CLI==="
for c in curl pdftotext pdftoppm libreoffice xdotool import xclip tesseract hexdump; do
  command -v "$c" >/dev/null 2>&1 && echo "$c=1" || echo "$c=0"
done
echo "===PYLIBS==="
python3 -c "
for m in ['requests','openpyxl','pypdf','fitz','PIL','bs4','pandas']:
    try:
        __import__(m); print(f'py:{m}=1')
    except Exception:
        print(f'py:{m}=0')
" 2>/dev/null || true
"""


def parse_bootstrap_output(raw: str) -> BootstrapInfo:
    """Parse stdout of `PROBE_COMMAND` into a structured `BootstrapInfo`."""
    sections: dict[str, list[str]] = {}
    current = ""
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("===") and s.endswith("==="):
            current = s.strip("=")
            sections.setdefault(current, [])
        elif current:
            sections[current].append(line)

    cwd = sections.get("CWD", ["/app"])[0].strip() if sections.get("CWD") else "/app"
    files_tree = "\n".join(sections.get("TREE", []))

    flags: dict[str, bool] = {}
    for sec in ("TOKENS", "CLI", "PYLIBS"):
        for ln in sections.get(sec, []):
            if "=" in ln:
                k, _, v = ln.strip().partition("=")
                flags[k.strip()] = v.strip() == "1"

    has_session = flags.get("SESSION", False)
    has_gui_token = flags.get("GUI_TOKEN", False)
    has_x11 = flags.get("X11_99", False)
    gui_mode = "http" if has_gui_token else ("x11" if has_x11 else "none")
    installed = {k: v for k, v in flags.items() if k not in ("SESSION", "GUI_TOKEN", "X11_99")}

    # TODO (Thanh Tâm): probe reachable *.local hosts (shop.local, mail.local, erp.local, gui.local)
    # safely via python socket/urllib with 1s timeout without mutating any state.
    reachable: tuple[str, ...] = ()

    summary = (
        f"cwd={cwd} | gui_mode={gui_mode} | session_cookie={has_session} | "
        f"available_tools={sorted(k for k, v in installed.items() if v)}"
    )
    return BootstrapInfo(
        cwd=cwd,
        files_tree=files_tree,
        has_session_cookie=has_session,
        has_gui_token=has_gui_token,
        has_x11_display=has_x11,
        gui_mode=gui_mode,  # type: ignore[arg-type]
        reachable_services=reachable,
        installed_tools=installed,
        raw_summary=summary,
    )


class Bootstrapper:
    """Default Turn 0 bootstrapper implementing `BootstrapperProtocol`."""

    async def inspect(self, env: EnvAdapter) -> BootstrapInfo:
        res = await env.exec(PROBE_COMMAND, timeout_sec=15)
        return parse_bootstrap_output(res.stdout)
