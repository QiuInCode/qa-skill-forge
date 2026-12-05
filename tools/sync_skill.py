#!/usr/bin/env python3
"""Sync `src/qsf`, `kb`, `schemas`, and `templates` into `skills/qa-skill-forge/scripts/qsf/` (DESIGN.md §5 & §15.2)."""

from __future__ import annotations

import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_QSF = REPO_ROOT / "src" / "qsf"
TARGET_QSF = REPO_ROOT / "skills" / "qa-skill-forge" / "scripts" / "qsf"
DATA_DIRS = ("kb", "schemas", "templates")


def sync_meta_skill(repo_root: Path = REPO_ROOT) -> Path:
    src = repo_root / "src" / "qsf"
    dst = repo_root / "skills" / "qa-skill-forge" / "scripts" / "qsf"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    data_root = dst / "_data"
    data_root.mkdir(parents=True, exist_ok=True)
    for name in DATA_DIRS:
        shutil.copytree(
            repo_root / name,
            data_root / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    return dst


def main() -> int:
    out = sync_meta_skill()
    print(f"Synced self-contained qsf package into {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
