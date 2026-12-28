"""Offline pure-Python wheel provisioner (`openpyxl==3.1.5` + `et_xmlfile==2.0.0`).

Owner: Trần Cẩm Tú (@trancamtu3518) — Issue #29 (`feat/sprint-conditional-critic-openpyxl`).

Giải quyết điểm nghẽn Vòng 2 (môi trường offline, `--read-only`, `uid 65534`):
- Đóng gói sẵn 2 wheel pure-Python nhẹ (~269 KB) trong `track2_harness/vendor/wheels/`.
- Không cần mạng, không chạy `pip install`, không ghi vào filesystem của harness container.
- Khi bài có file `.xlsx`/`.xlsm` (hoặc đề bài yêu cầu Excel) mà container task thiếu `openpyxl`,
  tự động upload 2 wheel vào `/tmp/.vnpt_pylibs` của task container, giải nén bằng `zipfile`
  stdlib, xóa file `.whl` tạm để giữ `/tmp` gọn, và bật `PYTHONPATH=/tmp/.vnpt_pylibs` trong
  `run_shell` cùng cập nhật `BootstrapInfo` để LLM biết ngay từ Turn 0 là `openpyxl` đã sẵn sàng.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
import shlex
import zipfile
from dataclasses import dataclass

from track2_harness.protocols import BootstrapInfo, EnvAdapter
from track2_harness.tools.shell import exec_with_timeout

VENDOR_WHEELS_DIR = pathlib.Path(__file__).resolve().parent / "vendor" / "wheels"
CONTAINER_PYLIBS_DIR = "/tmp/.vnpt_pylibs"
REQUIRED_WHEELS: tuple[str, ...] = (
    "et_xmlfile-2.0.0-py3-none-any.whl",
    "openpyxl-3.1.5-py2.py3-none-any.whl",
)
PROVISION_TIMEOUT_SEC = 20

_XLSX_TREE_RE = re.compile(r"\.xls[xm]\b", re.IGNORECASE)
_XLSX_INSTRUCTION_RE = re.compile(
    r"(?:\.xls[xm]\b|\bopenpyxl\b|\bexcel\b|\bbảng tính\b|\bworkbook\b|\bworksheet\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class OfflineProvisionResult:
    """Structured result from attempting to provision bundled offline wheels."""

    attempted: bool
    provisioned: bool
    reason: str
    target_dir: str = CONTAINER_PYLIBS_DIR
    wheels_uploaded: tuple[str, ...] = ()
    updated_bootstrap: BootstrapInfo | None = None


def get_bundled_wheels(wheels_dir: pathlib.Path | None = None) -> list[pathlib.Path]:
    """Return paths to bundled pure-Python wheels, verifying all required files exist."""
    root = wheels_dir or VENDOR_WHEELS_DIR
    paths: list[pathlib.Path] = []
    for name in REQUIRED_WHEELS:
        candidate = root / name
        if not candidate.is_file():
            raise FileNotFoundError(f"Bundled offline wheel missing: {candidate}")
        paths.append(candidate)
    return paths


def should_provision_openpyxl(bootstrap: BootstrapInfo, instruction: str = "") -> bool:
    """Return True when the task likely uses Excel and container lacks `openpyxl`."""
    if bootstrap.installed_tools.get("py:openpyxl", False):
        return False
    if _XLSX_TREE_RE.search(bootstrap.files_tree or ""):
        return True
    if _XLSX_INSTRUCTION_RE.search(instruction or ""):
        return True
    return False


def extract_wheels_to_local_dir(
    dest_dir: pathlib.Path,
    *,
    wheels_dir: pathlib.Path | None = None,
) -> list[str]:
    """Extract bundled wheels into a local directory using stdlib `zipfile` (0 pip, 0 network)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    for whl in get_bundled_wheels(wheels_dir):
        with zipfile.ZipFile(whl, "r") as zf:
            for member in zf.infolist():
                # Reject path traversal defensively
                rel = pathlib.PurePosixPath(member.filename)
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"Unsafe member path in wheel {whl.name}: {member.filename}")
            zf.extractall(dest_dir)
        extracted.append(whl.name)
    return extracted


def build_extract_and_verify_command(
    wheel_names: list[str],
    *,
    target_dir: str = CONTAINER_PYLIBS_DIR,
) -> str:
    """Build a compact stdlib-only bash command to unzip uploaded wheels and verify import."""
    py_script = (
        "import os, sys, zipfile\n"
        f"dst = {target_dir!r}\n"
        f"wheels = {list(wheel_names)!r}\n"
        "for name in wheels:\n"
        "    p = os.path.join(dst, name)\n"
        "    with zipfile.ZipFile(p, 'r') as zf:\n"
        "        zf.extractall(dst)\n"
        "    os.remove(p)\n"
        "sys.path.insert(0, dst)\n"
        "import openpyxl\n"
        "print('OPENPYXL_READY=' + openpyxl.__version__)\n"
    )
    return (
        f"python3 -c {shlex.quote(py_script)} && "
        f"chmod -R a+rX {shlex.quote(target_dir)} 2>/dev/null || true"
    )


