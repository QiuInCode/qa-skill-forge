#!/usr/bin/env python3
"""Sync `src/qsf`, `kb`, `schemas`, and `templates` into `skills/qa-skill-forge/scripts/qsf/` (DESIGN.md §5 & §15.2)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_QSF = REPO_ROOT / "src" / "qsf"
TARGET_QSF = REPO_ROOT / "skills" / "qa-skill-forge" / "scripts" / "qsf"
DATA_DIRS = ("kb", "schemas", "templates")


def assert_runtime_safety_parity(repo_root: Path = REPO_ROOT) -> None:
    """Verify `qsf.safety` and standalone `qsf_rt.py` share identical classification rule specs."""
    src_root = str(repo_root / "src")
    if src_root not in sys.path:
        sys.path.insert(0, src_root)
    from qsf import safety
    from qsf.runtime import qsf_rt

    for attr in ("DESTRUCTIVE_RULE_SPECS", "SIDE_EFFECT_RULE_SPECS", "SAFE_RULE_SPECS", "SAFE_ENV_ALLOWLIST"):
        if getattr(safety, attr) != getattr(qsf_rt, attr):
            raise RuntimeError(f"safety/runtime parity mismatch on {attr}: update qsf_rt.py to match qsf/safety.py")


def sync_meta_skill(repo_root: Path = REPO_ROOT) -> Path:
    assert_runtime_safety_parity(repo_root)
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
