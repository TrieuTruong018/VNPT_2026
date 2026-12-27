from __future__ import annotations

import json
import shlex

from track2_harness.protocols import BootstrapInfo, EnvAdapter
from track2_harness.tools.shell import exec_with_timeout

APP_DIR = "/app"
OUTPUT_DIR = "/app/output"
STATE_DIR = "/tmp/.vnpt_harness"
SERVICE_HOSTS = ("shop.local", "mail.local", "erp.local", "gui.local")
SERVICE_PORTS = (80, 8000, 8080)
PROBE_TIMEOUT_SEC = 18

SCAN_PY = r"""
import os, stat

def scan(app, output):
    entries = {}
    for base, dirs, names in os.walk(app):
        if base == app:
            dirs[:] = [d for d in dirs if os.path.join(app, d) != output and not d.startswith(".")]
            names = [n for n in names if not n.startswith(".")]
        for name in dirs + names:
            path = os.path.join(base, name)
            try:
                st = os.lstat(path)
                if stat.S_ISLNK(st.st_mode):
                    entries[path] = ["link", os.readlink(path)]
                elif stat.S_ISDIR(st.st_mode):
                    entries[path] = ["dir"]
                elif stat.S_ISREG(st.st_mode):
                    entries[path] = ["file", st.st_size, st.st_mtime_ns]
            except OSError:
                pass
    return entries
"""

PROBE_PY = (
    SCAN_PY
    + r"""
import codecs, importlib.util, ipaddress, json, shutil, socket, sys, threading, time

config = json.loads(sys.argv[1])
APP, OUTPUT, STATE = config["app"], config["output"], config["state"]
MAX_DIRS, MAX_DEPTH, MAX_TREE_CHARS = 120, 5, 3900
BACKUP_BYTES, BACKUP_SECONDS = 64 << 20, 5
TEXT_SUFFIXES = (".txt", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".md", ".log", ".sql", ".ini", ".cfg",
                 ".conf", ".yaml", ".yml", ".eml")
sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")


def find_open_ports(host):
    try:
        address = socket.getaddrinfo(host, None)[0][4][0]
        if ipaddress.ip_address(address).is_global:
            return
    except (OSError, ValueError):
        return
    ports = services.setdefault(host, [])
    while not ports and time.monotonic() < services_deadline:
        for port in config["ports"]:
            try:
                socket.create_connection((host, port), timeout=1).close()
                ports.append(port)
            except OSError:
                pass
        if not ports:
            time.sleep(0.2)


def label(name):
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return repr(os.fsencode(name))
    return name if name.isprintable() and name == " ".join(name.split()) else repr(name)


def size(n):
    return f"{n} B" if n < 1024 else f"{n / 1024:.0f} KB" if n < 1 << 20 else f"{n / (1 << 20):.1f} MB"


def encoding(entry):
    if not entry.name.lower().endswith(TEXT_SUFFIXES) or not entry.is_file(follow_symlinks=False):
        return ""
    try:
        with open(entry.path, "rb") as f:
            head = f.read(1 << 16)
        codecs.getincrementaldecoder("utf-8")().decode(head)
    except UnicodeDecodeError:
        return ", UTF-16" if head[:2] in (b"\xff\xfe", b"\xfe\xff") else ", not UTF-8"
    except OSError:
        pass
    return ""


def print_tree():
    queue, folders = [(APP, 0)], []
    while queue and len(folders) < MAX_DIRS:
        base, depth = queue.pop(0)
        try:
            entries = sorted(os.scandir(base), key=lambda e: e.name)
        except OSError:
            continue
        dirs = [e for e in entries if e.is_dir(follow_symlinks=False)]
        files = [e for e in entries if not e.is_dir(follow_symlinks=False)]
        names = []
        for e in files[:25]:
            target = f" -> {os.readlink(e.path)}" if e.is_symlink() else f" ({size(e.stat().st_size)}{encoding(e)})"
            names.append(f"  {label(e.name)}{target}")
        folders.append((f"{base}/ ({len(files)} files, {len(dirs)} dirs)", len(files), names))
        if depth < MAX_DEPTH:
            queue += [(d.path, depth + 1) for d in dirs if d.name not in (".git", "node_modules", "__pycache__")]
    for limit in (25, 15, 10, 6, 3, 1, 0):
        lines = []
        for title, count, names in folders:
            lines += [title] + names[:limit] + [f"  ... +{count - limit} more files"] * (count > limit > 0)
        if len("\n".join(lines)) <= MAX_TREE_CHARS:
            break
    hidden = len(queue)
    while len("\n".join(lines)) > MAX_TREE_CHARS:
        lines.pop()
        hidden += 1
    print("\n".join(lines + [f"... +{hidden} more directories not listed"] * (hidden > 0)))


def print_libraries():
    for name in ("pip", "requests", "openpyxl", "pypdf", "fitz", "PIL", "bs4", "pandas", "docx", "lxml"):
        print(f"py:{name}={int(importlib.util.find_spec(name) is not None)}")


def save_state():
    state_file = os.path.join(STATE, "snapshot.json")
    if os.path.exists(state_file):
        return
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    entries = scan(APP, OUTPUT)
    with open(state_file + ".tmp", "w", encoding="utf-8") as f:
        json.dump(entries, f)
    os.replace(state_file + ".tmp", state_file)

    budget, deadline = BACKUP_BYTES, time.monotonic() + BACKUP_SECONDS
    for n, path in sorted((entry[1], path) for path, entry in entries.items() if entry[0] == "file"):
        budget -= n
        if budget < 0 or time.monotonic() > deadline:
            break
        copy = os.path.join(STATE, "originals", os.path.relpath(path, APP))
        try:
            os.makedirs(os.path.dirname(copy), exist_ok=True)
            shutil.copy2(path, copy)
        except OSError:
            if os.path.isfile(copy):
                os.remove(copy)


services = {}
services_deadline = time.monotonic() + 3
codecs.lookup("idna")
threads = [threading.Thread(target=find_open_ports, args=(h,), daemon=True) for h in config["hosts"]]
for t in threads:
    t.start()
for title, step in (("TREE", print_tree), ("PYLIBS", print_libraries), ("STATE", save_state)):
    print(f"==={title}===")
    try:
        step()
    except Exception as exc:
        print(f"probe step failed: {type(exc).__name__}")
for t in threads:
    t.join(max(0, services_deadline - time.monotonic()))
print("===SERVICES===")
for host, ports in sorted(services.copy().items()):
    print(f"{host}={','.join(map(str, ports))}")
sys.stdout.flush()
os._exit(0)
"""
)