def update_bootstrap_with_openpyxl(
    bootstrap: BootstrapInfo,
    *,
    target_dir: str = CONTAINER_PYLIBS_DIR,
) -> BootstrapInfo:
    """Return a copy of `bootstrap` marking `py:openpyxl` available via offline bundle."""
    new_tools = dict(bootstrap.installed_tools)
    new_tools["py:openpyxl"] = True

    raw = bootstrap.raw_summary or ""
    avail = sorted(k for k, v in new_tools.items() if v)
    missing = sorted(k for k, v in new_tools.items() if not v)
    if "available_tools=" in raw:
        raw = re.sub(r"available_tools=\[[^\]]*\]", f"available_tools={avail}", raw)
    if "missing_tools=" in raw:
        raw = re.sub(r"missing_tools=\[[^\]]*\]", f"missing_tools={missing}", raw)
    note = f"offline_openpyxl=ready ({target_dir}, auto-PYTHONPATH in run_shell)"
    if note not in raw:
        raw = f"{raw} | {note}" if raw else note

    return dataclasses.replace(
        bootstrap,
        installed_tools=new_tools,
        raw_summary=raw,
    )


async def provision_offline_openpyxl(
    env: EnvAdapter,
    bootstrap: BootstrapInfo,
    instruction: str = "",
    *,
    enabled: bool = True,
    wheels_dir: pathlib.Path | None = None,
    target_dir: str = CONTAINER_PYLIBS_DIR,
) -> OfflineProvisionResult:
    """Provision bundled `openpyxl` + `et_xmlfile` into `/tmp/.vnpt_pylibs` when needed.

    Safe in Round 2 (`--read-only` harness container, `uid 65534`, offline task container):
    reads `.whl` files directly from the read-only harness package directory and uploads them
    into the task container's writable `/tmp`. Never raises on failure (fails open gracefully).
    """
    if not enabled:
        return OfflineProvisionResult(
            attempted=False,
            provisioned=False,
            reason="disabled",
            target_dir=target_dir,
            updated_bootstrap=bootstrap,
        )
    if bootstrap.installed_tools.get("py:openpyxl", False):
        return OfflineProvisionResult(
            attempted=False,
            provisioned=False,
            reason="already_installed",
            target_dir=target_dir,
            updated_bootstrap=bootstrap,
        )
    if not should_provision_openpyxl(bootstrap, instruction):
        return OfflineProvisionResult(
            attempted=False,
            provisioned=False,
            reason="not_needed",
            target_dir=target_dir,
            updated_bootstrap=bootstrap,
        )

    try:
        wheels = get_bundled_wheels(wheels_dir)
    except FileNotFoundError as exc:
        return OfflineProvisionResult(
            attempted=True,
            provisioned=False,
            reason=f"missing_bundle:{exc}",
            target_dir=target_dir,
            updated_bootstrap=bootstrap,
        )

    try:
        mk_res = await exec_with_timeout(
            env,
            f"mkdir -p {shlex.quote(target_dir)}",
            PROVISION_TIMEOUT_SEC,
        )
        if mk_res.exit_code != 0:
            return OfflineProvisionResult(
                attempted=True,
                provisioned=False,
                reason=f"mkdir_failed:rc={mk_res.exit_code}",
                target_dir=target_dir,
                updated_bootstrap=bootstrap,
            )

        uploaded: list[str] = []
        for whl in wheels:
            await env.upload_file(str(whl), f"{target_dir}/{whl.name}")
            uploaded.append(whl.name)

        extract_cmd = build_extract_and_verify_command(uploaded, target_dir=target_dir)
        ext_res = await exec_with_timeout(env, extract_cmd, PROVISION_TIMEOUT_SEC)
        if "OPENPYXL_READY=" in (ext_res.stdout or ""):
            return OfflineProvisionResult(
                attempted=True,
                provisioned=True,
                reason="provisioned",
                target_dir=target_dir,
                wheels_uploaded=tuple(uploaded),
                updated_bootstrap=update_bootstrap_with_openpyxl(bootstrap, target_dir=target_dir),
            )
        return OfflineProvisionResult(
            attempted=True,
            provisioned=False,
            reason=f"verify_failed:rc={ext_res.exit_code}",
            target_dir=target_dir,
            wheels_uploaded=tuple(uploaded),
            updated_bootstrap=bootstrap,
        )
    except Exception as exc:
        return OfflineProvisionResult(
            attempted=True,
            provisioned=False,
            reason=f"error:{type(exc).__name__}",
            target_dir=target_dir,
            updated_bootstrap=bootstrap,
        )
