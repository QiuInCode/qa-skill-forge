"""Incremental refresh & drift detection (DESIGN.md §7.11): exit codes 0/10/20/30, Path A & Path B."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from qsf.conductor import init_workspace, invalidate_downstream_state, load_state, run_stage_recon, save_state
from qsf.emit.renderer import extract_human_blocks
from qsf.lint import lint_skill
from qsf.runtime_eval import (
    compute_cmd_deps_sha,
    compute_files_sha256,
    compute_staging_sha256,
    expand_repo_globs,
)

REGEN_HINT = "需要 qa-skill-forge 元技能（`npx skills add QiuInCode/qa-skill-forge`），然后让 Agent 执行 refresh"
_MAJOR_TARGETS = frozenset({"assets/universe.json", "assets/policy.json", "references/commands.md"})
_REF_FILE_RE = re.compile(r"^([^#]+)")


def locate_installed_skill(repo_root: Path, skill_dir: Optional[str | Path] = None) -> Optional[Path]:
    if skill_dir:
        p = Path(skill_dir).resolve()
        return p if p.is_dir() else None
    skills_root = repo_root / ".agents" / "skills"
    if not skills_root.is_dir():
        return None
    candidates = sorted(d for d in skills_root.iterdir() if d.is_dir() and (d / "SKILL.md").is_file())
    return candidates[0] if candidates else None


def _check_mirror_copies_in_sync(repo_root: Path, canonical: Path) -> List[str]:
    drifted_mirrors: List[str] = []
    name = canonical.name
    canon_sha = compute_staging_sha256(canonical)
    for rel_base in (".claude/skills", ".github/skills", ".opencode/skills"):
        mpath = repo_root / rel_base / name
        if not mpath.exists() or mpath.is_symlink():
            continue
        if compute_staging_sha256(mpath) != canon_sha:
            drifted_mirrors.append(f"{rel_base}/{name}")
    return drifted_mirrors


def check_freshness(
    repo_root: str | Path,
    skill_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Compute drift level & exit code (30 > 20 > 10 > 0) per DESIGN.md §7.11."""
    root = Path(repo_root).resolve()
    sdir = locate_installed_skill(root, skill_dir)
    if sdir is None:
        return {
            "exit_code": 30,
            "status": "missing_skill",
            "drifted_groups": [],
            "affected_artifacts": [],
            "stale_cmd_ids": [],
            "regen_hint": REGEN_HINT,
        }

    # Priority 30: SKILL manually corrupted (lint spec-only fail or mirror copy mismatch)
    rep = lint_skill(sdir, spec_only=True, repo_root=root)
    mirror_drift = _check_mirror_copies_in_sync(root, sdir)
    manifest_file = sdir / "manifest.json"
    if not rep.ok or mirror_drift or not manifest_file.is_file():
        return {
            "exit_code": 30,
            "status": "corrupted_or_mirror_drift",
            "lint_errors": [i.message for i in rep.issues if i.severity == "error"],
            "mirror_drift": mirror_drift,
            "drifted_groups": [],
            "affected_artifacts": [],
            "stale_cmd_ids": [],
            "regen_hint": REGEN_HINT,
        }

    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    fps = manifest.get("fingerprints", {})
    drifted_groups: List[str] = []
    drifted_files: Set[str] = set()

    for gname, ginfo in sorted(fps.items()):
        pats = ginfo.get("files", [])
        expanded = expand_repo_globs(root, pats)
        live_sha = compute_files_sha256(root, expanded)
        if live_sha != ginfo.get("sha256"):
            drifted_groups.append(gname)
            drifted_files.update(expanded)

    affected: List[str] = []
    for artifact, dep_groups in sorted(manifest.get("deps", {}).items()):
        if set(dep_groups) & set(drifted_groups):
            affected.append(artifact)

    stale_cmd_ids: List[str] = []
    for cmd_entry in manifest.get("commands", []):
        cdeps = cmd_entry.get("cmd_deps", [])
        if cdeps:
            live_csha = compute_cmd_deps_sha(root, fps, cdeps)
            if live_csha != cmd_entry.get("cmd_deps_sha"):
                stale_cmd_ids.append(cmd_entry["id"])

    if (set(affected) & _MAJOR_TARGETS) or stale_cmd_ids:
        code, status = 20, "major_drift"
    elif affected or drifted_groups:
        code, status = 10, "minor_drift"
    else:
        code, status = 0, "fresh"

    return {
        "exit_code": code,
        "status": status,
        "skill_dir": str(sdir),
        "drifted_groups": drifted_groups,
        "drifted_files": sorted(drifted_files),
        "affected_artifacts": affected,
        "stale_cmd_ids": stale_cmd_ids,
        "regen_hint": REGEN_HINT,
    }


def _entity_references_any(entity: Dict[str, Any], changed_files: Set[str]) -> bool:
    for key in ("evidence", "expectation_evidence"):
        for ev in entity.get(key, []) or []:
            if ev.get("kind") in ("code", "doc", "config"):
                m = _REF_FILE_RE.match(ev.get("ref", ""))
                if m and m.group(1) in changed_files:
                    return True
    for sub_key in ("acceptance_criteria", "actions"):
        for sub in entity.get(sub_key, []) or []:
            for ev in sub.get("expectation_evidence", []) or []:
                if ev.get("kind") in ("code", "doc", "config"):
                    m = _REF_FILE_RE.match(ev.get("ref", ""))
                    if m and m.group(1) in changed_files:
                        return True
    return False


