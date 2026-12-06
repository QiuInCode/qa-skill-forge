"""Conductor stage state machine (`init`, `next`, `submit`, `status`) implementing DESIGN.md §4.4 & §7."""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from qsf import __version__
from qsf.anchors import verify_evidence
from qsf.lint.linter import slugify_skill_name
from qsf.paths import kb_dir, schemas_dir
from qsf.recon import render_recon_digest, run_recon
from qsf.runtime_eval import (
    capture_source_snapshot,
    compute_binding_approval_key,
    compute_expectation_sha256,
    compute_files_sha256,
    compute_staging_sha256,
    expand_repo_globs,
    verify_binding_candidate,
)
from qsf.safety import DEFAULT_FORBIDDEN_ACTIONS
from qsf.schema import load_schema, validate

STAGES = ("init", "recon", "model", "verify", "h1", "plan", "emit", "eval", "h2", "install", "done")

MODEL_BATCHES: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...]], ...] = (
    ("core_scope", ("classification", "tech_stack", "architecture", "features"), ("recipes/core-scope.md",)),
    ("rules_data", ("business_rules", "data_domains"), ("recipes/business-rules.md", "techniques/decision-table.md", "techniques/ep-bva.md")),
    ("state_inv", ("state_machines", "invariants"), ("recipes/state-invariants.md", "techniques/state-transition.md", "techniques/pbt.md")),
    ("ux_game", ("ui_model", "game_model"), ("recipes/ux-game.md", "techniques/ux-walkthrough.md", "techniques/gameplay-sim.md")),
    ("risk_oracle", ("risks", "exclusions", "oracles", "quality_model", "environment", "open_questions"), ("recipes/risk-oracles.md", "rules/risk.toml", "rules/oracles.toml")),
)

ALL_MODEL_PARTS = tuple(p for _, parts, _ in MODEL_BATCHES for p in parts)
BATCH_TO_PARTS = {b: parts for b, parts, _ in MODEL_BATCHES}
BATCH_TO_KB = {b: kbs for b, _, kbs in MODEL_BATCHES}