_PROBE_CONFIG = {
    "app": APP_DIR,
    "output": OUTPUT_DIR,
    "state": STATE_DIR,
    "hosts": SERVICE_HOSTS,
    "ports": SERVICE_PORTS,
}

PROBE_COMMAND = f"""
echo "===CWD==="; pwd
echo "===TOKENS==="
if [ -f {APP_DIR}/.session ]; then
  echo "SESSION=1"
  if head -n 5 {APP_DIR}/.session | grep -q "$(printf '\\t')"; then
    echo "SESSION_FMT=netscape"
  elif head -n 1 {APP_DIR}/.session | grep -q '='; then
    echo "SESSION_FMT=kv"
  else
    echo "SESSION_FMT=raw"
  fi
else
  echo "SESSION=0"
fi
[ -f {APP_DIR}/.gui_token ] && echo "GUI_TOKEN=1" || echo "GUI_TOKEN=0"
[ -e /tmp/.X11-unix/X99 ] && echo "X11_99=1" || echo "X11_99=0"
echo "===CLI==="
for c in python3 curl pdftotext pdftoppm libreoffice xdotool import xclip tesseract hexdump iconv unzip jq sqlite3; do
  command -v "$c" >/dev/null 2>&1 && echo "$c=1" || echo "$c=0"
done
if ! command -v python3 >/dev/null 2>&1; then
  echo "===TREE==="; find {APP_DIR} -maxdepth 3 2>/dev/null | sort | head -n 120
fi
timeout 15 python3 -u -c {shlex.quote(PROBE_PY)} {shlex.quote(json.dumps(_PROBE_CONFIG))} 2>/dev/null || true
"""


