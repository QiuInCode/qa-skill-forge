"""S7 Installer with 3-gate verification, cross-agent mirroring, and idempotent AGENTS.md pointer (DESIGN.md §7.10)."""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence

from qsf.conductor import load_state, save_state
from qsf.runtime_eval import compute_staging_sha256

_MIRROR_DIRS = {
    "claude": ".claude/skills",
    "github": ".github/skills",
    "opencode": ".opencode/skills",
}
_POINTER_RE = re.compile(r"<!--\s*qsf:pointer start\s*-->.*?<!--\s*qsf:pointer end\s*-->", re.S)


def _update_agents_md_pointer(repo_root: Path, skill_name: str) -> str:
    block = (
        "<!-- qsf:pointer start -->\n"
        "## Testing\n"
        f"运行、编写或评审测试前，先读 `.agents/skills/{skill_name}/SKILL.md`（由 qa-skill-forge 生成）。\n"
        "<!-- qsf:pointer end -->"
    )
    agents_md = repo_root / "AGENTS.md"
    if agents_md.is_file():
        old = agents_md.read_text(encoding="utf-8")
        if _POINTER_RE.search(old):
            new = _POINTER_RE.sub(block, old, count=1)
        else:
            sep = "\n\n" if old and not old.endswith("\n\n") else ("\n" if old and not old.endswith("\n") else "")
            new = old + sep + block + "\n"
    else:
        new = f"# AGENTS\n\n{block}\n"
    agents_md.write_text(new, encoding="utf-8")
    return str(agents_md)


def install_skill(
    repo_root: str | Path,
    *,
    mirrors: Sequence[str] = ("claude",),
    copy_mirrors: bool = False,
    yes: bool = False,
) -> Dict[str, Any]:
    """Install verified SKILL from `.qsf/skill-staging/<name>/` into `.agents/skills/<name>/`.

    Enforces ALL 3 DESIGN.md §7.10 gates:
    1. Live recomputed staging_sha256 == state.staging_sha256 (and == h2_approval.staging_sha256 unless --yes).
    2. lint_state for this exact staging_sha256 has errors == 0 (never bypassed even with --yes).
    3. H2 approved or --yes explicitly passed.
    """
    root = Path(repo_root).resolve()
    state = load_state(root)
    skill_name = state["skill_name"]
    staging = root / ".qsf" / "skill-staging" / skill_name
    if not staging.is_dir():
        return {"ok": False, "exit_code": 1, "errors": [f"staging directory missing: {staging}"]}

    # Gate 1: Non-self-referential live staging_sha256 check
    live_sha = compute_staging_sha256(staging)
    state_sha = state.get("staging_sha256")
    if live_sha != state_sha:
        return {
            "ok": False,
            "exit_code": 2,
            "errors": [
                f"staging directory modified after emit/eval (live={live_sha} != state={state_sha}); re-run `qsf emit`, `qsf eval`, and H2 approval"
            ],
        }

    # Gate 2: Zero lint errors bound to THIS exact staging_sha256 (NEVER bypassed by --yes)
    lint_state = state.get("lint_state") or {}
    if lint_state.get("staging_sha256") != live_sha or lint_state.get("errors") != 0:
        return {
            "ok": False,
            "exit_code": 2,
            "errors": ["install blocked: `qsf eval` lint must pass with 0 errors for current staging_sha256"],
        }

    # Gate 3: H2 approval bound to exact staging_sha256 (or --yes)
    h2 = state.get("h2_approval") or {}
    if not yes:
        if not h2.get("approved") or h2.get("staging_sha256") != live_sha:
            return {
                "ok": False,
                "exit_code": 3,
                "errors": ["install blocked: H2 approval missing or stale for current staging_sha256"],
            }

    # 1. Copy canonical SKILL to .agents/skills/<name>/
    canonical = root / ".agents" / "skills" / skill_name
    if canonical.exists() or canonical.is_symlink():
        if canonical.is_symlink():
            canonical.unlink()
        else:
            shutil.rmtree(canonical)
    canonical.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(staging, canonical)

    # 2. Mirror to requested agent directories
    use_copy = copy_mirrors or sys.platform.startswith("win")
    installed_mirrors: List[str] = []
    for m in mirrors:
        if m == "none" or not m:
            continue
        rel_base = _MIRROR_DIRS.get(m)
        if not rel_base:
            continue
        dst = root / rel_base / skill_name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink():
            dst.unlink()
        elif dst.exists():
            shutil.rmtree(dst)
        if use_copy:
            shutil.copytree(canonical, dst)
        else:
            rel_target = os.path.relpath(canonical, dst.parent)
            os.symlink(rel_target, dst)
        installed_mirrors.append(str(dst.relative_to(root).as_posix()))

    # 3. Idempotent AGENTS.md pointer update
    agents_md_path = _update_agents_md_pointer(root, skill_name)

    state["stage"] = "done"
    state["installed_sha256"] = live_sha
    save_state(root, state)

    return {
        "ok": True,
        "exit_code": 0,
        "canonical": str(canonical.relative_to(root).as_posix()),
        "mirrors": installed_mirrors,
        "agents_md": agents_md_path,
        "staging_sha256": live_sha,
    }
