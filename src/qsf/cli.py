"""qa-skill-forge full CLI implementing DESIGN.md §18 (stdlib only)."""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path
from typing import Any, Dict, Optional

from qsf import __version__
from qsf.conductor import (
    check_stage_preconditions,
    compute_plan_inputs_sha,
    compute_plan_outputs_sha,
    compute_spec_deps_sha,
    get_status,
    init_workspace,
    invalidate_downstream_state,
    load_config,
    load_state,
    next_task,
    run_stage_recon,
    save_state,
    submit_artifact,
)
from qsf.emit import emit_skill_staging, install_skill
from qsf.evals import run_bench, run_stage_eval
from qsf.lint import lint_skill, slugify_skill_name
from qsf.paths import kb_dir, schemas_dir
from qsf.plan import build_plan_bundle
from qsf.refresh import check_freshness, run_refresh
from qsf.schema import load_schema, validate
from qsf.verify import run_verify


def _emit_output(payload: Dict[str, Any], as_json: bool, summary: str) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(summary)


def _cmd_init(args: argparse.Namespace) -> int:
    mirrors = [m.strip() for m in args.mirror.split(",") if m.strip()] if args.mirror != "none" else []
    res = init_workspace(
        args.path,
        name=args.name,
        isolate=args.isolate,
        trust=args.trust,
        mirrors=mirrors,
        commit_ledger=args.commit_ledger,
    )
    _emit_output(res, args.json, f"qsf init OK: skill={res['skill_name']} stage={res['stage']} warnings={len(res['warnings'])}")
    return 0


def _cmd_next(args: argparse.Namespace) -> int:
    task = next_task(args.path)
    _emit_output(task, args.json, f"[{task['kind']}] stage={task['stage']} part={task.get('part', '-')} -> {task.get('cmd') or task.get('instructions')}")
    return 3 if task.get("kind") == "human_wait" else 0


def _cmd_submit(args: argparse.Namespace) -> int:
    res = submit_artifact(
        args.path,
        args.target,
        args.file,
        append=args.append,
        assume_defaults=args.assume_defaults,
    )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        if res.get("ok"):
            print(f"qsf submit {args.target}: OK (stage={res.get('stage', '-')})")
        else:
            print(f"qsf submit {args.target}: FAIL (exit={res.get('exit_code')})")
            for e in res.get("errors", []):
                print(f"  - {e}")
    return int(res.get("exit_code", 0 if res.get("ok") else 2))


def _fail_preconditions(stage: str, errors: list[str], as_json: bool) -> int:
    payload = {"ok": False, "exit_code": 1, "stage": stage, "errors": errors}
    _emit_output(payload, as_json, f"qsf {stage} BLOCKED (exit=1): {'; '.join(errors)}")
    return 1