_ID_PATTERNS: Dict[str, re.Pattern[str]] = {
    "features": re.compile(r"^F-[0-9]{3}$"),
    "business_rules": re.compile(r"^BR-[0-9]{3}$"),
    "data_domains": re.compile(r"^DD-[0-9]{3}$"),
    "state_machines": re.compile(r"^SM-[0-9]{3}$"),
    "invariants": re.compile(r"^INV-[0-9]{3}$"),
    "risks": re.compile(r"^R-[0-9]{3}$"),
    "exclusions": re.compile(r"^EX-[0-9]{3}$"),
    "oracles": re.compile(r"^OR-[0-9]{3}$"),
    "open_questions": re.compile(r"^Q-[0-9]{3}$"),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _qsf_dir(repo_root: Path) -> Path:
    return repo_root / ".qsf"


_SPEC_REF_FILE_RE = re.compile(r"^([^#]+)")


def collect_profile_spec_dep_files(profile: Dict[str, Any]) -> List[str]:
    """Collect all repo-relative doc/config/spec files referenced by expectation_evidence in profile."""
    files: set[str] = set()

    def _add_ev(ev: Any) -> None:
        if not isinstance(ev, dict):
            return
        if ev.get("kind") not in ("doc", "config", "code"):
            return
        m = _SPEC_REF_FILE_RE.match(str(ev.get("ref", "")))
        if m:
            files.add(m.group(1))

    for part in ("features", "business_rules", "oracles", "invariants", "state_machines", "data_domains", "exclusions"):
        for item in profile.get(part, []) or []:
            if not isinstance(item, dict):
                continue
            for ev in item.get("expectation_evidence", []) or []:
                _add_ev(ev)
            for ev in item.get("evidence", []) or []:
                if isinstance(ev, dict) and ev.get("kind") in ("doc", "config"):
                    _add_ev(ev)
            for sub_key in ("acceptance_criteria", "actions"):
                for sub in item.get(sub_key, []) or []:
                    if isinstance(sub, dict):
                        for ev in sub.get("expectation_evidence", []) or []:
                            _add_ev(ev)
    return sorted(files)


def compute_spec_deps_sha(repo_root: Path, profile: Dict[str, Any]) -> str:
    """Deterministic SHA-256 of all live spec/doc/config dependency files referenced by profile expectations."""
    return compute_files_sha256(repo_root, collect_profile_spec_dep_files(profile))


def verify_profile_spec_freshness(
    repo_root: Path,
    profile: Dict[str, Any],
    state: Dict[str, Any],
    verify_report: Optional[Dict[str, Any]] = None,
    *,
    require_h1_match: bool = True,
) -> List[str]:
    """Ensure source spec/doc files referenced by profile expectations have not drifted since verify & H1."""
    errors: List[str] = []
    kb_root = kb_dir()
    spec_files = collect_profile_spec_dep_files(profile)
    live_spec_sha = compute_files_sha256(repo_root, spec_files)

    # 1. Re-verify every expectation_evidence anchor (catches quote or heading drift immediately)
    for part in ("features", "business_rules", "oracles", "invariants"):
        for item in profile.get(part, []) or []:
            if not isinstance(item, dict):
                continue
            eid = item.get("id", part)
            for ev in item.get("expectation_evidence", []) or []:
                if isinstance(ev, dict) and ev.get("kind") in ("doc", "config", "code"):
                    res = verify_evidence(ev, repo_root, kb_root=kb_root)
                    if not res.ok:
                        errors.append(f"spec drift in {eid} (expectation_evidence): {res.message}")
            for sub_key in ("acceptance_criteria", "actions"):
                for sub in item.get(sub_key, []) or []:
                    if not isinstance(sub, dict):
                        continue
                    for ev in sub.get("expectation_evidence", []) or []:
                        if isinstance(ev, dict) and ev.get("kind") in ("doc", "config", "code"):
                            res = verify_evidence(ev, repo_root, kb_root=kb_root)
                            if not res.ok:
                                errors.append(f"spec drift in {eid}/{sub_key}: {res.message}")

    # 2. Verify live spec files match hashes captured at `verify` and `h1`
    v_sha = state.get("verify_spec_deps_sha")
    if v_sha and live_spec_sha != v_sha:
        errors.append(
            "spec dependency files changed after `qsf verify` (update model parts, re-run `qsf verify` and H1 before planning/emitting)"
        )
    h1_sha = state.get("h1_spec_deps_sha")
    if require_h1_match and h1_sha and live_spec_sha != h1_sha:
        errors.append(
            "spec dependency files changed after H1 confirmation (update model parts, re-run `qsf verify` and H1 before planning/emitting)"
        )

    # 3. Cross-check against verify.json fingerprints for groups containing spec dependency files
    if isinstance(verify_report, dict) and spec_files:
        spec_set = set(spec_files)
        fps = verify_report.get("fingerprints") or {}
        for gname, ginfo in sorted(fps.items()):
            pats = ginfo.get("files", [])
            if not pats:
                continue
            expanded = expand_repo_globs(repo_root, pats)
            if spec_set & set(expanded):
                live_gsha = compute_files_sha256(repo_root, expanded)
                if live_gsha != ginfo.get("sha256"):
                    errors.append(
                        f"spec fingerprint group '{gname}' drifted since `.qsf/verify.json` was captured (re-verify and re-confirm H1)"
                    )
    return errors


def compute_plan_inputs_sha(repo_root: Path) -> str:
    """Deterministic digest of upstream inputs to `qsf plan` (profile, verify, h1 answers, recon, plus live spec deps)."""
    files = [".qsf/profile.json", ".qsf/verify.json", ".qsf/h1-answers.json", ".qsf/recon.json"]
    prof_path = _qsf_dir(repo_root) / "profile.json"
    if prof_path.is_file():
        try:
            prof = json.loads(prof_path.read_text(encoding="utf-8"))
            files.extend(collect_profile_spec_dep_files(prof))
        except Exception:
            pass
    return compute_files_sha256(repo_root, files)


def compute_plan_outputs_sha(repo_root: Path) -> str:
    """Deterministic digest of `qsf plan` output artifacts consumed by `qsf emit`."""
    return compute_files_sha256(
        repo_root,
        [".qsf/plan.json", ".qsf/universe.json", ".qsf/policy.json", ".qsf/index.json"],
    )


def invalidate_downstream_state(state: Dict[str, Any], *, invalidate_plan: bool = True) -> None:
    """Clear stale downstream hashes and approvals whenever upstream artifacts change."""
    if invalidate_plan:
        state["plan_inputs_sha"] = None
        state["plan_outputs_sha"] = None
    state["emit_plan_sha"] = None
    state["staging_sha256"] = None
    state["lint_state"] = None
    state["h2_approval"] = None


def load_state(repo_root: Path) -> Dict[str, Any]:
    p = _qsf_dir(repo_root) / "state.json"
    if not p.is_file():
        raise FileNotFoundError(f"QSF not initialized in {repo_root} (run `qsf init` first)")
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(repo_root: Path, state: Dict[str, Any]) -> None:
    state["updated_at"] = _now_iso()
    p = _qsf_dir(repo_root) / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_config(repo_root: Path) -> Dict[str, Any]:
    p = _qsf_dir(repo_root) / "config.toml"
    if not p.is_file():
        return {}
    return tomllib.loads(p.read_text(encoding="utf-8"))


def _ensure_qsf_gitignore(repo_root: Path, commit_ledger: bool = False) -> None:
    qdir = _qsf_dir(repo_root)
    qdir.mkdir(parents=True, exist_ok=True)
    content = "*\n!ledger.json\n" if commit_ledger else "*\n"
    (qdir / ".gitignore").write_text(content, encoding="utf-8")


def _default_branch(repo_root: Path) -> str:
    try:
        ref = subprocess.check_output(
            ["git", "symbolic-ref", "--short", "HEAD"], cwd=str(repo_root), text=True, stderr=subprocess.DEVNULL
        ).strip()
        if ref:
            return ref
    except Exception:
        pass
    return "main"


def init_workspace(
    repo_root: str | Path,
    *,
    name: Optional[str] = None,
    isolate: str = "auto",
    trust: str = "prompt",
    mirrors: Sequence[str] = ("claude",),
    commit_ledger: bool = False,
) -> Dict[str, Any]:
    """S0: Initialize `.qsf/` in a git repository (DESIGN.md §7.2)."""
    root = Path(repo_root).resolve()
    if not (root / ".git").exists():
        raise ValueError(f"target path is not a git repository: {root}")
    if isolate not in ("auto", "worktree", "none"):
        raise ValueError(f"invalid isolate mode: {isolate}")
    if trust not in ("prompt", "safe"):
        raise ValueError(f"invalid trust mode: {trust}")

    snap = capture_source_snapshot(root)
    skill_name = name or slugify_skill_name(root.name)
    _ensure_qsf_gitignore(root, commit_ledger=commit_ledger)
    (_qsf_dir(root) / "inbox").mkdir(parents=True, exist_ok=True)

    mirror_list = ", ".join(f'"{m}"' for m in mirrors)
    cfg_text = (
        f'skill_name = "{skill_name}"\n'
        f'project_name = "{root.name}"\n'
        f'default_branch = "{_default_branch(root)}"\n'
        f'isolate = "{isolate}"\n'
        f'trust = "{trust}"\n'
        f'install_target = ".agents/skills"\n'
        f"mirrors = [{mirror_list}]\n"
        f"command_timeout_s = 600\n"
        f"\n[ledger]\n"
        f"commit = {'true' if commit_ledger else 'false'}\n"
    )
    (_qsf_dir(root) / "config.toml").write_text(cfg_text, encoding="utf-8")

    warnings: List[str] = []
    if snap["dirty"]:
        warnings.append("working tree is dirty; evidence and snapshots bind to current uncommitted tree_sha")

    state: Dict[str, Any] = {
        "schema": "qsf/state@1",
        "qsf_version": __version__,
        "skill_name": skill_name,
        "stage": "recon",
        "source_snapshot": snap,
        "completed_batches": [],
        "stale_parts": [],
        "pending_slots": [],
        "eval_retries": 0,
        "verify_spec_deps_sha": None,
        "h1_spec_deps_sha": None,
        "plan_inputs_sha": None,
        "plan_outputs_sha": None,
        "emit_plan_sha": None,
        "staging_sha256": None,
        "lint_state": None,
        "h1_completed": False,
        "h1_assumed_defaults": False,
        "h2_approval": None,
        "warnings": warnings,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    save_state(root, state)
    return {
        "ok": True,
        "skill_name": skill_name,
        "source_snapshot": snap,
        "warnings": warnings,
        "stage": state["stage"],
    }


def _needs_ux_game_batch(profile: Dict[str, Any], recon: Optional[Dict[str, Any]]) -> bool:
    ptypes = set(profile.get("classification", {}).get("project_type", []))
    if ptypes & {"game", "web_app", "mobile_app", "desktop_app"}:
        return True
    if recon:
        kinds = {s.get("kind") for s in recon.get("app_kind_signals", [])}
        if kinds & {"game", "web_app", "mobile_app"}:
            return True
    return False


def _load_profile(repo_root: Path) -> Dict[str, Any]:
    p = _qsf_dir(repo_root) / "profile.json"
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def _save_profile(repo_root: Path, profile: Dict[str, Any]) -> None:
    p = _qsf_dir(repo_root) / "profile.json"
    p.write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _load_recon(repo_root: Path) -> Optional[Dict[str, Any]]:
    p = _qsf_dir(repo_root) / "recon.json"
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def _prefill_profile_skeleton(repo_root: Path, recon: Dict[str, Any]) -> Dict[str, Any]:
    """Seed profile skeleton from recon (CLI pre-fills frameworks, modules, candidate commands & default red lines)."""
    profile = _load_profile(repo_root)
    snap = recon["target"]["source_snapshot"]
    profile.setdefault("schema", "qsf/profile@1")
    profile["meta"] = {
        "project": repo_root.name,
        "commit": snap["commit"],
        "generated_by": f"qsf/{__version__}",
        "qsf_version": __version__,
    }
    # Pre-populate candidate commands from recon ecosystems & CI
    cmds: List[Dict[str, Any]] = []
    seen_cmd: set[tuple[str, str]] = set()
    idx = 1
    for eco in recon.get("ecosystems", []):
        kind = eco.get("kind", "")
        for sname, sbody in eco.get("scripts", {}).items():
            cmd_str = f"npm run {sname}" if kind == "node" else str(sbody)
            key = (".", cmd_str)
            if key in seen_cmd:
                continue
            seen_cmd.add(key)
            cmds.append({
                "id": f"cmd-{idx:02d}",
                "cmd": cmd_str,
                "cwd": ".",
                "env_vars": {},
                "source": "script",
                "purpose": f"{kind} script: {sname}",
            })
            idx += 1
    for ci_rec in recon.get("ci", []):
        for c in ci_rec.get("commands", []):
            key = (".", c)
            if key in seen_cmd:
                continue
            seen_cmd.add(key)
            cmds.append({
                "id": f"cmd-{idx:02d}",
                "cmd": c,
                "cwd": ".",
                "env_vars": {},
                "source": "ci",
                "purpose": f"CI ({ci_rec.get('file', 'ci')})",
            })
            idx += 1

    profile.setdefault("tech_stack", {
        "languages": [l["name"] for l in recon.get("languages", [])],
        "frameworks": sorted({fw for e in recon.get("ecosystems", []) for fw in e.get("frameworks", [])}),
        "existing_tests": recon.get("tests", {}),
        "test_hooks": recon.get("test_hooks", []),
        "commands": cmds,
    })
    profile.setdefault("architecture", {
        "modules": [{"id": m["id"], "path": m["path"], "responsibility": ""} for m in recon.get("modules", [])],
        "external_deps": [],
        "persistence": [],
    })
    profile.setdefault("environment", {
        "forbidden_actions": list(DEFAULT_FORBIDDEN_ACTIONS),
        "confirm_required": [],
    })
    for list_key in ("features", "business_rules", "data_domains", "state_machines", "invariants", "risks", "exclusions", "oracles", "open_questions"):
        profile.setdefault(list_key, [])
    _save_profile(repo_root, profile)
    return profile


def run_stage_recon(repo_root: str | Path) -> Dict[str, Any]:
    """Execute S1 recon and advance state machine to `model` (unless refresh stale_parts mode)."""
    root = Path(repo_root).resolve()
    state = load_state(root)
    recon = run_recon(root)
    issues = validate(recon, load_schema(schemas_dir() / "recon.schema.json"))
    if issues:
        raise ValueError("recon schema validation failed: " + "; ".join(str(i) for i in issues))

    qdir = _qsf_dir(root)
    (qdir / "recon.json").write_text(json.dumps(recon, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    digest = render_recon_digest(recon)
    (qdir / "recon-digest.md").write_text(digest, encoding="utf-8")
    _prefill_profile_skeleton(root, recon)

    state["source_snapshot"] = recon["target"]["source_snapshot"]
    state["verify_spec_deps_sha"] = None
    state["h1_spec_deps_sha"] = None
    invalidate_downstream_state(state, invalidate_plan=True)
    if state.get("stage") in ("init", "recon"):
        state["stage"] = "model"
    save_state(root, state)
    return {"ok": True, "recon": recon, "digest_lines": len(digest.splitlines()), "stage": state["stage"]}


def derive_oracle_source(expectation_evidence: Sequence[Dict[str, Any]], status: str = "inferred") -> str:
    """Strictly derive oracle_source per DESIGN.md §6.1 & §11.3 (CLI-only, never Agent-authored)."""
    if status == "disputed":
        return "disputed"
    if status == "confirmed":
        return "intent"
    for ev in expectation_evidence:
        kind = ev.get("kind")
        if kind == "human":
            return "intent"
        if kind == "config":
            return "intent"
        if kind == "doc" and ev.get("quote"):
            return "intent"
    return "implementation"


def _load_risk_config() -> Dict[str, Any]:
    rf = kb_dir() / "rules" / "risk.toml"
    if rf.is_file():
        return tomllib.loads(rf.read_text(encoding="utf-8"))
    return {
        "impact": {"tags": {"money": 5, "save_data_loss": 5, "privacy": 5, "safety": 5, "progression_block": 4, "first_session": 4, "store_compliance": 4, "crash": 4, "core_loop": 3, "economy_balance": 3, "secondary_feature": 2, "cosmetic": 1}},
        "depth": {"deep": 15, "deep_min_impact": 5, "standard": 8},
    }


def _enrich_profile_derived_fields(profile: Dict[str, Any], recon: Optional[Dict[str, Any]]) -> List[str]:
    """Backfill risk likelihood/impact/depth/tier, entity deps_files, and oracle_source (DESIGN.md §6.1 & §12.2)."""
    warnings: List[str] = []
    mod_l = {m["id"]: int(m["likelihood"]) for m in (recon or {}).get("modules", [])}
    mod_path = {m["id"]: m["path"] for m in (recon or {}).get("modules", [])}
    feat_mods = {f["id"]: list(f.get("module_refs", [])) for f in profile.get("features", [])}

    # Build entity -> module_refs map
    ent_mods: Dict[str, List[str]] = dict(feat_mods)
    for br in profile.get("business_rules", []):
        ent_mods[br["id"]] = list(feat_mods.get(br.get("feature_ref", ""), []))
    for m in (recon or {}).get("modules", []):
        ent_mods[m["id"]] = [m["id"]]

    # Compute deps_files per entity (stored in sidecar map so profile stays schema-clean)
    risk_cfg = _load_risk_config()
    tag_map = risk_cfg.get("impact", {}).get("tags", {})
    deep_thr = int(risk_cfg.get("depth", {}).get("deep", 15))
    deep_min_i = int(risk_cfg.get("depth", {}).get("deep_min_impact", 5))
    std_thr = int(risk_cfg.get("depth", {}).get("standard", 8))

    has_high_impact = False
    for r in profile.get("risks", []):
        # Likelihood backfilled from max module likelihood across element_refs
        l_vals: List[int] = []
        for eref in r.get("element_refs", []):
            for mid in ent_mods.get(eref, []):
                if mid in mod_l:
                    l_vals.append(mod_l[mid])
        if l_vals:
            r["likelihood"] = max(l_vals)
        elif not isinstance(r.get("likelihood"), int):
            r["likelihood"] = 3

        tag_impacts = [int(tag_map[t]) for t in r.get("impact_tags", []) if t in tag_map]
        if tag_impacts:
            r["impact"] = max(tag_impacts)
        elif not isinstance(r.get("impact"), int):
            r["impact"] = 3

        if r["impact"] >= 4:
            has_high_impact = True

        score = int(r["likelihood"]) * int(r["impact"])
        if score >= deep_thr or int(r["impact"]) >= deep_min_i:
            r["depth"] = "deep"
            r["tier"] = "P0"
        elif score >= std_thr:
            r["depth"] = "standard"
            r["tier"] = "P1"
        else:
            r["depth"] = "smoke"
            r["tier"] = "P2"

    if profile.get("risks") and not has_high_impact:
        warnings.append("no risk has impact >= 4; check whether critical impact surface is underestimated")

    # Ensure environment.forbidden_actions never empty
    env = profile.setdefault("environment", {})
    if not env.get("forbidden_actions"):
        env["forbidden_actions"] = list(DEFAULT_FORBIDDEN_ACTIONS)

    # Check P0 implementation-only oracles -> suggest H1 open_question if missing
    existing_q_refs = {q.get("expectation_ref") for q in profile.get("open_questions", [])}
    p0_elements = {eref for r in profile.get("risks", []) if r.get("tier") == "P0" for eref in r.get("element_refs", [])}
    next_q_num = len(profile.get("open_questions", [])) + 1
    for o in profile.get("oracles", []):
        osrc = derive_oracle_source(o.get("expectation_evidence", []))
        if osrc == "implementation" and (set(o.get("applies_to", [])) & p0_elements) and o["id"] not in existing_q_refs:
            profile.setdefault("open_questions", []).append({
                "id": f"Q-{next_q_num:03d}",
                "expectation_ref": o["id"],
                "question": f"P0 Oracle {o['id']} 期望值目前仅来自源码实现（{o['definition']}），请确认是否为正式设计意图？",
                "blocks": list(o.get("applies_to", [])),
                "default_assumption": "暂按现有实现基线处理（c 上限 0.7）",
                "decision": "unanswered",
            })
            existing_q_refs.add(o["id"])
            next_q_num += 1
    _ = mod_path
    return warnings


def _validate_profile_semantics(repo_root: Path, profile: Dict[str, Any], parts_to_check: Sequence[str]) -> List[str]:
    """Validate IDs, cross-references, evidence anchors, and kind=default restrictions."""
    errors: List[str] = []
    # Check unique IDs
    known_ids: set[str] = set()
    for list_key, pat in _ID_PATTERNS.items():
        seen: set[str] = set()
        for item in profile.get(list_key, []):
            eid = item.get("id", "")
            if not pat.match(eid):
                errors.append(f"{list_key}: invalid ID '{eid}'")
            if eid in seen:
                errors.append(f"{list_key}: duplicate ID '{eid}'")
            seen.add(eid)
            known_ids.add(eid)

    # Also collect module, screen, journey, balance_target IDs
    for m in profile.get("architecture", {}).get("modules", []):
        if m.get("id"):
            known_ids.add(m["id"])
    for sc in profile.get("ui_model", {}).get("screens", []):
        if sc.get("id"):
            known_ids.add(sc["id"])
    for j in profile.get("ui_model", {}).get("journeys", []):
        if isinstance(j, dict) and j.get("id"):
            known_ids.add(j["id"])
    for bt in profile.get("game_model", {}).get("balance_targets", []):
        if isinstance(bt, dict) and bt.get("id"):
            known_ids.add(bt["id"])

    # Local sub-ID uniqueness
    for f in profile.get("features", []):
        ac_ids = [ac.get("acid") for ac in f.get("acceptance_criteria", [])]
        if len(ac_ids) != len(set(ac_ids)):
            errors.append(f"feature {f['id']}: duplicate acceptance_criteria acid")
    for br in profile.get("business_rules", []):
        a_ids = [a.get("aid") for a in br.get("actions", [])]
        if len(a_ids) != len(set(a_ids)):
            errors.append(f"business_rule {br['id']}: duplicate action aid")
        if "business_rules" in parts_to_check and br.get("feature_ref") not in known_ids:
            errors.append(f"business_rule {br['id']}: unknown feature_ref '{br.get('feature_ref')}'")
    for sm in profile.get("state_machines", []):
        tids = [t.get("tid") for t in sm.get("transitions", [])]
        eids = [e.get("eid") for e in sm.get("illegal_events", [])]
        if len(tids) != len(set(tids)):
            errors.append(f"state_machine {sm['id']}: duplicate transition tid")
        if len(eids) != len(set(eids)):
            errors.append(f"state_machine {sm['id']}: duplicate illegal_event eid")

    # Cross-reference checks for risks & oracles
    if "risks" in parts_to_check:
        for r in profile.get("risks", []):
            for ref in r.get("element_refs", []):
                if ref not in known_ids:
                    errors.append(f"risk {r['id']}: unresolved element_ref '{ref}'")
    if "oracles" in parts_to_check:
        for o in profile.get("oracles", []):
            for ref in o.get("applies_to", []):
                if ref not in known_ids:
                    errors.append(f"oracle {o['id']}: unresolved applies_to '{ref}'")

    # Game model constraint: game project requires rules_engine
    ptypes = set(profile.get("classification", {}).get("project_type", []))
    if "game_model" in parts_to_check and "game" in ptypes:
        gm = profile.get("game_model") or {}
        if not isinstance(gm.get("rules_engine"), dict):
            errors.append("game_model.rules_engine is required when classification.project_type includes 'game'")

    # Evidence anchor checks for submitted parts
    kb_root = kb_dir()
    for part in parts_to_check:
        items = profile.get(part)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            eid = item.get("id", part)
            for ev_key in ("evidence", "expectation_evidence"):
                for ev in item.get(ev_key, []) or []:
                    if ev.get("kind") == "default" and part not in ("environment", "game_model"):
                        errors.append(f"{eid}: evidence kind='default' is only allowed in balance_targets and environment.*")
                        continue
                    res = verify_evidence(ev, repo_root, kb_root=kb_root)
                    if not res.ok:
                        errors.append(f"{eid} ({ev_key}): {res.message}")
            # Also check nested acceptance_criteria / actions expectation_evidence
            for sub_key in ("acceptance_criteria", "actions"):
                for sub in item.get(sub_key, []) or []:
                    for ev in sub.get("expectation_evidence", []) or []:
                        if ev.get("kind") == "default":
                            errors.append(f"{eid}/{sub_key}: evidence kind='default' disallowed here")
                            continue
                        res = verify_evidence(ev, repo_root, kb_root=kb_root)
                        if not res.ok:
                            errors.append(f"{eid}/{sub_key}: {res.message}")
    return errors


def check_stage_preconditions(repo_root: str | Path, stage: str, *, force: bool = False) -> Tuple[bool, List[str]]:
    """Enforce DESIGN.md §4.4 stage prerequisites before executing a CLI stage (exit 1 on failure)."""
    root = Path(repo_root).resolve()
    qdir = _qsf_dir(root)
    errors: List[str] = []
    if not (qdir / "state.json").is_file():
        return False, ["QSF not initialized (.qsf/state.json missing; run `qsf init`)"]
    state = load_state(root)
    cur_stage = state.get("stage", "init")
    stage_idx = {s: i for i, s in enumerate(STAGES)}

    if stage == "recon":
        return True, []

    if stage == "verify":
        if not (qdir / "recon.json").is_file():
            errors.append("missing .qsf/recon.json (run `qsf recon` first)")
        if not (qdir / "profile.json").is_file():
            errors.append("missing .qsf/profile.json (complete `model` batches first)")
        if state.get("stale_parts"):
            errors.append(f"unresolved stale model parts: {state['stale_parts']}")
        required_batches = {b for b, _, _ in MODEL_BATCHES}
        if not state.get("refresh_mode") == "path_a_incremental":
            missing_b = sorted(required_batches - set(state.get("completed_batches", [])))
            if missing_b and not force:
                errors.append(f"model stage incomplete; pending batches: {missing_b}")
        return (len(errors) == 0), errors

    if stage == "plan":
        if not (qdir / "profile.json").is_file():
            errors.append("missing .qsf/profile.json")
        if not (qdir / "verify.json").is_file():
            errors.append("command verification incomplete (.qsf/verify.json missing; run `qsf verify` first)")
        if not state.get("h1_completed"):
            errors.append("H1 checkpoint not completed (submit `.qsf/h1-answers.json` via `qsf submit h1 ...` first)")
        if not force and stage_idx.get(cur_stage, 0) < stage_idx["plan"]:
            errors.append(f"current stage is '{cur_stage}', must finish verify and h1 before `plan`")
        if not errors:
            prof = _load_profile(root)
            vrep = json.loads((qdir / "verify.json").read_text(encoding="utf-8"))
            errors.extend(verify_profile_spec_freshness(root, prof, state, vrep, require_h1_match=True))
        return (len(errors) == 0), errors

    if stage == "emit":
        for req in ("profile.json", "plan.json", "universe.json", "policy.json", "index.json", "verify.json"):
            if not (qdir / req).is_file():
                errors.append(f"missing .qsf/{req} (run prerequisite stages before `emit`)")
        if not state.get("h1_completed"):
            errors.append("H1 checkpoint not completed before `emit`")
        if not force and stage_idx.get(cur_stage, 0) < stage_idx["emit"]:
            errors.append(f"current stage is '{cur_stage}', must run `qsf plan` before `emit`")
        if not errors:
            prof = _load_profile(root)
            vrep = json.loads((qdir / "verify.json").read_text(encoding="utf-8"))
            errors.extend(verify_profile_spec_freshness(root, prof, state, vrep, require_h1_match=True))
            live_in_sha = compute_plan_inputs_sha(root)
            if state.get("plan_inputs_sha") != live_in_sha:
                errors.append("plan artifacts are stale relative to current profile/verify/h1/spec inputs (re-run `qsf plan`)")
            live_out_sha = compute_plan_outputs_sha(root)
            if state.get("plan_outputs_sha") != live_out_sha:
                errors.append("plan output artifacts are missing plan provenance or changed since `qsf plan` (re-run `qsf plan`)")
        return (len(errors) == 0), errors

    if stage == "eval":
        staging = qdir / "skill-staging" / state["skill_name"]
        if not staging.is_dir():
            errors.append("staging directory missing (run `qsf emit` first)")
        if not state.get("staging_sha256"):
            errors.append("missing staging_sha256 in state.json (run `qsf emit` first)")
        if not force and stage_idx.get(cur_stage, 0) < stage_idx["eval"]:
            errors.append(f"current stage is '{cur_stage}', must run `qsf emit` before `eval`")
        if (qdir / "profile.json").is_file() and (qdir / "verify.json").is_file():
            prof = _load_profile(root)
            vrep = json.loads((qdir / "verify.json").read_text(encoding="utf-8"))
            errors.extend(verify_profile_spec_freshness(root, prof, state, vrep, require_h1_match=True))
        if state.get("plan_inputs_sha") != compute_plan_inputs_sha(root):
            errors.append("plan inputs changed since last `qsf plan` (re-run `qsf plan` and `qsf emit`)")
        if state.get("emit_plan_sha") != compute_plan_outputs_sha(root):
            errors.append("staging bundle is stale relative to current plan outputs (re-run `qsf emit`)")
        return (len(errors) == 0), errors

    if stage == "install":
        if not state.get("h1_completed"):
            errors.append("H1 checkpoint not completed before `install`")
        if not state.get("staging_sha256"):
            errors.append("missing staging_sha256 (run `qsf emit` and `qsf eval` first)")
        if (qdir / "profile.json").is_file() and (qdir / "verify.json").is_file():
            prof = _load_profile(root)
            vrep = json.loads((qdir / "verify.json").read_text(encoding="utf-8"))
            errors.extend(verify_profile_spec_freshness(root, prof, state, vrep, require_h1_match=True))
        if state.get("plan_inputs_sha") != compute_plan_inputs_sha(root):
            errors.append("plan inputs changed since last `qsf plan` (re-run `qsf plan`, `qsf emit`, `qsf eval`, H2)")
        if state.get("emit_plan_sha") != compute_plan_outputs_sha(root):
            errors.append("staging bundle is stale relative to current plan outputs (re-run `qsf emit`, `qsf eval`, H2)")
        return (len(errors) == 0), errors

    return False, [f"unknown CLI stage: '{stage}'"]


def _load_preserved_ids(repo_root: Path) -> Optional[Dict[str, Any]]:
    p = _qsf_dir(repo_root) / "preserved-ids.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def next_task(repo_root: str | Path) -> Dict[str, Any]:
    """Return next step contract per DESIGN.md §4.4 (`qsf next --json`)."""
    root = Path(repo_root).resolve()
    state = load_state(root)
    stage = state["stage"]
    profile = _load_profile(root)
    recon = _load_recon(root)

    if stage == "done":
        return {"kind": "done", "stage": "done", "instructions": "Testing SKILL pipeline completed and installed."}

    if stage == "recon":
        return {
            "kind": "cli_run",
            "stage": "recon",
            "cmd": "qsf recon",
            "instructions": "Run static recon detectors to build .qsf/recon.json and .qsf/recon-digest.md.",
            "inputs": [],
        }

    if stage == "model":
        preserved_ids = _load_preserved_ids(root)
        preserve_note = " MUST preserve historical IDs listed in `existing.preserved_ids` so existing test-bindings do not orphan." if preserved_ids else ""
        stale_parts = list(state.get("stale_parts", []))
        if stale_parts:
            part = stale_parts[0]
            ex_payload: Any = profile.get(part)
            if preserved_ids:
                ex_payload = {"current": profile.get(part), "preserved_ids": preserved_ids}
            return {
                "kind": "agent_task",
                "stage": "model",
                "part": part,
                "instructions": f"Incremental refresh: update profile part `{part}` preserving existing entity IDs (see references/stage-model.md).{preserve_note}",
                "inputs": [".qsf/recon-digest.md", ".qsf/recon.json", f".qsf/profile.json#{part}"] + ([".qsf/preserved-ids.json"] if preserved_ids else []),
                "output": {
                    "file": f".qsf/inbox/{part}.json",
                    "submit_cmd": f"qsf submit model:{part} .qsf/inbox/{part}.json",
                    "schema": f"schemas/profile.schema.json#/properties/{part}",
                },
                "kb": ["recipes/core-scope.md"],
                "existing": ex_payload,
            }

        done_batches = set(state.get("completed_batches", []))
        for bname, parts, kbs in MODEL_BATCHES:
            if bname in done_batches:
                continue
            if bname == "ux_game" and not _needs_ux_game_batch(profile, recon):
                state.setdefault("completed_batches", []).append("ux_game")
                save_state(root, state)
                continue
            existing_data: Dict[str, Any] = {p: profile.get(p) for p in parts if p in profile}
            if preserved_ids:
                existing_data["preserved_ids"] = preserved_ids
            return {
                "kind": "agent_task",
                "stage": "model",
                "part": bname,
                "parts": list(parts),
                "instructions": f"Extract profile batch `{bname}` ({', '.join(parts)}) with verified evidence anchors (see references/stage-model.md).{preserve_note}",
                "inputs": [".qsf/recon-digest.md", ".qsf/recon.json", ".qsf/profile.json"] + ([".qsf/preserved-ids.json"] if preserved_ids else []),
                "output": {
                    "file": f".qsf/inbox/{bname}.json",
                    "submit_cmd": f"qsf submit model:{bname} .qsf/inbox/{bname}.json",
                    "schema": "schemas/profile.schema.json",
                },
                "kb": list(kbs),
                "existing": existing_data,
            }
        # All batches completed -> advance to verify
        state["stage"] = "verify"
        save_state(root, state)
        stage = "verify"

    if stage == "verify":
        return {
            "kind": "cli_run",
            "stage": "verify",
            "cmd": "qsf verify",
            "instructions": "Run command & hook verification (prompts host trust authorization first for untrusted repos).",
            "inputs": [".qsf/profile.json", ".qsf/recon.json"],
        }

    if stage == "h1":
        return {
            "kind": "human_wait",
            "stage": "h1",
            "instructions": "Present .qsf/h1-questions.md to user, collect decisions in .qsf/h1-answers.json, then run `qsf submit h1 .qsf/h1-answers.json` (or `--assume-defaults`).",
            "inputs": [".qsf/h1-questions.md", ".qsf/h1-answers.json"],
            "output": {
                "file": ".qsf/h1-answers.json",
                "submit_cmd": "qsf submit h1 .qsf/h1-answers.json",
            },
        }

    if stage == "plan":
        return {
            "kind": "cli_run",
            "stage": "plan",
            "cmd": "qsf plan",
            "instructions": "Evaluate KB rules, build coverage universe + policy.json + charters + TG drafts (optionally submit `plan:overrides`).",
            "inputs": [".qsf/profile.json", ".qsf/verify.json"],
        }

    if stage == "emit":
        pending_slots = list(state.get("pending_slots", []))
        if pending_slots:
            return {
                "kind": "agent_task",
                "stage": "emit",
                "part": "slots",
                "instructions": f"Fill narrative slots ({', '.join(pending_slots)}) obeying budget and submit via `qsf submit emit:slots`.",
                "inputs": [".qsf/profile.json", ".qsf/plan.json"],
                "output": {
                    "file": ".qsf/inbox/emit-slots.json",
                    "submit_cmd": "qsf submit emit:slots .qsf/inbox/emit-slots.json",
                },
                "kb": ["references/stage-emit-install.md"],
            }
        return {
            "kind": "cli_run",
            "stage": "emit",
            "cmd": "qsf emit",
            "instructions": "Render SKILL staging directory, copy qsf_rt.py, generate evals, and compute non-self-referential staging_sha256.",
            "inputs": [".qsf/profile.json", ".qsf/plan.json", ".qsf/verify.json"],
        }

    if stage == "eval":
        return {
            "kind": "cli_run",
            "stage": "eval",
            "cmd": "qsf eval",
            "instructions": "Run full `qsf lint` and consistency verification bound to current staging_sha256.",
            "inputs": [".qsf/skill-staging"],
        }

    if stage == "h2":
        return {
            "kind": "human_wait",
            "stage": "h2",
            "staging_sha256": state.get("staging_sha256"),
            "lint_state": state.get("lint_state"),
            "instructions": "Present staging summary, lint report, and staging_sha256 to user; submit approval via `qsf submit h2 .qsf/inbox/h2.json`.",
            "inputs": [".qsf/skill-staging", ".qsf/eval.json"],
            "output": {
                "file": ".qsf/inbox/h2.json",
                "submit_cmd": "qsf submit h2 .qsf/inbox/h2.json",
            },
        }

    if stage == "install":
        return {
            "kind": "cli_run",
            "stage": "install",
            "cmd": "qsf install",
            "instructions": "Verify 3 install gates (live staging_sha256 == H2 approved, lint_errors == 0) and install SKILL into .agents/skills/ + mirrors + AGENTS.md pointer.",
            "inputs": [".qsf/skill-staging", ".qsf/state.json"],
        }

    return {"kind": "done", "stage": stage, "instructions": f"Current stage: {stage}"}


def submit_artifact(
    repo_root: str | Path,
    target: str,
    payload_path: str | Path,
    *,
    append: bool = False,
    assume_defaults: bool = False,
) -> Dict[str, Any]:
    """Handle `qsf submit <stage[:batch|part]> <file>` (DESIGN.md §4.4)."""
    root = Path(repo_root).resolve()
    state = load_state(root)
    payload_file = Path(payload_path)
    if not payload_file.is_file():
        return {"ok": False, "exit_code": 2, "errors": [f"file not found: {payload_path}"]}
    try:
        data = json.loads(payload_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"ok": False, "exit_code": 2, "errors": [f"invalid JSON: {exc}"]}

    # 1. model:<batch|part>
    if target.startswith("model:"):
        sub = target.split(":", 1)[1]
        return _submit_model(root, state, sub, data, append=append)

    # 2. verify:diagnosis
    if target == "verify:diagnosis":
        if not isinstance(data, dict):
            return {"ok": False, "exit_code": 2, "errors": ["verify:diagnosis payload must be an object {cmd_id: {cause, fix_hint}}"]}
        for cid, diag in data.items():
            if not isinstance(diag, dict) or not diag.get("cause") or not diag.get("fix_hint"):
                return {"ok": False, "exit_code": 2, "errors": [f"{cid}: requires non-empty 'cause' and 'fix_hint'"]}
        (_qsf_dir(root) / "verify-diagnosis.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        invalidate_downstream_state(state, invalidate_plan=False)
        save_state(root, state)
        return {"ok": True, "exit_code": 0, "diagnosed": sorted(data.keys())}

    # 3. h1
    if target == "h1":
        return _submit_h1(root, state, data, assume_defaults=assume_defaults)

    # 4. plan:overrides
    if target == "plan:overrides":
        return _submit_plan_overrides(root, state, data)

    # 5. emit:slots
    if target == "emit:slots":
        return _submit_emit_slots(root, state, data)

    # 6. bindings:verify
    if target == "bindings:verify":
        return _submit_bindings_verify(root, state, data)

    # 7. h2
    if target == "h2":
        return _submit_h2(root, state, data)

    return {"ok": False, "exit_code": 2, "errors": [f"unsupported submit target: '{target}'"]}


def _submit_model(
    root: Path,
    state: Dict[str, Any],
    sub: str,
    data: Any,
    *,
    append: bool,
) -> Dict[str, Any]:
    recon = _load_recon(root)
    profile = _load_profile(root)
    if sub in BATCH_TO_PARTS:
        if not isinstance(data, dict):
            return {"ok": False, "exit_code": 2, "errors": [f"model:{sub} payload must be a JSON object"]}
        parts = list(BATCH_TO_PARTS[sub])
        allowed = set(parts)
        unknown = set(data.keys()) - allowed
        if unknown:
            return {"ok": False, "exit_code": 2, "errors": [f"unexpected keys for batch '{sub}': {sorted(unknown)}"]}
        updated_parts: List[str] = []
        for p in parts:
            if p not in data:
                continue
            val = data[p]
            if append and isinstance(profile.get(p), list) and isinstance(val, list):
                profile[p] = profile[p] + val
            else:
                profile[p] = val
            updated_parts.append(p)
    elif sub in ALL_MODEL_PARTS:
        parts = [sub]
        val = data[sub] if (isinstance(data, dict) and sub in data and len(data) == 1) else data
        if append and isinstance(profile.get(sub), list) and isinstance(val, list):
            profile[sub] = profile[sub] + val
        else:
            profile[sub] = val
        updated_parts = [sub]
    else:
        return {"ok": False, "exit_code": 2, "errors": [f"unknown model batch/part: '{sub}'"]}

    warnings = _enrich_profile_derived_fields(profile, recon)
    sem_errors = _validate_profile_semantics(root, profile, updated_parts)

    # Validate individual updated parts against profile.schema.json properties
    prof_schema = load_schema(schemas_dir() / "profile.schema.json")
    schema_errors: List[str] = []
    for p in updated_parts:
        prop_schema = prof_schema["properties"].get(p)
        if prop_schema is None:
            continue
        sub_schema = {"$defs": prof_schema.get("$defs", {}), **prop_schema}
        for iss in validate(profile[p], sub_schema):
            schema_errors.append(f"{p}{iss.path.lstrip('$')}: {iss.message}")

    all_errors = schema_errors + sem_errors
    if all_errors:
        return {"ok": False, "exit_code": 2, "errors": all_errors}

    _save_profile(root, profile)
    state["verify_spec_deps_sha"] = None
    state["h1_spec_deps_sha"] = None
    invalidate_downstream_state(state, invalidate_plan=True)
    state["h1_completed"] = False
    stage_idx = {s: i for i, s in enumerate(STAGES)}

    # Update progress in state.json
    if sub in BATCH_TO_PARTS:
        if sub not in state.setdefault("completed_batches", []):
            state["completed_batches"].append(sub)
        # Auto-skip ux_game if core_scope says neither UI nor game
        if sub == "core_scope" and not _needs_ux_game_batch(profile, recon):
            if "ux_game" not in state["completed_batches"]:
                state["completed_batches"].append("ux_game")
        required_batches = {b for b, _, _ in MODEL_BATCHES}
        if required_batches.issubset(set(state["completed_batches"])):
            # Final full-profile schema validation
            full_issues = validate(profile, prof_schema)
            if full_issues:
                return {"ok": False, "exit_code": 2, "errors": [str(i) for i in full_issues]}
            state["stage"] = "verify"
    else:
        if sub in state.get("stale_parts", []):
            state["stale_parts"] = [x for x in state["stale_parts"] if x != sub]
            if not state["stale_parts"]:
                state["stage"] = "verify"
        elif not state.get("stale_parts") and stage_idx.get(state.get("stage", "init"), 0) > stage_idx["verify"]:
            state["stage"] = "verify"

    save_state(root, state)
    return {
        "ok": True,
        "exit_code": 0,
        "updated_parts": updated_parts,
        "warnings": warnings,
        "stage": state["stage"],
    }


def _submit_h1(root: Path, state: Dict[str, Any], data: Any, *, assume_defaults: bool = False) -> Dict[str, Any]:
    if not isinstance(data, dict):
        return {"ok": False, "exit_code": 2, "errors": ["h1 payload must be a JSON object keyed by Q-xxx"]}
    profile = _load_profile(root)
    q_by_id = {q["id"]: q for q in profile.get("open_questions", [])}

    # Build lookup for expectations
    exp_lookup: Dict[str, Tuple[Dict[str, Any], str]] = {}
    for f in profile.get("features", []):
        for ac in f.get("acceptance_criteria", []):
            exp_lookup[f"{f['id']}#{ac['acid']}"] = (ac, ac["text"])
    for br in profile.get("business_rules", []):
        for act in br.get("actions", []):
            exp_lookup[f"{br['id']}#{act['aid']}"] = (act, act["text"])
    for o in profile.get("oracles", []):
        exp_lookup[o["id"]] = (o, o["definition"])

    errors: List[str] = []
    confirmed_ids: List[str] = []
    rejected_blocks: List[str] = []
    accepted_defaults: List[str] = []
    now = _now_iso()

    for qid, ans in data.items():
        if qid not in q_by_id:
            errors.append(f"unknown open_question ID '{qid}'")
            continue
        if not isinstance(ans, dict):
            errors.append(f"{qid}: answer must be an object")
            continue
        decision = "accept_default" if assume_defaults else ans.get("decision", "unanswered")
        if decision not in ("unanswered", "confirmed", "rejected", "accept_default"):
            errors.append(f"{qid}: invalid decision '{decision}'")
            continue

        qobj = q_by_id[qid]
        qobj["decision"] = decision
        if ans.get("answer"):
            qobj["answer"] = str(ans["answer"])
        qobj["answered_by"] = "default" if decision == "accept_default" else "human"

        if decision == "confirmed":
            eref = ans.get("expectation_ref") or qobj.get("expectation_ref")
            esub_sha = ans.get("expectation_sha256")
            if eref and eref in exp_lookup:
                target_obj, cur_text = exp_lookup[eref]
                cur_sha = compute_expectation_sha256(cur_text)
                if esub_sha != cur_sha:
                    errors.append(
                        f"{qid}: expectation_sha256 mismatch for '{eref}' (submitted {esub_sha!r} != current {cur_sha!r}); re-confirm against latest expectation text"
                    )
                    continue
                target_obj["status"] = "confirmed"
                target_obj.setdefault("expectation_evidence", []).append({
                    "kind": "human",
                    "ref": f"H1#{qid}",
                    "quote": (str(ans.get("answer") or cur_text))[:200],
                    "at": now,
                })
            confirmed_ids.append(qid)
        elif decision == "rejected":
            rejected_blocks.extend(qobj.get("blocks", []))
        elif decision == "accept_default":
            accepted_defaults.append(qid)

    if errors:
        return {"ok": False, "exit_code": 2, "errors": errors}

    # Verify spec dependency files did not drift after `qsf verify` before confirming H1
    vrep_path = _qsf_dir(root) / "verify.json"
    vrep = json.loads(vrep_path.read_text(encoding="utf-8")) if vrep_path.is_file() else None
    spec_errors = verify_profile_spec_freshness(root, profile, state, vrep, require_h1_match=False)
    if spec_errors:
        return {"ok": False, "exit_code": 2, "errors": spec_errors}

    _save_profile(root, profile)
    (_qsf_dir(root) / "h1-answers.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    invalidate_downstream_state(state, invalidate_plan=True)

    if rejected_blocks:
        # Roll back to model stage only for affected parts
        affected_parts: List[str] = []
        for blk in rejected_blocks:
            if blk.startswith("F-"):
                affected_parts.append("features")
            elif blk.startswith("BR-"):
                affected_parts.append("business_rules")
            elif blk.startswith("SM-"):
                affected_parts.append("state_machines")
            elif blk.startswith("OR-"):
                affected_parts.append("oracles")
            elif blk.startswith("R-"):
                affected_parts.append("risks")
        state["stale_parts"] = sorted(set(affected_parts)) or ["open_questions"]
        state["h1_completed"] = False
        state["h1_spec_deps_sha"] = None
        state["stage"] = "model"
    else:
        state["h1_completed"] = True
        state["h1_spec_deps_sha"] = compute_spec_deps_sha(root, profile)
        state["h1_assumed_defaults"] = bool(assume_defaults or (accepted_defaults and not confirmed_ids))
        state["stage"] = "plan"

    save_state(root, state)
    return {
        "ok": True,
        "exit_code": 0,
        "confirmed": confirmed_ids,
        "accepted_defaults": accepted_defaults,
        "rejected_blocks": sorted(set(rejected_blocks)),
        "stage": state["stage"],
    }


def _submit_plan_overrides(root: Path, state: Dict[str, Any], data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        return {"ok": False, "exit_code": 2, "errors": ["plan:overrides payload must be an object"]}
    plan_path = _qsf_dir(root) / "plan.json"
    if not plan_path.is_file():
        return {"ok": False, "exit_code": 2, "errors": ["plan.json not found (run `qsf plan` first)"]}
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    profile = _load_profile(root)

    if isinstance(data.get("technique_assignments"), list):
        by_id = {ta["id"]: ta for ta in plan.get("technique_assignments", [])}
        for ta in data["technique_assignments"]:
            by_id[ta["id"]] = ta
        plan["technique_assignments"] = [by_id[k] for k in sorted(by_id)]

    if isinstance(data.get("charters"), list):
        by_id = {ch["id"]: ch for ch in plan.get("charters", [])}
        for ch in data["charters"]:
            by_id[ch["id"]] = ch
        plan["charters"] = [by_id[k] for k in sorted(by_id)]

    if isinstance(data.get("new_invariants"), list):
        for inv in data["new_invariants"]:
            inv_rec = dict(inv)
            inv_rec["status"] = "inferred"
            profile.setdefault("invariants", []).append(inv_rec)
        _save_profile(root, profile)

    issues = validate(plan, load_schema(schemas_dir() / "plan.schema.json"))
    if issues:
        return {"ok": False, "exit_code": 2, "errors": [str(i) for i in issues]}

    plan_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    state["plan_inputs_sha"] = compute_plan_inputs_sha(root)
    state["plan_outputs_sha"] = compute_plan_outputs_sha(root)
    invalidate_downstream_state(state, invalidate_plan=False)
    stage_idx = {s: i for i, s in enumerate(STAGES)}
    if stage_idx.get(state.get("stage", "init"), 0) > stage_idx["emit"]:
        state["stage"] = "emit"
    save_state(root, state)
    return {"ok": True, "exit_code": 0, "stage": state["stage"]}


def _submit_emit_slots(root: Path, state: Dict[str, Any], data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        return {"ok": False, "exit_code": 2, "errors": ["emit:slots payload must be {slot_id: markdown}"]}
    staging_root = _qsf_dir(root) / "skill-staging" / state["skill_name"]
    if not staging_root.is_dir():
        return {"ok": False, "exit_code": 2, "errors": ["staging directory missing (run `qsf emit` first)"]}

    from qsf.emit.renderer import merge_slots_into_staging

    errors = merge_slots_into_staging(staging_root, data)
    if errors:
        return {"ok": False, "exit_code": 2, "errors": errors}

    # Recompute non-self-referential staging_sha256 AFTER final slot merge & invalidate prior H2
    new_sha = compute_staging_sha256(staging_root)
    state["staging_sha256"] = new_sha
    state["pending_slots"] = []
    state["h2_approval"] = None
    state["lint_state"] = None
    state["stage"] = "eval"
    save_state(root, state)
    return {"ok": True, "exit_code": 0, "staging_sha256": new_sha, "stage": state["stage"]}


def _submit_bindings_verify(root: Path, state: Dict[str, Any], data: Any) -> Dict[str, Any]:
    if not isinstance(data, list):
        return {"ok": False, "exit_code": 2, "errors": ["bindings:verify payload must be a JSON array of candidates"]}

    # Locate policy.json (prefer staging, fallback to installed SKILL)
    skill_name = state["skill_name"]
    policy_candidates = [
        _qsf_dir(root) / "skill-staging" / skill_name / "assets" / "policy.json",
        root / ".agents" / "skills" / skill_name / "assets" / "policy.json",
        _qsf_dir(root) / "policy.json",
    ]
    policy_path = next((p for p in policy_candidates if p.is_file()), None)
    if policy_path is None:
        return {"ok": False, "exit_code": 2, "errors": ["policy.json not found; run `qsf plan` or `qsf emit` first"]}
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    current_snap = capture_source_snapshot(root)
    h2_approved = list(state.get("h2_approved_bindings", []))

    verified_path = _qsf_dir(root) / "verified-bindings.json"
    if verified_path.is_file():
        store = json.loads(verified_path.read_text(encoding="utf-8"))
    else:
        store = {"schema": "qsf/test-bindings@1", "bindings": {}}

    errors: List[str] = []
    pending_h2: List[Dict[str, Any]] = []
    verified_ids: List[str] = []

    for cand in data:
        if not isinstance(cand, dict) or not cand.get("run_id"):
            errors.append("each binding candidate must be an object containing 'run_id'")
            continue
        run_path = _qsf_dir(root) / cand["run_id"] / "run.json"
        if not run_path.is_file():
            errors.append(f"{cand.get('binding_id', '?')}: run record not found at .qsf/{cand['run_id']}/run.json")
            continue
        run_rec = json.loads(run_path.read_text(encoding="utf-8"))
        res = verify_binding_candidate(
            cand,
            policy,
            run_rec,
            current_snap,
            root,
            h2_approved_bindings=h2_approved,
        )
        if res["status"] == "verified":
            b = res["binding"]
            uid = b["uid"]
            existing = [x for x in store["bindings"].get(uid, []) if x.get("binding_id") != b["binding_id"]]
            existing.append(b)
            store["bindings"][uid] = sorted(existing, key=lambda x: x["binding_id"])
            verified_ids.append(b["binding_id"])
        elif res["status"] == "pending_h2_review":
            pending_h2.append(res["review_card"])
        else:
            errors.extend(f"{cand.get('binding_id', '?')}: {e}" for e in res.get("errors", []))

    if errors:
        return {"ok": False, "exit_code": 2, "errors": errors, "pending_h2_review": pending_h2}

    # Validate final bindings bundle against test-bindings.schema.json
    if store["bindings"]:
        tb_issues = validate(store, load_schema(schemas_dir() / "test-bindings.schema.json"))
        if tb_issues:
            return {"ok": False, "exit_code": 2, "errors": [str(i) for i in tb_issues]}
        verified_path.write_text(json.dumps(store, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if state.get("staging_sha256"):
            invalidate_downstream_state(state, invalidate_plan=False)
            save_state(root, state)

    if pending_h2:
        (_qsf_dir(root) / "pending-binding-reviews.json").write_text(
            json.dumps(pending_h2, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return {
            "ok": False,
            "exit_code": 3,
            "status": "pending_h2_review",
            "verified": verified_ids,
            "pending_h2_review": pending_h2,
        }

    return {"ok": True, "exit_code": 0, "status": "verified", "verified": verified_ids}


def _submit_h2(root: Path, state: Dict[str, Any], data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        return {"ok": False, "exit_code": 2, "errors": ["h2 payload must be an object"]}
    if data.get("approve") is not True:
        return {"ok": False, "exit_code": 2, "errors": ["h2 approval requires approve: true"]}

    staging_root = _qsf_dir(root) / "skill-staging" / state["skill_name"]
    if not staging_root.is_dir():
        return {"ok": False, "exit_code": 2, "errors": ["staging directory missing"]}
    live_sha = compute_staging_sha256(staging_root)
    if data.get("staging_sha256") != live_sha or state.get("staging_sha256") != live_sha:
        return {
            "ok": False,
            "exit_code": 2,
            "errors": [
                f"staging_sha256 mismatch (submitted={data.get('staging_sha256')!r}, state={state.get('staging_sha256')!r}, live={live_sha!r})"
            ],
        }
    lint_state = state.get("lint_state") or {}
    if lint_state.get("staging_sha256") != live_sha or lint_state.get("errors") != 0:
        return {
            "ok": False,
            "exit_code": 2,
            "errors": ["cannot approve H2: lint must pass with 0 errors for current staging_sha256 (run `qsf eval`)"],
        }

    if isinstance(data.get("approved_bindings"), list):
        pending_path = _qsf_dir(root) / "pending-binding-reviews.json"
        pending_cards: List[Dict[str, Any]] = (
            json.loads(pending_path.read_text(encoding="utf-8")) if pending_path.is_file() else []
        )
        cards_by_key = {c["approval_key"]: c for c in pending_cards if isinstance(c, dict) and c.get("approval_key")}
        cards_by_bid: Dict[str, List[Dict[str, Any]]] = {}
        for c in pending_cards:
            if isinstance(c, dict) and c.get("binding_id"):
                cards_by_bid.setdefault(c["binding_id"], []).append(c)

        existing_records: Dict[str, Dict[str, Any]] = {}
        for rec in state.get("h2_approved_bindings", []):
            if isinstance(rec, dict) and rec.get("approval_key"):
                existing_records[rec["approval_key"]] = rec

        bind_errors: List[str] = []
        req_fields = (
            "binding_id", "uid", "oracle_ref", "expectation_sha256",
            "test_sha256", "test_file", "test_name_pattern", "assertion_ref",
        )
        for raw_entry in data["approved_bindings"]:
            if isinstance(raw_entry, dict):
                if all(isinstance(raw_entry.get(k), str) and raw_entry.get(k) for k in req_fields):
                    akey = compute_binding_approval_key(**{k: raw_entry[k] for k in req_fields})
                    if raw_entry.get("approval_key") and raw_entry["approval_key"] != akey:
                        bind_errors.append(f"approved_bindings '{raw_entry['binding_id']}': approval_key mismatch")
                        continue
                    existing_records[akey] = {"approval_key": akey, **{k: raw_entry[k] for k in req_fields}}
                elif isinstance(raw_entry.get("approval_key"), str) and raw_entry["approval_key"] in cards_by_key:
                    card = cards_by_key[raw_entry["approval_key"]]
                    existing_records[card["approval_key"]] = {
                        "approval_key": card["approval_key"],
                        **{k: card[k] for k in req_fields},
                    }
                else:
                    bind_errors.append(
                        f"approved_bindings entry {raw_entry!r} must include all fields {list(req_fields)} or match a pending review card"
                    )
            elif isinstance(raw_entry, str):
                if raw_entry in cards_by_key:
                    card = cards_by_key[raw_entry]
                    existing_records[card["approval_key"]] = {
                        "approval_key": card["approval_key"],
                        **{k: card[k] for k in req_fields},
                    }
                elif raw_entry.startswith("sha256:") and len(raw_entry) == 71:
                    existing_records[raw_entry] = {"approval_key": raw_entry}
                elif raw_entry in cards_by_bid and len(cards_by_bid[raw_entry]) == 1:
                    card = cards_by_bid[raw_entry][0]
                    existing_records[card["approval_key"]] = {
                        "approval_key": card["approval_key"],
                        **{k: card[k] for k in req_fields},
                    }
                else:
                    bind_errors.append(
                        f"approved_bindings '{raw_entry}' cannot be approved by bare ID without a unique matching card in .qsf/pending-binding-reviews.json"
                    )
            else:
                bind_errors.append(f"unsupported approved_bindings entry: {raw_entry!r}")

        if bind_errors:
            return {"ok": False, "exit_code": 2, "errors": bind_errors}
        state["h2_approved_bindings"] = [existing_records[k] for k in sorted(existing_records)]

    state["h2_approval"] = {
        "approved": True,
        "staging_sha256": live_sha,
        "notes": str(data.get("notes", "")),
        "approved_at": _now_iso(),
    }
    state["stage"] = "install"
    save_state(root, state)
    return {"ok": True, "exit_code": 0, "staging_sha256": live_sha, "stage": "install"}


def get_status(repo_root: str | Path) -> Dict[str, Any]:
    root = Path(repo_root).resolve()
    state = load_state(root)
    return {
        "skill_name": state.get("skill_name"),
        "stage": state.get("stage"),
        "source_snapshot": state.get("source_snapshot"),
        "completed_batches": state.get("completed_batches", []),
        "stale_parts": state.get("stale_parts", []),
        "staging_sha256": state.get("staging_sha256"),
        "lint_state": state.get("lint_state"),
        "h2_approved": bool((state.get("h2_approval") or {}).get("approved")),
        "warnings": state.get("warnings", []),
    }
