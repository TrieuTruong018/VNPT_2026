"""Member 3 — Offline Knowledge Base build & verification CLI.

BTC `inference.sh` calls:
    python data_process.py --check-only

During Docker build (once Member 3 adds the VN 2025/law/HCM corpus):
    python data_process.py --build
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

DEFAULT_KB_DIR = Path("artifacts/offline_kb")


def check_kb(kb_dir: Path) -> int:
    manifest = kb_dir / "manifest.json"
    if manifest.exists():
        print(f"[data_process] Offline KB ready at {kb_dir}")
        return 0
    print(
        f"[data_process] WARN: No offline KB found at {kb_dir} "
        "(running in stub/no-KB mode until Member 3 builds the index)."
    )
    return 0


def build_kb(kb_dir: Path) -> int:
    # TODO (Member 3):
    # 1. Load & chunk cleaned VN corpus (2025 provincial mergers, VN law/decrees, HCM thought, history/geo).
    # 2. Segment with underthesea and build bm25s index -> kb_dir / "bm25s".
    # 3. Encode with AITeamVN/Vietnamese_Embedding_v2 (fp16 CUDA if available) -> kb_dir / "faiss.index".
    # 4. Write kb_dir / "chunks.jsonl" and kb_dir / "manifest.json".
    kb_dir.mkdir(parents=True, exist_ok=True)
    print(f"[data_process] TODO: Implement Offline Hybrid KB builder into {kb_dir}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline Hybrid KB processor (Member 3)")
    parser.add_argument("--kb-dir", type=Path, default=DEFAULT_KB_DIR)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check-only", action="store_true", help="Verify KB presence without rebuilding")
    group.add_argument("--build", action="store_true", help="Build bm25s + FAISS dense index")
    args = parser.parse_args()

    if args.build:
        return build_kb(args.kb_dir)
    return check_kb(args.kb_dir)


if __name__ == "__main__":
    sys.exit(main())
