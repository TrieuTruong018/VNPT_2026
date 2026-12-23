"""Member 4 — Isolated SymPy / LaTeX Subprocess Sandbox with hard timeout & choice matcher.

Implements `StemSandboxProtocol` from `src/schemas.py`.
Runs calculations in a child Python process so runaway symbolic expressions
never freeze `submission_time.csv`. Never uses raw `eval()` or `exec()`.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from typing import Sequence

from src.schemas import StemToolResult

# Convert Vietnamese decimal commas between digits (e.g., "2,50" -> "2.50", "-1,0" -> "-1.0")
# without touching function argument commas like "diff(x**4, x, 2)".
_VN_DECIMAL_RE = re.compile(r"(?<=\d),(?=\d)")


def normalize_math_expression(raw: str) -> str:
    """Clean dollar wrappers and Vietnamese decimal commas while preserving SymPy syntax."""
    text = (raw or "").strip()
    if text.startswith("$") and text.endswith("$") and len(text) >= 2:
        text = text.strip("$").strip()
    text = _VN_DECIMAL_RE.sub(".", text)
    return text


_EVAL_WORKER_CODE = r"""
import json
import re
import sys
import sympy as sp

expr_str = sys.argv[1].strip()

try:
    from latex2sympy2 import latex2sympy
    HAS_LATEX = True
except Exception:
    HAS_LATEX = False


def _basic_latex_fallback(s: str) -> str:
    # Minimal deterministic conversions when latex2sympy2 is not installed
    s = s.replace(r"\cdot", "*").replace(r"\times", "*")
    s = re.sub(r"\\frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"((\1)/(\2))", s)
    s = re.sub(r"\\sqrt\s*\{([^{}]+)\}", r"sqrt(\1)", s)
    s = s.replace("^", "**")
    return s


def _parse(s: str):
    if HAS_LATEX and ("\\" in s or "$" in s):
        return latex2sympy(s.strip("$").strip())
    if "\\" in s:
        return sp.sympify(_basic_latex_fallback(s))
    return sp.sympify(s)


try:
    parsed = _parse(expr_str)
    simplified = sp.simplify(parsed)
    payload = {"simplified": str(simplified), "numeric": None}
    try:
        num = sp.N(simplified, 10)
        if num.is_number and num.is_real:
            payload["numeric"] = str(num)
    except Exception:
        pass
    print(json.dumps(payload, ensure_ascii=False))
except Exception as exc:
    print(f"ERROR:{exc}", file=sys.stderr)
    sys.exit(2)
"""


_MATCH_WORKER_CODE = r"""
import json
import re
import sys
import sympy as sp

computed_str = sys.argv[1].strip()
choices = json.loads(sys.argv[2])

try:
    from latex2sympy2 import latex2sympy
    HAS_LATEX = True
except Exception:
    HAS_LATEX = False

VN_DEC = re.compile(r"(?<=\d),(?=\d)")


def _clean(s: str) -> str:
    s = (s or "").strip()
    if s.startswith("$") and s.endswith("$") and len(s) >= 2:
        s = s.strip("$").strip()
    return VN_DEC.sub(".", s)


def _basic_latex_fallback(s: str) -> str:
    s = s.replace(r"\cdot", "*").replace(r"\times", "*")
    s = re.sub(r"\\frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"((\1)/(\2))", s)
    s = re.sub(r"\\sqrt\s*\{([^{}]+)\}", r"sqrt(\1)", s)
    s = s.replace("^", "**")
    return s


def _parse(s: str):
    s = _clean(s)
    if not s:
        return None
    if HAS_LATEX and "\\" in s:
        return latex2sympy(s)
    if "\\" in s:
        return sp.sympify(_basic_latex_fallback(s))
    return sp.sympify(s)


def _is_equiv(a, b) -> bool:
    try:
        diff = sp.simplify(a - b)
        if diff == 0:
            return True
    except Exception:
        pass
    try:
        na, nb = sp.N(a, 10), sp.N(b, 10)
        if na.is_number and nb.is_number and na.is_real and nb.is_real:
            return abs(float(na) - float(nb)) < 1e-6
    except Exception:
        pass
    return False


try:
    target = _parse(computed_str)
    if target is None:
        print("")
        sys.exit(0)
    for idx, raw_choice in enumerate(choices):
        try:
            cand = _parse(raw_choice)
        except Exception:
            continue
        if cand is not None and _is_equiv(target, cand):
            print(chr(65 + idx))
            sys.exit(0)
    print("")
except Exception as exc:
    print(f"ERROR:{exc}", file=sys.stderr)
    sys.exit(2)
"""


class StemSandbox:
    """Timeout-bounded subprocess sandbox using SymPy (+ optional latex2sympy2)."""

    def evaluate_expression(
        self,
        expression: str,
        timeout_sec: float = 2.5,
        choices: Sequence[str] | None = None,
    ) -> StemToolResult:
        """Evaluate a math/LaTeX/SymPy expression safely in a child process with hard timeout."""
        expr = normalize_math_expression(expression)
        if not expr:
            return StemToolResult(executed=False, error="empty_expression")

        try:
            proc = subprocess.run(
                [sys.executable, "-c", _EVAL_WORKER_CODE, expr],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return StemToolResult(executed=True, error=f"timeout_after_{timeout_sec}s")
        except Exception as exc:
            return StemToolResult(executed=False, error=str(exc))

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "evaluation_failed").strip()
            return StemToolResult(executed=True, error=err[:300])

        raw_out = proc.stdout.strip()
        try:
            payload = json.loads(raw_out)
            simplified = str(payload.get("simplified", "")).strip()
            numeric = payload.get("numeric")
            computed = f"{simplified} | numeric={numeric}" if numeric is not None else simplified
        except Exception:
            simplified = raw_out
            computed = raw_out

        matched: str | None = None
        if choices:
            matched = self.match_choice_label(simplified, choices, timeout_sec=timeout_sec)

        return StemToolResult(
            executed=True,
            computed_value=computed[:300],
            matched_label=matched,
            error=None,
        )

    def match_choice_label(
        self,
        computed_expr: str,
        choices: Sequence[str],
        timeout_sec: float = 2.5,
    ) -> str | None:
        """Match a computed SymPy/numeric expression against choices A..K in a child process."""
        expr = normalize_math_expression(computed_expr)
        if not expr or not choices:
            return None

        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    _MATCH_WORKER_CODE,
                    expr,
                    json.dumps(list(choices), ensure_ascii=False),
                ],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except (subprocess.TimeoutExpired, Exception):
            return None

        if proc.returncode != 0:
            return None

        label = proc.stdout.strip()
        return label if label else None