def parse_bootstrap_output(raw: str) -> BootstrapInfo:
    sections: dict[str, list[str]] = {}
    current = ""
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("===") and s.endswith("===") and s.strip("="):
            current = s.strip("=")
            sections.setdefault(current, [])
        elif current:
            sections[current].append(line)

    cwd = "".join(sections.get("CWD", [])[:1]).strip() or APP_DIR
    files_tree = "\n".join(sections.get("TREE", []))

    session_fmt = ""
    flags: dict[str, bool] = {}
    for sec in ("TOKENS", "CLI", "PYLIBS"):
        for ln in sections.get(sec, []):
            k, sep, v = ln.strip().partition("=")
            if sep:
                key = k.strip()
                val = v.strip()
                if sec == "TOKENS" and key == "SESSION_FMT":
                    session_fmt = val
                else:
                    flags[key] = val == "1"

    open_ports: dict[str, list[str]] = {}
    for ln in sections.get("SERVICES", []):
        host, sep, ports = ln.strip().partition("=")
        if sep and host in SERVICE_HOSTS:
            open_ports[host] = [port for port in ports.split(",") if port]
    reachable = tuple(host for host in SERVICE_HOSTS if open_ports.get(host))

    has_session = flags.pop("SESSION", False)
    has_gui_token = flags.pop("GUI_TOKEN", False)
    has_x11 = flags.pop("X11_99", False)
    if has_gui_token or "gui.local" in open_ports:
        gui_mode = "http"
    else:
        gui_mode = "x11" if has_x11 else "none"

    if has_session and session_fmt == "netscape":
        session_desc = f"session_cookie=True ({APP_DIR}/.session, netscape jar -> curl -b {APP_DIR}/.session)"
    elif has_session:
        session_desc = (
            f'session_cookie=True ({APP_DIR}/.session, raw key=value -> '
            f'use -H "Cookie: $(cat {APP_DIR}/.session)", NEVER curl -b {APP_DIR}/.session)'
        )
    else:
        session_desc = "session_cookie=False"

    services = [f"{host}:{port}" for host in reachable for port in open_ports[host]]
    summary = [
        f"cwd={cwd}",
        f"gui_mode={gui_mode}",
        session_desc,
        f"reachable_services={services}",
        f"available_tools={sorted(k for k, v in flags.items() if v)}",
        f"missing_tools={sorted(k for k, v in flags.items() if not v)}",
    ]
    silent = [host for host in SERVICE_HOSTS if open_ports.get(host) == []]
    if silent:
        summary.append(f"hosts_without_open_port={silent} (tried {SERVICE_PORTS}, may still be starting)")
    if gui_mode == "http" and "SERVICES" in sections:
        hidden = [host for host in SERVICE_HOSTS if host != "gui.local" and host not in open_ports]
        summary.append(
            "GUI_ONLY: the application opens only in the browser on the virtual screen. "
            f"{hidden} and every other host missing from reachable_services cannot be reached from run_shell: "
            "work on them with gui_action and do not spend calls on curl or Python requests to them. "
            "gui_action already talks to gui.local for you"
        )
    if "SERVICES" not in sections:
        summary.append("WARNING: environment probe incomplete, check anything not listed here yourself")

    return BootstrapInfo(
        cwd=cwd,
        files_tree=files_tree,
        has_session_cookie=has_session,
        has_gui_token=has_gui_token,
        has_x11_display=has_x11,
        gui_mode=gui_mode,
        reachable_services=reachable,
        installed_tools=flags,
        raw_summary=" | ".join(summary),
    )


class Bootstrapper:
    async def inspect(self, env: EnvAdapter) -> BootstrapInfo:
        res = await exec_with_timeout(env, PROBE_COMMAND, PROBE_TIMEOUT_SEC)
        return parse_bootstrap_output(res.stdout or "")
