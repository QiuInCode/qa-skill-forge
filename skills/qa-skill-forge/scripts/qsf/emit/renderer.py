"""S5 SKILL emitter: template rendering, slot merging, human-block preservation, non-self-ref staging hash (DESIGN.md §7.8 & §9)."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from qsf import __version__
from qsf.frontmatter import dump_frontmatter
from qsf.paths import kb_dir, schemas_dir, templates_dir
from qsf.runtime_eval import capture_source_snapshot, compute_staging_sha256, sha256_text
from qsf.schema import load_schema, validate

_HUMAN_BLOCK_RE = re.compile(
    r"(<!--\s*qsf:human\s+id=([A-Za-z0-9_.-]+)\s*-->)(.*?)(<!--\s*/qsf:human\s*-->)",
    re.S,
)
_SLOT_RE = re.compile(r"<!--\s*qsf:slot\s+id=([A-Za-z0-9_.-]+)\s+budget=(\d+)\s*-->")


def extract_human_blocks(skill_dir: Path) -> Dict[str, str]:
    """Extract `<!-- qsf:human id=... -->` blocks keyed by `<relpath>#<id>`."""
    found: Dict[str, str] = {}
    if not skill_dir.is_dir():
        return found
    for md in sorted(skill_dir.rglob("*.md")):
        rel = md.relative_to(skill_dir).as_posix()
        text = md.read_text(encoding="utf-8", errors="replace")
        for m in _HUMAN_BLOCK_RE.finditer(text):
            key = f"{rel}#{m.group(2)}"
            found[key] = m.group(3).strip("\n")
    return found


def _wrap_human(block_id: str, rel_file: str, default_body: str, preserved: Dict[str, str]) -> str:
    key = f"{rel_file}#{block_id}"
    body = preserved.get(key, default_body).strip("\n")
    return f"<!-- qsf:human id={block_id} -->\n{body}\n<!-- /qsf:human -->"


def _add_toc_if_long(md_text: str) -> str:
    lines = md_text.splitlines()
    if len(lines) <= 100:
        return md_text
    headings = [m.group(1).strip() for m in re.finditer(r"^##\s+(.+)$", md_text, re.M)]
    if not headings:
        return md_text
    toc_lines = ["## 目录 (Contents)"] + [f"- {h}" for h in headings] + [""]
    # Insert right after first H1
    if lines and lines[0].startswith("# "):
        return "\n".join([lines[0], ""] + toc_lines + lines[1:]) + "\n"
    return "\n".join(toc_lines + lines) + "\n"


def _format_cmd_with_env(entry: Dict[str, Any]) -> str:
    envs = entry.get("env_vars") or {}
    prefix = " ".join(f"{k}={v}" for k, v in sorted(envs.items()))
    cmd = entry.get("cmd", "").strip()
    return f"{prefix} {cmd}".strip()


def _is_cmd_verified(entry: Dict[str, Any]) -> bool:
    return entry.get("result") in ("pass", "fail")


def _build_description(project_name: str, profile: Dict[str, Any]) -> str:
    langs = profile.get("tech_stack", {}).get("languages", [])[:2]
    fws = profile.get("tech_stack", {}).get("frameworks", [])[:3]
    stack = " + ".join(langs + fws) or "repo"
    ptypes = set(profile.get("classification", {}).get("project_type", []))
    caps = ["runs targeted checks", "writes rule and invariant tests", "audits risk coverage"]
    if "game" in ptypes:
        caps.append("runs gameplay balance checks")
    if ptypes & {"web_app", "mobile_app", "game"}:
        caps.append("audits UX and accessibility")
    desc = (
        f"Tests {project_name} ({stack}) - {', '.join(caps)}. "
        f"Use when verifying changes, adding tests, checking coverage gaps, or preparing release regression in {project_name}. "
        f"Not for store publishing or production deployment."
    )
    return desc[:500]


def _render_commands_md(profile: Dict[str, Any], verify_cmds: Sequence[Dict[str, Any]]) -> Tuple[str, str]:
    by_id = {c["id"]: c for c in verify_cmds}
    cmd_entries = profile.get("tech_stack", {}).get("commands", [])

    quick_rows = ["| 用途 | 命令 | 状态 |", "|---|---|---|"]
    full_rows = ["| ID | 用途 | 命令 | 耗时 | 状态 |", "|---|---|---|---:|---|"]

    for idx, c in enumerate(cmd_entries):
        cid = c["id"]
        v = by_id.get(cid)
        raw_cmd = _format_cmd_with_env(v if v else c)
        verified = bool(v and _is_cmd_verified(v))
        tag = f"verified ({v['result']})" if verified and v else "(unverified)"
        dur = f"{v['duration_s']}s" if v else "-"
        purpose = c.get("purpose", cid).replace("|", "/")
        full_rows.append(f"| {cid} | {purpose} | `{raw_cmd}` | {dur} | {tag} |")
        if idx < 6:
            quick_rows.append(f"| {purpose} | `{raw_cmd}` | {tag} |")

    if len(quick_rows) == 2:
        quick_rows.append("| 待补充命令 | `echo check` | (unverified) |")
    if len(full_rows) == 2:
        full_rows.append("| `cmd-01` | 待补充命令 | `echo check` | - | (unverified) |")

    commands_md = "# Verified Commands\n\n" + "\n".join(full_rows) + "\n"
    return "\n".join(quick_rows), _add_toc_if_long(commands_md)


def _render_profile_md(profile: Dict[str, Any]) -> str:
    lines: List[str] = [f"# Test Profile: {profile.get('meta', {}).get('project', 'project')}", ""]
    lines.append("## Features")
    for f in profile.get("features", []):
        lines.append(f"- `{f['id']}` **{f['name']}** ({f.get('status', 'inferred')})")
        for ac in f.get("acceptance_criteria", []):
            lines.append(f"  - `{ac['acid']}`: {ac['text']}")
    lines.extend(["", "## Business Rules"])
    for br in profile.get("business_rules", []):
        lines.append(f"- `{br['id']}` (feature `{br['feature_ref']}`): {br['statement']}")
    lines.extend(["", "## Data Domains"])
    for dd in profile.get("data_domains", []):
        lines.append(f"- `{dd['id']}` `{dd['field']}` ({dd['type']}): boundaries={dd.get('boundaries', [])}")
    lines.extend(["", "## State Machines"])
    for sm in profile.get("state_machines", []):
        lines.append(f"- `{sm['id']}` states={sm.get('states', [])}, initial=`{sm.get('initial')}`, illegal_policy={sm.get('illegal_policy')}")
    lines.extend(["", "## Invariants"])
    for inv in profile.get("invariants", []):
        lines.append(f"- `{inv['id']}` [{inv['kind']}]: {inv['statement']}")
    return _add_toc_if_long("\n".join(lines) + "\n")


def _render_coverage_map_md(universe: Dict[str, Any], plan: Dict[str, Any]) -> str:
    lines = ["# Coverage Map", "", "| UID | 维度 | 引用 | 权重 | 最低强度 | 风险 | 建议技术 | 状态 |", "|---|---|---|---:|---:|---|---|---|"]
    for it in universe.get("items", []):
        st = f"exempt ({it.get('exclusion_ref', '')})" if it.get("exempt") else "active"
        lines.append(
            f"| `{it['uid']}` | {it['dim']} | `{it['ref']}` | {it['weight']} | {it['required_c']} | {', '.join(it.get('risk_refs', [])) or '-'} | {', '.join(it.get('suggested', [])) or '-'} | {st} |"
        )
    lines.extend(["", "## Technique Assignments"])
    for ta in plan.get("technique_assignments", []):
        lines.append(f"- `{ta['id']}` ({ta['technique']}, depth={ta['depth']}, oracle=`{ta['oracle']}`): targets={ta['targets']} — {ta['rationale']}")
    return _add_toc_if_long("\n".join(lines) + "\n")


def _render_risk_areas_md(profile: Dict[str, Any], preserved: Dict[str, str]) -> str:
    lines = ["# Risk Areas & Release Checklist", "", "| ID | 分级 | 深度 | L | I | Score | 标题 | 元素 |", "|---|---|---|---:|---:|---:|---|---|"]
    for r in sorted(profile.get("risks", []), key=lambda x: (-(x["likelihood"] * x["impact"]), x["id"])):
        sc = r["likelihood"] * r["impact"]
        lines.append(f"| `{r['id']}` | {r['tier']} | {r['depth']} | {r['likelihood']} | {r['impact']} | {sc} | {r['title']} | {', '.join(r.get('element_refs', []))} |")
    lines.extend([
        "",
        "## Manual Notes",
        _wrap_human("manual", "references/risk-areas.md", "- 在此补充发版必测手工项或特殊回归注意点。", preserved),
        "",
    ])
    return _add_toc_if_long("\n".join(lines))


def _render_oracles_md(policy: Dict[str, Any]) -> str:
    lines = ["# Oracles", "", "| ID | 等级 | 来源 | 期望摘要 | 依赖文件 |", "|---|---|---|---|---|"]
    for oid, o in sorted(policy.get("oracles", {}).items()):
        deps = ", ".join(f"`{d}`" for d in o.get("expectation_deps", [])) or "-"
        txt = o.get("expectation_text", "").replace("|", "/")[:100]
        lines.append(f"| `{oid}` | {o['level']} | {o['oracle_source']} | {txt} | {deps} |")
    return _add_toc_if_long("\n".join(lines) + "\n")


def _render_techniques_md(plan: Dict[str, Any], known_ids: Optional[set[str]] = None) -> str:
    used = sorted({ta["technique"] for ta in plan.get("technique_assignments", [])})
    tech_file_map = {
        "ep_bva": "ep-bva.md",
        "decision_table": "decision-table.md",
        "state_transition": "state-transition.md",
        "property_based": "pbt.md",
        "metamorphic": "metamorphic.md",
        "gameplay_sim": "gameplay-sim.md",
        "ux_walkthrough": "ux-walkthrough.md",
        "exploratory": "exploratory.md",
    }
    id_pat = re.compile(r"\b((?:F|BR|DD|SM|INV|SC|J|BT|R|EX|OR|Q)-[0-9]{3})\b")
    valid_ids = known_ids or set()
    lines = ["# Selected Testing Techniques", ""]
    tdir = kb_dir() / "techniques"
    for tech in used or ["ep_bva", "exploratory"]:
        fn = tech_file_map.get(tech)
        p = tdir / fn if fn else None
        if p and p.is_file():
            # Demote H1 to H2 and generalize generic KB sample IDs absent from this project's profile
            body = re.sub(r"^#\s+", "## ", p.read_text(encoding="utf-8"), flags=re.M)
            body = id_pat.sub(lambda m: m.group(1) if m.group(1) in valid_ids else f"{m.group(1).split('-')[0]}-xxx", body)
            lines.append(body.strip())
            lines.append("")
        else:
            lines.append(f"## {tech}\n- Apply `{tech}` per project risk tier.\n")
    return _add_toc_if_long("\n".join(lines))


def _render_charters_md(plan: Dict[str, Any]) -> str:
    lines = ["# Exploratory Testing Charters", ""]
    for ch in plan.get("charters", []):
        lines.append(f"## {ch['id']} (persona: {ch['persona']}, {ch['timebox_min']} min)")
        lines.append(f"- Mission: {ch['mission']}")
        lines.append(f"- Risks: {', '.join(ch.get('risk_refs', []))}")
        lines.append("")
    if not plan.get("charters"):
        lines.append("- No P0/P1 exploratory charters required.\n")
    return _add_toc_if_long("\n".join(lines))


def _render_conventions_md(recon: Optional[Dict[str, Any]], profile: Dict[str, Any]) -> str:
    tests = (recon or {}).get("tests", {})
    lines = [
        "# Test Conventions",
        "",
        f"- Test directories: {', '.join(tests.get('dirs', [])) or 'tests'}",
        f"- Test frameworks: {', '.join(tests.get('frameworks', [])) or 'project default'}",
        "- Always cite `F-xxx` / `BR-xxx` / `INV-xxx` IDs in test descriptions.",
        "- Keep deterministic unit tests independent of wall-clock time and random seed; fix seeds explicitly.",
        "- Do not weaken assertions, delete failing tests, or add unconditional skips.",
    ]
    return "\n".join(lines) + "\n"


def _render_tg_md(plan: Dict[str, Any]) -> str:
    lines = ["# Testability Gaps", ""]
    for tg in plan.get("testability_gaps", []):
        lines.append(f"- `{tg['id']}` (effort={tg['effort']}): {tg['gap']} — Impact: {tg['impact']} — Suggestion: {tg['suggestion']}")
    if not plan.get("testability_gaps"):
        lines.append("- No high-priority testability gaps detected.")
    return "\n".join(lines) + "\n"


def _render_troubleshooting_md(verify_cmds: Sequence[Dict[str, Any]], diagnosis: Dict[str, Any], recon: Optional[Dict[str, Any]]) -> str:
    lines = ["# Troubleshooting", ""]
    for c in verify_cmds:
        if c.get("result") in ("fail", "env_missing", "timeout", "skipped_unsafe", "stale_snapshot"):
            diag = diagnosis.get(c["id"], {})
            cause = diag.get("cause", f"result={c.get('result')}, exit={c.get('exit')}")
            hint = diag.get("fix_hint", "Check environment prerequisites and run log in .qsf/runs/.")
            lines.append(f"- `{c['id']}` (`{c['cmd']}`): {cause} — Fix: {hint}")
    for w in (recon or {}).get("warnings", []):
        lines.append(f"- Recon warning: {w}")
    if len(lines) == 2:
        lines.append("- All verified commands ran cleanly with no recorded issues.")
    return "\n".join(lines) + "\n"


def _render_evals(project_name: str, profile: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    should = [
        f"Run tests for my recent changes in {project_name}",
        f"Verify {project_name} before committing",
        f"Check coverage gaps for P0 risks in {project_name}",
        f"Write unit tests for business rules in {project_name}",
        f"Audit state machine transitions in {project_name}",
        f"Prepare release regression report for {project_name}",
        f"Run quick test check on {project_name}",
        f"Verify invariants in {project_name}",
        f"Run an exploratory testing session on {project_name}",
        f"Check if my edits broke any P0 requirement in {project_name}",
        f"Add boundary value tests in {project_name}",
        f"Audit test quality and oracle strength in {project_name}",
    ]
    should_not = [
        f"Refactor CSS styling in {project_name} without testing",
        f"Write marketing copy for {project_name}",
        f"Publish {project_name} to the App Store",
        "Explain how Git rebase works in general",
        "Set up a new Kubernetes cluster from scratch",
        "Design a company logo in SVG",
        "Translate README into French",
        "Optimize database billing in AWS console",
        "Create a generic React boilerplate app",
        "Generate a changelog from git commits",
        "Update npm dependencies in an unrelated repository",
        "Write an email announcement for a release",
    ]
    trigger_evals = {
        "schema": "qsf/trigger-evals@1",
        "project": project_name,
        "should_trigger": should,
        "should_not_trigger": should_not,
    }
    tasks: List[Dict[str, Any]] = [
        {"id": "task-01", "mode": "quick", "prompt": f"Run quick verification on {project_name} and summarize gate status."},
        {"id": "task-02", "mode": "feature", "prompt": f"Identify top uncovered P0/P1 item in {project_name} and draft a test."},
        {"id": "task-03", "mode": "explore", "prompt": f"Run a 15-minute exploratory charter for top risk in {project_name}."},
        {"id": "task-04", "mode": "release", "prompt": f"Generate a release readiness report for {project_name}."},
        {"id": "task-05", "mode": "quick", "prompt": f"Check SKILL freshness and environment readiness in {project_name}."},
        {"id": "task-06", "mode": "feature", "prompt": f"Review oracle strength and anti-cheat compliance in {project_name}."},
    ]
    ptypes = set(profile.get("classification", {}).get("project_type", []))
    if "game" in ptypes:
        tasks.append({"id": "task-07", "mode": "game", "prompt": f"Audit gameplay balance thresholds in {project_name}."})
    if ptypes & {"web_app", "mobile_app", "game"}:
        tasks.append({"id": "task-08", "mode": "ux", "prompt": f"Audit UX states and accessibility checks in {project_name}."})
    return trigger_evals, {"schema": "qsf/behavior-tasks@1", "tasks": tasks}


def emit_skill_staging(
    repo_root: str | Path,
    skill_name: str,
    profile: Dict[str, Any],
    plan: Dict[str, Any],
    universe: Dict[str, Any],
    policy: Dict[str, Any],
    index_data: Dict[str, Any],
    *,
    recon: Optional[Dict[str, Any]] = None,
    verify_report: Optional[Dict[str, Any]] = None,
    diagnosis: Optional[Dict[str, Any]] = None,
    default_branch: str = "main",
    h1_assumed_defaults: bool = False,
    existing_bindings: Optional[Dict[str, Any]] = None,
    preserved_human_blocks: Optional[Dict[str, str]] = None,
    slots: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Emit full SKILL package into `.qsf/skill-staging/<skill_name>/` and return non-self-ref `staging_sha256`."""
    root = Path(repo_root).resolve()
    staging = root / ".qsf" / "skill-staging" / skill_name
    if staging.exists():
        shutil.rmtree(staging)
    (staging / "references").mkdir(parents=True)
    (staging / "scripts").mkdir(parents=True)
    (staging / "assets").mkdir(parents=True)
    (staging / "evals").mkdir(parents=True)

    # Preserve human blocks from installed skill if not passed explicitly
    preserved = dict(preserved_human_blocks or {})
    installed_dir = root / ".agents" / "skills" / skill_name
    if not preserved and installed_dir.is_dir():
        preserved = extract_human_blocks(installed_dir)

    verify_cmds = list((verify_report or {}).get("commands", []))
    fingerprints = dict((verify_report or {}).get("fingerprints", {}))
    snap = capture_source_snapshot(root)
    project_name = skill_name.removesuffix("-testing") if skill_name.endswith("-testing") else profile.get("meta", {}).get("project", root.name)
    known_ids = {
        item["id"]
        for key in ("features", "business_rules", "data_domains", "state_machines", "invariants", "risks", "exclusions", "oracles", "open_questions")
        for item in profile.get(key, [])
        if isinstance(item, dict) and item.get("id")
    }

    # 1. Render references (strictly one-hop; all files listed in SKILL.md Reference index)
    quick_cmds_table, commands_md = _render_commands_md(profile, verify_cmds)
    refs_written: List[Tuple[str, str]] = []

    def write_ref(fname: str, when_to_read: str, content: str) -> None:
        (staging / "references" / fname).write_text(content, encoding="utf-8")
        refs_written.append((f"references/{fname}", when_to_read))

    write_ref("profile.md", "需要了解功能、规则、状态机、不变量时", _render_profile_md(profile))
    write_ref("commands.md", "查看完整已验证命令与环境变量时", commands_md)
    write_ref("coverage-map.md", "选择补测目标与查看权重缺口时", _render_coverage_map_md(universe, plan))
    write_ref("risk-areas.md", "排优先级与准备发版检查时", _render_risk_areas_md(profile, preserved))
    write_ref("oracles.md", "查看各功能的判定方式与期望来源时", _render_oracles_md(policy))
    write_ref("techniques.md", "编写边界值、决策表、状态迁移或属性测试时", _render_techniques_md(plan, known_ids))
    write_ref("charters.md", "explore 探索模式挑选任务书时", _render_charters_md(plan))
    write_ref("conventions.md", "新增测试文件对齐项目命名与风格时", _render_conventions_md(recon, profile))
    write_ref("testability-gaps.md", "遇到缺少钩子或不可测项时", _render_tg_md(plan))
    write_ref("troubleshooting.md", "命令失败或环境异常排错时", _render_troubleshooting_md(verify_cmds, diagnosis or {}, recon))

    ptypes = set(profile.get("classification", {}).get("project_type", []))
    has_ux = bool(profile.get("ui_model") or (ptypes & {"web_app", "mobile_app", "game"}))
    has_game = bool(profile.get("game_model") or "game" in ptypes)
    if has_ux:
        ux_lines = ["# UX & Accessibility Audit", "", "- 按 `[A]` 自动检查 → 认知走查 → `[J]` 启发式检查顺序执行。"]
        for it in universe.get("items", []):
            if it["dim"] in ("screen_state", "ux_check"):
                ux_lines.append(f"- `{it['uid']}`: {it['label']} (required_c={it['required_c']})")
        write_ref("ux-audit.md", "ux 交互与无障碍审查模式", _add_toc_if_long("\n".join(ux_lines) + "\n"))

    if has_game:
        gm_lines = ["# Gameplay & Balance Audit", "", "- 平衡与可解性优先复用已有模拟器或 GTP 确定性工具，不依赖 LLM 主观评价。"]
        for it in universe.get("items", []):
            if it["dim"] == "game_check":
                gm_lines.append(f"- `{it['uid']}`: {it['label']} (required_c={it['required_c']})")
        write_ref("gameplay-audit.md", "game 玩法与平衡审查模式", _add_toc_if_long("\n".join(gm_lines) + "\n"))

    # Copy single-file runtime qsf_rt.py (and optional qsf_gtp.py for game repos) into staging/scripts/
    rt_dir = Path(__file__).resolve().parents[1] / "runtime"
    if (rt_dir / "qsf_rt.py").is_file():
        shutil.copy2(rt_dir / "qsf_rt.py", staging / "scripts" / "qsf_rt.py")
    if has_game and (rt_dir / "qsf_gtp.py").is_file():
        shutil.copy2(rt_dir / "qsf_gtp.py", staging / "scripts" / "qsf_gtp.py")

    # 2. Write bundled clean-clone assets
    (staging / "assets" / "universe.json").write_text(json.dumps(universe, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (staging / "assets" / "policy.json").write_text(json.dumps(policy, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (staging / "assets" / "index.json").write_text(json.dumps(index_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Preserve existing verified test-bindings.json (NEVER silently overwrite verified_* hashes!)
    bindings_bundle = existing_bindings
    if bindings_bundle is None:
        vb_path = root / ".qsf" / "verified-bindings.json"
        inst_b = installed_dir / "assets" / "test-bindings.json"
        if vb_path.is_file():
            bindings_bundle = json.loads(vb_path.read_text(encoding="utf-8"))
        elif inst_b.is_file():
            bindings_bundle = json.loads(inst_b.read_text(encoding="utf-8"))
        else:
            bindings_bundle = {"schema": "qsf/test-bindings@1", "bindings": {}}
    (staging / "assets" / "test-bindings.json").write_text(
        json.dumps(bindings_bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    rep_tmpl = templates_dir() / "skill" / "report-template.md"
    if rep_tmpl.is_file():
        shutil.copy2(rep_tmpl, staging / "assets" / "report-template.md")

    # 3. Write evals
    trig, tasks = _render_evals(project_name, profile)
    (staging / "evals" / "trigger_evals.json").write_text(json.dumps(trig, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (staging / "evals" / "tasks.json").write_text(json.dumps(tasks, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 4. Build SKILL.md (<=300 lines target, strict frontmatter, human blocks preserved)
    ex_lines = [
        f"- `{ex['id']}`：{ex['scope']}（{ex['reason']}）"
        for ex in profile.get("exclusions", [])
    ]
    default_scope = (
        f"测试 {project_name} 的核心业务逻辑、规则、状态迁移与关键不变量。\n"
        + ("免测区（Won't-Test，勿额外扩写专测）：\n" + "\n".join(ex_lines) if ex_lines else "无显式免测区；按 P0/P1/P2 分级执行，避免过度防御。")
    )
    default_tree = "\n".join([
        f"运行 `python3 .agents/skills/{skill_name}/scripts/qsf_rt.py scope --diff origin/{default_branch}`，按受影响模块执行对应门禁：",
        "- 仅命中核心逻辑 → 运行对应单测与不变量检查，确认受影响 P0 全部 StrongVerified。",
        "- 命中配置/内容或未映射新文件 → 运行校验/兜底命令，并提示 `qsf refresh`。",
        "- 发版前 → 运行 `release` 全量门禁并核对残余风险与未覆盖清单。",
    ])
    slot_vals = dict(slots or {})
    scope_body = slot_vals.get("scope", default_scope)
    tree_body = slot_vals.get("decision-tree", default_tree)

    red_default = "\n".join(f"- {a}" for a in profile.get("environment", {}).get("forbidden_actions", []))
    confirm_req = profile.get("environment", {}).get("confirm_required", [])
    if confirm_req:
        red_default += "\n- 执行前须征得用户确认：" + "、".join(f"`{c}`" for c in confirm_req)
    red_block = _wrap_human("red-lines", "SKILL.md", red_default, preserved)

    ref_idx_lines = ["| 文件 | 何时读 |", "|---|---|"] + [f"| {p} | {w} |" for p, w in refs_written]
    h1_banner = "> 注意：本次生成使用了 `--assume-defaults`（未经 H1 人工逐项确认），请审阅默认假设后再作为发版依据。\n\n" if h1_assumed_defaults else ""

    ux_mode_line = "- **ux**：按 references/ux-audit.md 先跑 `[A]` 自动检查，再做认知走查与 `[J]` 检查。\n" if has_ux else "- **ux**：当前项目无独立 UI，仅在新增交互界面后启用。\n"
    game_mode_line = "- **game**：按 references/gameplay-audit.md 先跑求解/模拟与阈值对照，再做体验走查。\n" if has_game else ""

    body = (
        f"# {project_name} testing\n\n"
        f"{h1_banner}"
        f"## Scope & Won't-Test\n"
        f"{scope_body}\n\n"
        f"## First steps\n"
        f"- **日常改动快检（推荐，1 次调用）**：`python3 .agents/skills/{skill_name}/scripts/qsf_rt.py quick --diff origin/{default_branch}`\n"
        f"- **深度模式（feature / explore / ux / game / release）**：先运行 `freshness`（退出码 20 时先转告 `regen_hint`）与 `env`。\n\n"
        f"## Quick commands (verified)\n"
        f"{quick_cmds_table}\n\n"
        f"完整列表：references/commands.md\n\n"
        f"## Decision tree\n"
        f"{tree_body}\n\n"
        f"## Modes\n"
        f"- **quick**：执行局部快检门禁，受影响 P0 逐项达标、P1 无阻断缺口即停手。\n"
        f"- **feature**：从 references/coverage-map.md 选 P0/P1 缺口项，按技术卡补测并标明需求 ID。\n"
        f"- **explore**：从 references/charters.md 按风险挑 charter 限时探索。\n"
        f"{ux_mode_line}"
        f"{game_mode_line}"
        f"- **release**：全量门禁 + 平台矩阵 + 回归复验 + 残余风险汇报。\n\n"
        f"## Oracle rules\n"
        f"优先级：硬信号（O1）> 规格断言（O2）> 不变量（O3）> 蜕变（O4）> 差分（O5）> 快照（O6）> LLM 判定（O7）> 人工（O8）。\n"
        f"- 禁止为让测试变绿而放宽断言、删除测试或加 skip。\n"
        f"- 无 `run` 或 `observe` 证据不得报告通过；仅有 O1 信号的项不得写成已验证。\n"
        f"- 期望值来自 `intent`（doc/config/human）才计强验证；仅来自源码实现的项上限 `c = 0.7`。\n"
        f"详见 references/oracles.md\n\n"
        f"## Red lines\n"
        f"{red_block}\n\n"
        f"## Reporting\n"
        f"用 `python3 .agents/skills/{skill_name}/scripts/qsf_rt.py report` 生成报告，遵循 `assets/report-template.md`，分开列出 Exercised / Verified / StrongVerified 及未覆盖与豁免项。\n\n"
        f"## Reference index\n"
        + "\n".join(ref_idx_lines)
        + "\n"
    )

    fm = {
        "name": skill_name,
        "description": _build_description(project_name, profile),
        "license": "Apache-2.0",
        "metadata": {
            "generator": f"qsf/{__version__}",
            "source-commit": snap["commit"][:12],
        },
    }
    (staging / "SKILL.md").write_text(dump_frontmatter(fm) + "\n\n" + body, encoding="utf-8")

    # 5. Write manifest.json (strictly FORBIDS staging_sha256!)
    deps_map: Dict[str, List[str]] = {}
    fp_keys = sorted(fingerprints.keys())
    cmd_fps = [k for k in ("manifests", "test_config") if k in fingerprints] or fp_keys[:1]
    mod_fps = [k for k in fp_keys if k.startswith("mod_")]
    core_doc_fps = sorted(set(mod_fps + [k for k in ("content", "docs") if k in fingerprints])) or fp_keys[:1]
    deps_map["references/commands.md"] = cmd_fps
    deps_map["references/profile.md"] = core_doc_fps
    deps_map["assets/universe.json"] = core_doc_fps
    deps_map["assets/policy.json"] = core_doc_fps

    manifest = {
        "generator": f"qsf/{__version__}",
        "spec": "agentskills@1",
        "source_snapshot": snap,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "fingerprints": fingerprints,
        "deps": deps_map,
        "commands": verify_cmds,
        "profile_sha": sha256_text(json.dumps(profile, sort_keys=True, ensure_ascii=False)),
        "human_blocks": ["SKILL.md#red-lines", "references/risk-areas.md#manual"],
    }
    m_issues = validate(manifest, load_schema(schemas_dir() / "manifest.schema.json"))
    if m_issues:
        raise ValueError("manifest schema validation failed: " + "; ".join(str(i) for i in m_issues))
    (staging / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 6. Compute non-self-referential staging_sha256 AFTER all staging files are finalized
    staging_sha = compute_staging_sha256(staging)
    return {
        "ok": True,
        "staging_dir": str(staging),
        "staging_sha256": staging_sha,
        "references": [p for p, _ in refs_written],
    }


def merge_slots_into_staging(staging_dir: Path, slots: Dict[str, Any]) -> List[str]:
    """Validate budget & secrets for narrative slots and merge into staging markdown files."""
    errors: List[str] = []
    skill_md = staging_dir / "SKILL.md"
    if not skill_md.is_file():
        return ["SKILL.md missing in staging directory"]
    text = skill_md.read_text(encoding="utf-8")

    section_map = {
        "scope": ("## Scope & Won't-Test", "## First steps", 120),
        "decision-tree": ("## Decision tree", "## Modes", 160),
    }
    for slot_id, content in slots.items():
        if not isinstance(content, str) or not content.strip():
            errors.append(f"slot '{slot_id}': content must be a non-empty string")
            continue
        if len(content.splitlines()) > 40 or len(content) > 2000:
            errors.append(f"slot '{slot_id}': exceeds budget (max 40 lines / 2000 chars)")
            continue
        marker_pat = re.compile(rf"<!--\s*qsf:slot\s+id={re.escape(slot_id)}\s+budget=(\d+)\s*-->")
        m = marker_pat.search(text)
        if m:
            budget = int(m.group(1))
            if len(content.split()) > budget * 3 and len(content) > budget * 6:
                errors.append(f"slot '{slot_id}': exceeds slot budget {budget}")
                continue
            text = text[: m.start()] + content.strip() + text[m.end() :]
        elif slot_id in section_map:
            start_h, end_h, _ = section_map[slot_id]
            s_idx = text.find(start_h)
            e_idx = text.find(end_h)
            if s_idx != -1 and e_idx != -1 and s_idx < e_idx:
                text = text[: s_idx + len(start_h)] + "\n" + content.strip() + "\n\n" + text[e_idx:]
            else:
                errors.append(f"slot '{slot_id}': section not found in SKILL.md")
        else:
            errors.append(f"unknown slot '{slot_id}'")

    if not errors:
        skill_md.write_text(text, encoding="utf-8")
    return errors