def _cmd_recon(args: argparse.Namespace) -> int:
    ok, errs = check_stage_preconditions(args.path, "recon", force=getattr(args, "force", False))
    if not ok:
        return _fail_preconditions("recon", errs, args.json)
    res = run_stage_recon(args.path)
    _emit_output(res, args.json, f"qsf recon OK: digest={res['digest_lines']} lines, stage={res['stage']}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    ok, errs = check_stage_preconditions(args.path, "verify", force=getattr(args, "force", False))
    if not ok:
        return _fail_preconditions("verify", errs, args.json)
    root = Path(args.path).resolve()
    state = load_state(root)
    cfg = load_config(root)
    profile = json.loads((root / ".qsf" / "profile.json").read_text(encoding="utf-8"))
    recon = json.loads((root / ".qsf" / "recon.json").read_text(encoding="utf-8"))
    prev_verify_path = root / ".qsf" / "verify.json"
    prev_cmds = json.loads(prev_verify_path.read_text(encoding="utf-8")).get("commands", []) if prev_verify_path.is_file() else None
    stale_ids = state.get("stale_cmd_ids") or None

    authorize = args.authorize or (cfg.get("trust") == "safe")
    res = run_verify(
        root,
        profile,
        recon,
        isolate=cfg.get("isolate", "auto"),
        authorize=authorize,
        allow_side_effect=(args.allow == "side_effect"),
        timeout_s=args.timeout or int(cfg.get("command_timeout_s", 600)),
        only_cmd_ids=stale_ids,
        previous_commands=prev_cmds,
    )
    if res["exit_code"] == 0:
        state["stage"] = "h1"
        state["h1_completed"] = False
        state["stale_cmd_ids"] = []
        state["verify_spec_deps_sha"] = compute_spec_deps_sha(root, profile)
        state["h1_spec_deps_sha"] = None
        invalidate_downstream_state(state, invalidate_plan=True)
        save_state(root, state)
    _emit_output(
        res,
        args.json,
        f"qsf verify: {res['status']} (exit={res['exit_code']}, commands={len(res.get('commands', []))})",
    )
    return int(res["exit_code"])


def _cmd_plan(args: argparse.Namespace) -> int:
    ok, errs = check_stage_preconditions(args.path, "plan", force=getattr(args, "force", False))
    if not ok:
        return _fail_preconditions("plan", errs, args.json)
    root = Path(args.path).resolve()
    state = load_state(root)
    qdir = root / ".qsf"
    profile = json.loads((qdir / "profile.json").read_text(encoding="utf-8"))
    recon = json.loads((qdir / "recon.json").read_text(encoding="utf-8")) if (qdir / "recon.json").is_file() else None
    vrep = json.loads((qdir / "verify.json").read_text(encoding="utf-8"))

    bundle = build_plan_bundle(root, profile, recon=recon, verify_report=vrep)
    (qdir / "plan.json").write_text(json.dumps(bundle["plan"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (qdir / "universe.json").write_text(json.dumps(bundle["universe"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (qdir / "policy.json").write_text(json.dumps(bundle["policy"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (qdir / "index.json").write_text(json.dumps(bundle["index"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (qdir / "profile.json").write_text(json.dumps(bundle["profile"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    state["plan_inputs_sha"] = compute_plan_inputs_sha(root)
    state["plan_outputs_sha"] = compute_plan_outputs_sha(root)
    invalidate_downstream_state(state, invalidate_plan=False)
    state["stage"] = "emit"
    save_state(root, state)
    out = {
        "ok": True,
        "items": len(bundle["universe"]["items"]),
        "technique_assignments": len(bundle["plan"]["technique_assignments"]),
        "charters": len(bundle["plan"]["charters"]),
        "testability_gaps": len(bundle["plan"]["testability_gaps"]),
        "stage": state["stage"],
    }
    _emit_output(out, args.json, f"qsf plan OK: items={out['items']} TA={out['technique_assignments']} charters={out['charters']} TG={out['testability_gaps']}")
    return 0


def _cmd_emit(args: argparse.Namespace) -> int:
    ok, errs = check_stage_preconditions(args.path, "emit", force=getattr(args, "force", False))
    if not ok:
        return _fail_preconditions("emit", errs, args.json)
    root = Path(args.path).resolve()
    state = load_state(root)
    cfg = load_config(root)
    qdir = root / ".qsf"

    profile = json.loads((qdir / "profile.json").read_text(encoding="utf-8"))
    plan = json.loads((qdir / "plan.json").read_text(encoding="utf-8"))
    universe = json.loads((qdir / "universe.json").read_text(encoding="utf-8"))
    policy = json.loads((qdir / "policy.json").read_text(encoding="utf-8"))
    index_data = json.loads((qdir / "index.json").read_text(encoding="utf-8"))
    recon = json.loads((qdir / "recon.json").read_text(encoding="utf-8")) if (qdir / "recon.json").is_file() else None
    vrep = json.loads((qdir / "verify.json").read_text(encoding="utf-8"))
    diag = json.loads((qdir / "verify-diagnosis.json").read_text(encoding="utf-8")) if (qdir / "verify-diagnosis.json").is_file() else {}
    preserved_hb = json.loads((qdir / "preserved-human-blocks.json").read_text(encoding="utf-8")) if (qdir / "preserved-human-blocks.json").is_file() else None

    res = emit_skill_staging(
        root,
        state["skill_name"],
        profile,
        plan,
        universe,
        policy,
        index_data,
        recon=recon,
        verify_report=vrep,
        diagnosis=diag,
        default_branch=cfg.get("default_branch", "main"),
        h1_assumed_defaults=bool(state.get("h1_assumed_defaults", False)),
        preserved_human_blocks=preserved_hb,
    )
    # Persist non-self-referential staging_sha256 & plan provenance in state.json; invalidate prior H2
    state["emit_plan_sha"] = compute_plan_outputs_sha(root)
    state["staging_sha256"] = res["staging_sha256"]
    state["h2_approval"] = None
    state["lint_state"] = None
    state["stage"] = "eval"
    save_state(root, state)

    _emit_output(res, args.json, f"qsf emit OK: staging={res['staging_dir']} sha={res['staging_sha256'][:20]}...")
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    ok, errs = check_stage_preconditions(args.path, "eval", force=getattr(args, "force", False))
    if not ok:
        return _fail_preconditions("eval", errs, args.json)
    res = run_stage_eval(
        args.path,
        run_trigger=args.trigger,
        run_behavior=args.behavior,
        agent_name=args.agent,
    )
    _emit_output(
        res,
        args.json,
        f"qsf eval: {'PASS' if res['ok'] else 'FAIL'} (errors={res.get('lint', {}).get('errors', '?')}, next={res.get('next_stage')})",
    )
    return int(res["exit_code"])


def _cmd_install(args: argparse.Namespace) -> int:
    ok, errs = check_stage_preconditions(args.path, "install", force=getattr(args, "force", False))
    if not ok:
        return _fail_preconditions("install", errs, args.json)
    cfg = load_config(Path(args.path).resolve())
    if args.mirror is not None:
        mirrors = [m.strip() for m in args.mirror.split(",") if m.strip()] if args.mirror != "none" else []
    else:
        mirrors = list(cfg.get("mirrors", ["claude"]))
    res = install_skill(args.path, mirrors=mirrors, copy_mirrors=args.copy, yes=args.yes)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        if res["ok"]:
            print(f"qsf install OK: {res['canonical']} mirrors={res['mirrors']}")
        else:
            print(f"qsf install BLOCKED (exit={res['exit_code']}): {'; '.join(res.get('errors', []))}")
    return int(res["exit_code"])


def _cmd_refresh(args: argparse.Namespace) -> int:
    if args.check:
        res = check_freshness(args.path, args.skill_dir)
        _emit_output(res, args.json, f"qsf refresh --check: {res['status']} (exit={res['exit_code']}) drifted={res['drifted_groups']}")
        return int(res["exit_code"])
    res = run_refresh(args.path, args.skill_dir)
    _emit_output(res, args.json, f"qsf refresh: mode={res.get('mode')} stage={res.get('stage')} stale_parts={res.get('stale_parts', [])}")
    return int(res.get("exit_code", 0))


def _cmd_run_stage(args: argparse.Namespace) -> int:
    dispatch = {
        "recon": _cmd_recon,
        "verify": _cmd_verify,
        "plan": _cmd_plan,
        "emit": _cmd_emit,
        "eval": _cmd_eval,
        "install": _cmd_install,
    }
    fn = dispatch.get(args.stage)
    if fn is None:
        print(f"unsupported CLI stage: {args.stage}", file=sys.stderr)
        return 1
    # Supply defaults expected by stage handlers
    for k, v in (("authorize", False), ("allow", None), ("timeout", None), ("trigger", False), ("behavior", False), ("agent", None), ("mirror", None), ("copy", False), ("yes", False)):
        if not hasattr(args, k):
            setattr(args, k, v)
    return fn(args)


def _cmd_status(args: argparse.Namespace) -> int:
    st = get_status(args.path)
    _emit_output(st, args.json, f"qsf status: skill={st['skill_name']} stage={st['stage']} h2_approved={st['h2_approved']}")
    return 0


def _cmd_lint(args: argparse.Namespace) -> int:
    report = lint_skill(
        args.skill_dir,
        spec_only=args.spec_only,
        repo_root=args.repo_root,
        profile_path=args.profile,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        status = "PASS" if report.ok else "FAIL"
        print(f"qsf lint [{status}] {report.skill_dir} (errors={report.error_count}, warnings={report.warn_count})")
        for issue in report.issues:
            print(f"  [{issue.severity.upper()}] {issue.rule} ({issue.file}): {issue.message}")
    return 0 if report.ok else 2


def _cmd_validate(args: argparse.Namespace) -> int:
    schema = load_schema(args.schema)
    with open(args.json_file, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    issues = validate(data, schema)
    if args.json:
        print(
            json.dumps(
                {
                    "ok": len(issues) == 0,
                    "schema": args.schema,
                    "file": args.json_file,
                    "issues": [{"path": i.path, "message": i.message} for i in issues],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        if not issues:
            print(f"OK: {args.json_file} conforms to {args.schema}")
        else:
            print(f"FAIL: {len(issues)} validation issue(s) in {args.json_file}:")
            for issue in issues:
                print(f"  - {issue}")
    return 0 if not issues else 2


def _cmd_bench(args: argparse.Namespace) -> int:
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    res = run_bench(
        Path(args.bench_dir).resolve(),
        Path(args.base_repo).resolve(),
        arms=arms,
        agent_names=agents,
        split=args.split,
        repeat=args.repeat,
        frozen_skill_dir=Path(args.frozen_skill).resolve() if args.frozen_skill else None,
        suite_cmd=getattr(args, "suite_cmd", None),
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return int(res.get("exit_code", 0 if res.get("ok", True) else 2))


def _cmd_doctor(args: argparse.Namespace) -> int:
    sdir = schemas_dir()
    kdir = kb_dir()
    errors: list[str] = []
    checked_schemas = 0
    checked_tomls = 0

    if sdir.is_dir():
        for sf in sorted(sdir.glob("*.schema.json")):
            try:
                load_schema(sf)
                checked_schemas += 1
            except Exception as exc:
                errors.append(f"schema {sf.name}: {exc}")
    else:
        errors.append(f"missing schemas directory: {sdir}")

    if kdir.is_dir():
        for tf in sorted(kdir.rglob("*.toml")):
            try:
                tomllib.loads(tf.read_text(encoding="utf-8"))
                checked_tomls += 1
            except Exception as exc:
                errors.append(f"toml {tf.relative_to(kdir)}: {exc}")
    else:
        errors.append(f"missing kb directory: {kdir}")

    payload = {
        "qsf_version": __version__,
        "python": sys.version.split()[0],
        "schemas_ok": checked_schemas,
        "kb_tomls_ok": checked_tomls,
        "ok": len(errors) == 0,
        "errors": errors,
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(
            f"qsf doctor v{__version__} (Python {payload['python']}): "
            f"{checked_schemas} schemas, {checked_tomls} KB TOMLs -> {'OK' if payload['ok'] else 'FAIL'}"
        )
        for err in errors:
            print(f"  ERROR: {err}")
    return 0 if payload["ok"] else 1


def _cmd_slug(args: argparse.Namespace) -> int:
    print(slugify_skill_name(args.name))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="qsf", description="qa-skill-forge CLI (DESIGN.md §18)")
    p.add_argument("--version", action="version", version=f"qsf {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="S0: Initialize .qsf/ in target git repository")
    p_init.add_argument("path", nargs="?", default=".", help="Target repository path")
    p_init.add_argument("--name", default=None, help="Override generated skill name")
    p_init.add_argument("--isolate", choices=["auto", "worktree", "none"], default="auto")
    p_init.add_argument("--trust", choices=["prompt", "safe"], default="prompt")
    p_init.add_argument("--mirror", default="claude", help="Comma-separated mirrors (claude,github,opencode or none)")
    p_init.add_argument("--commit-ledger", action="store_true")
    p_init.add_argument("--json", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    p_next = sub.add_parser("next", help="Return next conductor task")
    p_next.add_argument("--path", default=".")
    p_next.add_argument("--json", action="store_true")
    p_next.set_defaults(func=_cmd_next)

    p_sub = sub.add_parser("submit", help="Submit Agent/human stage artifact")
    p_sub.add_argument("target", help="Stage target (e.g. model:core_scope, h1, plan:overrides, emit:slots, bindings:verify, h2)")
    p_sub.add_argument("file", help="Path to JSON payload file")
    p_sub.add_argument("--path", default=".")
    p_sub.add_argument("--append", action="store_true")
    p_sub.add_argument("--assume-defaults", action="store_true")
    p_sub.add_argument("--json", action="store_true")
    p_sub.set_defaults(func=_cmd_submit)

    p_run = sub.add_parser("run", help="Run a specific CLI stage")
    p_run.add_argument("stage", choices=["recon", "verify", "plan", "emit", "eval", "install"])
    p_run.add_argument("--path", default=".")
    p_run.add_argument("--force", action="store_true")
    p_run.add_argument("--json", action="store_true")
    p_run.set_defaults(func=_cmd_run_stage)

    p_rec = sub.add_parser("recon", help="S1: Run static repository recon")
    p_rec.add_argument("--path", default=".")
    p_rec.add_argument("--json", action="store_true")
    p_rec.set_defaults(func=_cmd_recon)

    p_ver = sub.add_parser("verify", help="S3: Verify candidate commands with host trust & isolation")
    p_ver.add_argument("--path", default=".")
    p_ver.add_argument("--authorize", action="store_true", help="Grant host-side trust for analyzed commands")
    p_ver.add_argument("--allow", choices=["side_effect"], default=None)
    p_ver.add_argument("--timeout", type=int, default=None)
    p_ver.add_argument("--json", action="store_true")
    p_ver.set_defaults(func=_cmd_verify)

    p_pl = sub.add_parser("plan", help="S4: Evaluate KB rules and build universe/policy/plan")
    p_pl.add_argument("--path", default=".")
    p_pl.add_argument("--json", action="store_true")
    p_pl.set_defaults(func=_cmd_plan)

    p_em = sub.add_parser("emit", help="S5: Render SKILL staging package and compute staging_sha256")
    p_em.add_argument("--path", default=".")
    p_em.add_argument("--json", action="store_true")
    p_em.set_defaults(func=_cmd_emit)

    p_ev = sub.add_parser("eval", help="S6: Run full lint + optional trigger/behavior evals")
    p_ev.add_argument("--path", default=".")
    p_ev.add_argument("--trigger", action="store_true")
    p_ev.add_argument("--behavior", action="store_true")
    p_ev.add_argument("--agent", choices=["claude", "codex", "gemini", "mock"], default=None)
    p_ev.add_argument("--json", action="store_true")
    p_ev.set_defaults(func=_cmd_eval)

    p_ins = sub.add_parser("install", help="S7: Install verified SKILL into .agents/skills + mirrors + AGENTS.md")
    p_ins.add_argument("--path", default=".")
    p_ins.add_argument("--mirror", default=None)
    p_ins.add_argument("--copy", action="store_true")
    p_ins.add_argument("--yes", action="store_true")
    p_ins.add_argument("--json", action="store_true")
    p_ins.set_defaults(func=_cmd_install)

    p_ref = sub.add_parser("refresh", help="R: Check drift (--check) or run incremental/Path-B refresh")
    p_ref.add_argument("--path", default=".")
    p_ref.add_argument("--skill-dir", default=None)
    p_ref.add_argument("--check", action="store_true")
    p_ref.add_argument("--json", action="store_true")
    p_ref.set_defaults(func=_cmd_refresh)

    p_st = sub.add_parser("status", help="Show conductor stage and status")
    p_st.add_argument("--path", default=".")
    p_st.add_argument("--json", action="store_true")
    p_st.set_defaults(func=_cmd_status)

    p_lint = sub.add_parser("lint", help="Lint a SKILL directory against DESIGN.md §9.4")
    p_lint.add_argument("skill_dir", help="Path to skill directory containing SKILL.md")
    p_lint.add_argument("--spec-only", action="store_true", help="Only check spec and security rules")
    p_lint.add_argument("--repo-root", default=None, help="Optional target repo root")
    p_lint.add_argument("--profile", default=None, help="Optional profile.json path for entity ID checks")
    p_lint.add_argument("--json", action="store_true", help="Output JSON report")
    p_lint.set_defaults(func=_cmd_lint)

    p_val = sub.add_parser("validate", help="Validate a JSON file against a QSF JSON Schema")
    p_val.add_argument("schema", help="Path to *.schema.json")
    p_val.add_argument("json_file", help="Path to JSON document")
    p_val.add_argument("--json", action="store_true", help="Output JSON report")
    p_val.set_defaults(func=_cmd_validate)

    p_bn = sub.add_parser("bench", help="Run qsf-bench evaluation harness")
    bsub = p_bn.add_subparsers(dest="b_action", required=True)
    p_brun = bsub.add_parser("run")
    p_brun.add_argument("--bench-dir", required=True)
    p_brun.add_argument("--base-repo", required=True)
    p_brun.add_argument("--arms", default="A0,A2")
    p_brun.add_argument("--agents", default="mock")
    p_brun.add_argument("--split", default="held-out")
    p_brun.add_argument("--repeat", type=int, default=1)
    p_brun.add_argument("--frozen-skill", default=None)
    p_brun.add_argument("--suite-cmd", default=None, help="Project test suite command for A3 baseline")
    p_brun.set_defaults(func=_cmd_bench)

    p_doc = sub.add_parser("doctor", help="Check qsf schemas, KB TOMLs, and runtime environment")
    p_doc.add_argument("--json", action="store_true", help="Output JSON report")
    p_doc.set_defaults(func=_cmd_doctor)

    p_slug = sub.add_parser("slug", help="Compute spec-compliant skill slug for a repository name")
    p_slug.add_argument("name", help="Repository name")
    p_slug.set_defaults(func=_cmd_slug)

    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
