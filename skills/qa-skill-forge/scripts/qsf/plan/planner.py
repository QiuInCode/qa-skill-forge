"""S4 Test Planner: rule evaluation, universe expansion, policy.json, index.json, charters, TG (DESIGN.md §7.7)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from qsf.conductor import derive_oracle_source
from qsf.paths import kb_dir, schemas_dir
from qsf.plan.rules import eval_predicate, evaluate_technique_rules, load_rules_toml
from qsf.runtime_eval import compute_expectation_sha256, compute_files_sha256, sha256_text
from qsf.schema import load_schema, validate

_STRONG_LEVELS = frozenset({"O2", "O3", "O4", "O5"})
_REF_FILE_RE = re.compile(r"^([^#]+)")


def _extract_file_from_ref(ev: Dict[str, Any]) -> Optional[str]:
    kind = ev.get("kind")
    if kind not in ("code", "doc", "config"):
        return None
    m = _REF_FILE_RE.match(ev.get("ref", ""))
    return m.group(1) if m else None


def _entity_deps_files(entity: Dict[str, Any], feat_mod_paths: Dict[str, List[str]]) -> List[str]:
    files: Set[str] = set()
    for key in ("evidence", "expectation_evidence"):
        for ev in entity.get(key, []) or []:
            f = _extract_file_from_ref(ev)
            if f:
                files.add(f)
    for sub_key in ("acceptance_criteria", "actions"):
        for sub in entity.get(sub_key, []) or []:
            for ev in sub.get("expectation_evidence", []) or []:
                f = _extract_file_from_ref(ev)
                if f:
                    files.add(f)
    fref = entity.get("feature_ref")
    if fref and fref in feat_mod_paths:
        files.update(feat_mod_paths[fref])
    return sorted(files)


def _load_checklists() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    ux_checks: List[Dict[str, Any]] = []
    game_checks: List[Dict[str, Any]] = []
    for name, bucket in (("ux.toml", ux_checks), ("a11y.toml", ux_checks), ("gameplay.toml", game_checks)):
        p = kb_dir() / "checklists" / name
        if p.is_file():
            data = tomllib.loads(p.read_text(encoding="utf-8"))
            for c in data.get("check", []):
                if isinstance(c, dict):
                    bucket.append(c)
    return ux_checks, game_checks


def _build_policy(
    repo_root: Path,
    profile: Dict[str, Any],
    gates: Dict[str, Any],
) -> Dict[str, Any]:
    oracles_map: Dict[str, Any] = {}
    for o in profile.get("oracles", []):
        oid = o["id"]
        evs = o.get("expectation_evidence", [])
        osrc = derive_oracle_source(evs, status=o.get("status", "inferred"))
        exp_deps = sorted({f for ev in evs if (f := _extract_file_from_ref(ev))})
        exp_deps_sha = compute_files_sha256(repo_root, exp_deps) if exp_deps else sha256_text("")
        entry: Dict[str, Any] = {
            "level": o["level"],
            "oracle_source": osrc,
            "calibrated": False,
            "expectation_text": o["definition"],
            "expectation_sha256": compute_expectation_sha256(o["definition"]),
            "expectation_deps": exp_deps,
            "expectation_deps_sha": exp_deps_sha,
        }
        oracles_map[oid] = entry

    risks_map: Dict[str, Any] = {}
    for r in profile.get("risks", []):
        risks_map[r["id"]] = {
            "L": int(r["likelihood"]),
            "I": int(r["impact"]),
            "tier": r["tier"],
            "depth": r["depth"],
        }

    exclusions_map: Dict[str, Any] = {}
    for ex in profile.get("exclusions", []):
        exclusions_map[ex["id"]] = {
            "scope": ex["scope"],
            "reason": ex["reason"],
        }

    return {
        "schema": "qsf/policy@1",
        "oracles": oracles_map,
        "risks": risks_map,
        "gates": gates,
        "exclusions": exclusions_map,
    }


def _select_commands_for_gates(
    profile: Dict[str, Any],
    verify_commands: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, Any], Dict[str, List[str]]]:
    verified_ok = [c for c in verify_commands if c.get("result") in ("pass", "fail")]
    all_cmds = verified_ok or list(profile.get("tech_stack", {}).get("commands", []))
    quick_cmds: List[str] = []
    release_cmds: List[str] = []
    layers: Dict[str, List[str]] = {"static": [], "unit": [], "integration": [], "sim": [], "e2e": [], "explore": [], "audit": []}

    for c in all_cmds:
        cid = c["id"]
        txt = (c.get("cmd", "") + " " + c.get("purpose", "")).lower()
        release_cmds.append(cid)
        if any(k in txt for k in ("lint", "typecheck", "tsc", "mypy", "ruff", "check", "validate")):
            layers["static"].append(cid)
            quick_cmds.append(cid)
        elif any(k in txt for k in ("sim", "balance")):
            layers["sim"].append(cid)
        elif any(k in txt for k in ("e2e", "playwright", "cypress")):
            layers["e2e"].append(cid)
        else:
            layers["unit"].append(cid)
            quick_cmds.append(cid)

    if not quick_cmds and release_cmds:
        quick_cmds = [release_cmds[0]]
    if not release_cmds:
        # Ensure release.commands satisfies minItems: 1 when profile has at least one command
        raw_cmds = profile.get("tech_stack", {}).get("commands", [])
        if raw_cmds:
            release_cmds = [raw_cmds[0]["id"]]
            quick_cmds = [raw_cmds[0]["id"]]

    # Deduplicate preserving order
    quick_cmds = list(dict.fromkeys(quick_cmds))
    release_cmds = list(dict.fromkeys(release_cmds))
    return (
        {
            "quick": {
                "commands": quick_cmds,
                "fallback_commands": quick_cmds[:1],
                "non_test_globs": ["LICENSE", ".gitignore", "README.md", "docs/notes/**"],
                "require_all_p0_verified": True,
                "min_cov": {},
            },
            "release": {
                "commands": release_cmds,
                "require_all_p0_verified": True,
                "min_cov": {},
                "max_residual_risk": 60,
            },
        },
        layers,
    )


def build_plan_bundle(
    repo_root: str | Path,
    profile: Dict[str, Any],
    recon: Optional[Dict[str, Any]] = None,
    verify_report: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run S4 planner and return validated `{plan, universe, policy, index, profile}`."""
    root = Path(repo_root).resolve()
    profile_copy = json.loads(json.dumps(profile))
    verify_cmds = (verify_report or {}).get("commands", [])

    # Build exclusion lookups (modules or entity IDs)
    excl_by_mod: Dict[str, str] = {}
    excl_entity_ids: Set[str] = set()
    for ex in profile_copy.get("exclusions", []):
        for m in ex.get("module_refs", []) or []:
            excl_by_mod[m] = ex["id"]
    for f in profile_copy.get("features", []):
        fmods = set(f.get("module_refs", []))
        if fmods and fmods.issubset(set(excl_by_mod.keys())):
            excl_entity_ids.add(f["id"])

    # Risk lookup and inheritance
    risks = profile_copy.get("risks", [])
    risk_by_id = {r["id"]: r for r in risks}
    risk_score = {r["id"]: int(r["likelihood"]) * int(r["impact"]) for r in risks}

    # Feature -> modules & file paths
    mod_path_map = {m["id"]: m["path"] for m in (recon or {}).get("modules", [])}
    for m in profile_copy.get("architecture", {}).get("modules", []):
        if m.get("id") and m.get("path"):
            mod_path_map.setdefault(m["id"], m["path"])

    feat_mods: Dict[str, List[str]] = {f["id"]: list(f.get("module_refs", [])) for f in profile_copy.get("features", [])}
    feat_mod_paths: Dict[str, List[str]] = {
        fid: [mod_path_map[m] for m in mods if m in mod_path_map] for fid, mods in feat_mods.items()
    }

    def inherited_risks(ref_id: str, feature_ref: Optional[str] = None) -> List[str]:
        matched: List[str] = []
        for r in risks:
            erefs = set(r.get("element_refs", []))
            if ref_id in erefs or (feature_ref and feature_ref in erefs):
                matched.append(r["id"])
        return sorted(set(matched))

    def depth_for_target(target_id: str, feature_ref: Optional[str] = None) -> str:
        rids = inherited_risks(target_id, feature_ref)
        if not rids:
            return "standard"
        order = {"smoke": 0, "standard": 1, "deep": 2}
        return max((risk_by_id[rid]["depth"] for rid in rids), key=lambda d: order.get(d, 1))

    # 1. Evaluate KB technique rules
    tech_rules = load_rules_toml(kb_dir() / "rules" / "techniques.toml")
    raw_matches = evaluate_technique_rules(profile_copy, tech_rules, exempt_entity_ids=excl_entity_ids)

    # Ensure every oracle level referenced has an OR-xxx entity in profile
    oracles_list: List[Dict[str, Any]] = profile_copy.setdefault("oracles", [])
    existing_or_nums = [int(o["id"].split("-")[1]) for o in oracles_list if re.match(r"^OR-\d+$", o.get("id", ""))]
    next_or_num = max(existing_or_nums, default=0) + 1

    def find_or_create_oracle(target_id: str, level: str, hint: str) -> str:
        for o in oracles_list:
            if target_id in o.get("applies_to", []):
                return o["id"]
        for o in oracles_list:
            if o.get("level") == level:
                return o["id"]
        nonlocal next_or_num
        oid = f"OR-{next_or_num:03d}"
        next_or_num += 1
        oracles_list.append({
            "id": oid,
            "level": level,
            "applies_to": [target_id],
            "definition": f"[auto-placeholder] {hint} ({target_id})",
            "expectation_evidence": [{"kind": "default", "ref": "kb:rules/oracles#levels"}],
        })
        return oid

    technique_assignments: List[Dict[str, Any]] = []
    ta_by_target: Dict[str, List[str]] = {}
    for idx, m in enumerate(raw_matches, start=1):
        ta_id = f"TA-{idx:03d}"
        tgt = m["target"]
        d = depth_for_target(tgt)
        oid = find_or_create_oracle(tgt, m["oracle_level"], m["technique"])
        ta = {
            "id": ta_id,
            "rule": m["rule_id"],
            "technique": m["technique"],
            "targets": [tgt],
            "depth": d,
            "oracle": oid,
            "rationale": m["rationale"] or f"Rule {m['rule_id']} matched {tgt}",
        }
        technique_assignments.append(ta)
        ta_by_target.setdefault(tgt, []).append(ta_id)

    # 2. Expand Coverage Universe (DESIGN.md §12.1)
    raw_items: List[Dict[str, Any]] = []

    def add_item(
        uid: str,
        dim: str,
        ref: str,
        label: str,
        rrefs: List[str],
        required_c: float,
        mod_refs: List[str],
        deps_files: List[str],
        suggested: List[str],
        exempt: bool = False,
        exclusion_ref: Optional[str] = None,
    ) -> None:
        item: Dict[str, Any] = {
            "uid": uid,
            "dim": dim,
            "ref": ref,
            "label": label,
            "weight": 0.0,
            "risk_refs": rrefs,
            "required_c": required_c,
            "suggested": suggested,
            "exempt": exempt,
            "module_refs": sorted(set(mod_refs)),
            "deps_files": sorted(set(deps_files)),
            "deps_hash": compute_files_sha256(root, deps_files) if deps_files else sha256_text(uid),
        }
        if exclusion_ref:
            item["exclusion_ref"] = exclusion_ref
        raw_items.append(item)

    # requirement: features[].acceptance_criteria
    for f in profile_copy.get("features", []):
        fid = f["id"]
        fmods = list(f.get("module_refs", []))
        ex_ref = next((excl_by_mod[m] for m in fmods if m in excl_by_mod), None)
        is_ex = fid in excl_entity_ids or (ex_ref is not None and len(fmods) == 1)
        deps = _entity_deps_files(f, feat_mod_paths)
        rrefs = inherited_risks(fid)
        for ac in f.get("acceptance_criteria", []):
            add_item(
                uid=f"req:{fid}:{ac['acid']}",
                dim="requirement",
                ref=fid,
                label=ac["text"][:120],
                rrefs=rrefs,
                required_c=1.0,
                mod_refs=fmods,
                deps_files=deps,
                suggested=ta_by_target.get(fid, []),
                exempt=is_ex,
                exclusion_ref=ex_ref if is_ex else None,
            )

    # rule: business_rules decision_table columns or whole rule
    for br in profile_copy.get("business_rules", []):
        brid = br["id"]
        fref = br.get("feature_ref", "")
        fmods = feat_mods.get(fref, [])
        deps = _entity_deps_files(br, feat_mod_paths)
        rrefs = inherited_risks(brid, fref)
        dt = br.get("decision_table") or []
        if dt:
            for col in dt:
                sig = str(col.get("signature") or col.get("id") or "col")
                add_item(
                    uid=f"rule:{brid}:{sig}",
                    dim="rule",
                    ref=brid,
                    label=f"{br['statement'][:80]} [{sig}]",
                    rrefs=rrefs,
                    required_c=1.0,
                    mod_refs=fmods,
                    deps_files=deps,
                    suggested=ta_by_target.get(brid, []),
                )
        else:
            add_item(
                uid=f"rule:{brid}:default",
                dim="rule",
                ref=brid,
                label=br["statement"][:120],
                rrefs=rrefs,
                required_c=1.0,
                mod_refs=fmods,
                deps_files=deps,
                suggested=ta_by_target.get(brid, []),
            )

    # data: data_domains boundaries & invalid classes
    for dd in profile_copy.get("data_domains", []):
        ddid = dd["id"]
        deps = _entity_deps_files(dd, feat_mod_paths)
        rrefs = inherited_risks(ddid)
        bounds = dd.get("boundaries") or ["default"]
        for b in bounds:
            bkey = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(b)).strip("_") or "b"
            add_item(
                uid=f"data:{ddid}:b-{bkey}",
                dim="data",
                ref=ddid,
                label=f"{dd['field']} boundary {b}",
                rrefs=rrefs,
                required_c=1.0,
                mod_refs=[],
                deps_files=deps,
                suggested=ta_by_target.get(ddid, []),
            )

    # state & transition: state_machines (using stable tid / eid!)
    for sm in profile_copy.get("state_machines", []):
        smid = sm["id"]
        deps = _entity_deps_files(sm, feat_mod_paths)
        rrefs = inherited_risks(smid)
        for st in sm.get("states", []):
            add_item(
                uid=f"state:{smid}:{st}",
                dim="state",
                ref=smid,
                label=f"{smid} state {st}",
                rrefs=rrefs,
                required_c=1.0,
                mod_refs=[],
                deps_files=deps,
                suggested=ta_by_target.get(smid, []),
            )
        for tr in sm.get("transitions", []):
            add_item(
                uid=f"tr:{smid}:{tr['tid']}",
                dim="transition",
                ref=smid,
                label=f"{tr['from']} --({tr['event']})--> {tr['to']}",
                rrefs=rrefs,
                required_c=1.0,
                mod_refs=[],
                deps_files=deps,
                suggested=ta_by_target.get(smid, []),
            )
        for ie in sm.get("illegal_events", []) or []:
            add_item(
                uid=f"tr:{smid}:illegal:{ie['eid']}",
                dim="transition",
                ref=smid,
                label=f"illegal {ie['event']} in {ie['state']} -> {ie['expected']}",
                rrefs=rrefs,
                required_c=1.0,
                mod_refs=[],
                deps_files=deps,
                suggested=ta_by_target.get(smid, []),
            )

    # invariant
    for inv in profile_copy.get("invariants", []):
        iid = inv["id"]
        deps = _entity_deps_files(inv, feat_mod_paths)
        rrefs = inherited_risks(iid)
        add_item(
            uid=f"inv:{iid}",
            dim="invariant",
            ref=iid,
            label=inv["statement"][:120],
            rrefs=rrefs,
            required_c=1.0,
            mod_refs=[],
            deps_files=deps,
            suggested=ta_by_target.get(iid, []),
        )

    # screen_state & journey
    ui = profile_copy.get("ui_model") or {}
    for sc in ui.get("screens", []) or []:
        scid = sc.get("id", "SC-000")
        for st in sc.get("states", ["populated"]):
            add_item(
                uid=f"ss:{scid}:{st}",
                dim="screen_state",
                ref=scid,
                label=f"{sc.get('name', scid)} ({st})",
                rrefs=inherited_risks(scid),
                required_c=0.7,
                mod_refs=[],
                deps_files=[],
                suggested=ta_by_target.get("ux_check", []),
            )
    for j in ui.get("journeys", []) or []:
        if isinstance(j, dict) and j.get("id"):
            jid = j["id"]
            add_item(
                uid=f"j:{jid}",
                dim="journey",
                ref=jid,
                label=str(j.get("name") or j.get("goal") or jid),
                rrefs=inherited_risks(jid),
                required_c=1.0,
                mod_refs=[],
                deps_files=[],
                suggested=ta_by_target.get("ux_check", []),
            )

    # ux_check & game_check from KB checklists
    ux_checks, game_checks = _load_checklists()
    lvl_req_c = {"A": 1.0, "J": 0.7, "H": 0.0}
    if ui.get("screens"):
        for chk in ux_checks:
            applies = chk.get("applies_when")
            if applies and not eval_predicate(profile_copy, applies):
                continue
            rc = lvl_req_c.get(chk.get("level", "J"), 0.7)
            for sc in ui["screens"][:5]:
                scid = sc.get("id", "SC-001")
                add_item(
                    uid=f"ux:{scid}:{chk['id']}",
                    dim="ux_check",
                    ref=scid,
                    label=chk.get("statement", chk["id"])[:120],
                    rrefs=inherited_risks(scid),
                    required_c=rc,
                    mod_refs=[],
                    deps_files=[],
                    suggested=ta_by_target.get("ux_check", []),
                )
    if profile_copy.get("game_model"):
        for chk in game_checks:
            applies = chk.get("applies_when")
            if applies and not eval_predicate(profile_copy, applies):
                continue
            rc = lvl_req_c.get(chk.get("level", "A"), 0.7)
            add_item(
                uid=f"gm:{chk['id']}",
                dim="game_check",
                ref="game_model",
                label=chk.get("statement", chk["id"])[:120],
                rrefs=[],
                required_c=rc,
                mod_refs=[],
                deps_files=[],
                suggested=ta_by_target.get("game_check", ta_by_target.get("game_model.existing_sim", [])),
            )

    # risk dimension
    for r in risks:
        rid = r["id"]
        rc = {"deep": 1.0, "standard": 0.7, "smoke": 0.3}.get(r["depth"], 0.7)
        add_item(
            uid=f"risk:{rid}",
            dim="risk",
            ref=rid,
            label=r["title"][:120],
            rrefs=[rid],
            required_c=rc,
            mod_refs=[],
            deps_files=[],
            suggested=ta_by_target.get(rid, []),
        )

    # Normalize weights across non-exempt items (DESIGN.md §12.2: max inherited risk score / sum; default score = 4)
    active_items = [it for it in raw_items if not it.get("exempt")]
    raw_scores: List[float] = []
    for it in active_items:
        sc = max((risk_score.get(rid, 4) for rid in it["risk_refs"]), default=4)
        raw_scores.append(float(sc))
    total_score = sum(raw_scores) or 1.0
    for it, sc in zip(active_items, raw_scores):
        it["weight"] = round(sc / total_score, 6)
    for it in raw_items:
        if it.get("exempt"):
            it["weight"] = 0.0

    # Strip exempt=False cleanly or keep bool (universe.schema.json allows boolean exempt)
    universe = {"schema": "qsf/universe@1", "items": raw_items}
    dims = sorted({it["dim"] for it in active_items}) or ["risk"]

    # 3. Gates & layers
    gates, layers = _select_commands_for_gates(profile_copy, verify_cmds)
    # Set sensible min_cov for active core dimensions
    for d, q_thr, r_thr in (("rule", 0.6, 0.8), ("state", 0.6, 0.8), ("invariant", 0.6, 0.8), ("requirement", 0.6, 0.8), ("game_check", 0.5, 0.7)):
        if d in dims:
            gates["quick"]["min_cov"][d] = q_thr
            gates["release"]["min_cov"][d] = r_thr

    # 4. Charters (1+ per P0/P1 risk)
    charters: List[Dict[str, Any]] = []
    for idx, r in enumerate([r for r in risks if r.get("tier") in ("P0", "P1")], start=1):
        persona = "breaker" if r.get("tier") == "P0" else "normal"
        charters.append({
            "id": f"CH-{idx:03d}",
            "mission": f"探索 {r['title']}（{', '.join(r.get('element_refs', []))}），使用 {persona} persona 暴露边界与异常路径",
            "risk_refs": [r["id"]],
            "timebox_min": 20 if r.get("tier") == "P0" else 15,
            "persona": persona,
        })

    # 5. Testability Gaps (deep risks lacking strong O2-O5 intent oracle)
    testability_gaps: List[Dict[str, Any]] = []
    tg_idx = 1
    oracles_by_target: Dict[str, List[Dict[str, Any]]] = {}
    for o in oracles_list:
        for t in o.get("applies_to", []):
            oracles_by_target.setdefault(t, []).append(o)
    for r in risks:
        if r.get("depth") != "deep":
            continue
        matched_oracles = [o for eref in r.get("element_refs", []) for o in oracles_by_target.get(eref, [])]
        has_strong = any(o.get("level") in _STRONG_LEVELS for o in matched_oracles)
        if not has_strong:
            testability_gaps.append({
                "id": f"TG-{tg_idx:03d}",
                "gap": f"P0 风险 {r['id']}（{r['title']}）缺少 O2-O5 强 Oracle",
                "impact": "无法在 release 门禁达到 StrongVerified",
                "suggestion": "补充可无头验证的规格断言（O2）、不变量（O3）或暴露确定性状态钩子",
                "effort": "M",
            })
            tg_idx += 1

    plan = {
        "schema": "qsf/plan@1",
        "layers": layers,
        "technique_assignments": technique_assignments,
        "universe": {"dimensions": dims},
        "charters": charters,
        "gates": gates,
        "testability_gaps": testability_gaps,
    }
    policy = _build_policy(root, profile_copy, gates)

    # 6. Build assets/index.json for qsf_rt scope
    default_cmds = gates["quick"]["commands"]
    index_modules: List[Dict[str, Any]] = []
    for m in (recon or {}).get("modules", []):
        mpath = m["path"]
        glob_pat = f"{mpath}/*" if mpath != "." else "*"
        globs = [glob_pat, f"{mpath}/**/*"] if mpath != "." else ["*.py", "*.ts", "*.js", "*.swift", "*.gd"]
        index_modules.append({
            "id": m["id"],
            "path": mpath,
            "globs": globs,
            "commands": default_cmds,
        })
    # Also map test dirs so editing tests triggers quick test commands
    for tdir in (recon or {}).get("tests", {}).get("dirs", []):
        index_modules.append({
            "id": f"tests-{tdir}",
            "path": tdir,
            "globs": [f"{tdir}/*", f"{tdir}/**/*"],
            "commands": default_cmds,
        })
    index_data = {
        "schema": "qsf/index@1",
        "modules": index_modules,
    }

    # Validate generated artifacts against schemas
    for name, obj, sfile in (
        ("plan", plan, "plan.schema.json"),
        ("universe", universe, "universe.schema.json"),
        ("policy", policy, "policy.schema.json"),
    ):
        issues = validate(obj, load_schema(schemas_dir() / sfile))
        if issues:
            raise ValueError(f"{name} schema validation failed: " + "; ".join(str(i) for i in issues))

    return {
        "plan": plan,
        "universe": universe,
        "policy": policy,
        "index": index_data,
        "profile": profile_copy,
    }