def run_refresh(
    repo_root: str | Path,
    skill_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Execute incremental refresh (Path A) or state-preserving clean-clone rebuild (Path B)."""
    root = Path(repo_root).resolve()
    sdir = locate_installed_skill(root, skill_dir)
    if sdir is None:
        return {"ok": False, "exit_code": 1, "errors": ["no installed SKILL found under .agents/skills/"]}

    fresh = check_freshness(root, sdir)
    qdir = root / ".qsf"
    has_local_state = (qdir / "recon.json").is_file() and (qdir / "profile.json").is_file() and (qdir / "state.json").is_file()

    # Always extract human blocks & existing bindings without modifying verified_* hashes!
    preserved_human = extract_human_blocks(sdir)
    existing_bindings_path = sdir / "assets" / "test-bindings.json"
    existing_bindings = json.loads(existing_bindings_path.read_text(encoding="utf-8")) if existing_bindings_path.is_file() else None

    if not has_local_state:
        # Path B: State-preserving full rebuild from installed SKILL (clean clone missing .qsf/)
        init_workspace(root, name=sdir.name)
        universe = json.loads((sdir / "assets" / "universe.json").read_text(encoding="utf-8")) if (sdir / "assets" / "universe.json").is_file() else {"items": []}
        policy = json.loads((sdir / "assets" / "policy.json").read_text(encoding="utf-8")) if (sdir / "assets" / "policy.json").is_file() else {}
        preserved_ids = {
            "refs": sorted({it["ref"] for it in universe.get("items", []) if it.get("ref")}),
            "uids": sorted({it["uid"] for it in universe.get("items", []) if it.get("uid")}),
            "oracles": sorted(policy.get("oracles", {}).keys()),
            "risks": sorted(policy.get("risks", {}).keys()),
            "exclusions": sorted(policy.get("exclusions", {}).keys()),
        }
        (qdir / "preserved-ids.json").write_text(json.dumps(preserved_ids, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (qdir / "preserved-human-blocks.json").write_text(json.dumps(preserved_human, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if existing_bindings is not None:
            (qdir / "verified-bindings.json").write_text(json.dumps(existing_bindings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        run_stage_recon(root)
        state = load_state(root)
        state["refresh_mode"] = "path_b_state_preserving_rebuild"
        state["warnings"] = list(set(state.get("warnings", []) + ["missing .qsf/; running state-preserving rebuild preserving historical IDs, bindings, and human blocks"]))
        save_state(root, state)
        return {
            "ok": True,
            "exit_code": 0,
            "mode": "path_b_state_preserving_rebuild",
            "preserved_ids_count": len(preserved_ids["refs"]),
            "preserved_human_blocks": sorted(preserved_human.keys()),
            "stage": state["stage"],
            "freshness": fresh,
        }

    # Path A: Incremental refresh using existing .qsf/recon.json & .qsf/profile.json
    (qdir / "preserved-human-blocks.json").write_text(json.dumps(preserved_human, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if existing_bindings is not None and not (qdir / "verified-bindings.json").is_file():
        (qdir / "verified-bindings.json").write_text(json.dumps(existing_bindings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Re-run recon
    run_stage_recon(root)
    profile = json.loads((qdir / "profile.json").read_text(encoding="utf-8"))
    changed_files = set(fresh.get("drifted_files", []))

    stale_parts: List[str] = []
    stale_entities: List[str] = []
    check_parts = ("features", "business_rules", "data_domains", "state_machines", "invariants", "oracles", "exclusions")
    for part in check_parts:
        part_hit = False
        for ent in profile.get(part, []):
            if isinstance(ent, dict) and _entity_references_any(ent, changed_files):
                if "status" in ent:
                    ent["status"] = "stale"
                stale_entities.append(ent.get("id", part))
                part_hit = True
        if part_hit:
            stale_parts.append(part)

    (qdir / "profile.json").write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    state = load_state(root)
    state["refresh_mode"] = "path_a_incremental"
    state["stale_parts"] = sorted(set(stale_parts))
    state["stale_cmd_ids"] = list(fresh.get("stale_cmd_ids", []))
    invalidate_downstream_state(state, invalidate_plan=True)
    if state["stale_parts"]:
        state["h1_completed"] = False
        state["verify_spec_deps_sha"] = None
        state["h1_spec_deps_sha"] = None
        state["stage"] = "model"
    elif state["stale_cmd_ids"]:
        state["h1_completed"] = False
        state["verify_spec_deps_sha"] = None
        state["h1_spec_deps_sha"] = None
        state["stage"] = "verify"
    else:
        state["stage"] = "plan"
    save_state(root, state)

    return {
        "ok": True,
        "exit_code": 0,
        "mode": "path_a_incremental",
        "stale_parts": state["stale_parts"],
        "stale_entities": sorted(set(stale_entities)),
        "stale_cmd_ids": state["stale_cmd_ids"],
        "preserved_human_blocks": sorted(preserved_human.keys()),
        "stage": state["stage"],
        "freshness": fresh,
    }
