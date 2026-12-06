"""Command verifier with host trust enforcement, worktree snapshot alignment, and H1 generator (DESIGN.md §7.5)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from qsf.runtime_eval import (
    capture_source_snapshot,
    compute_cmd_deps_sha,
    compute_expectation_sha256,
    sha256_text,
    snapshots_equal,
)
from qsf.safety import CommandAnalysis, analyze_command, build_sanitized_env
from qsf.verify.trust import grant_command_trust, is_command_trusted

_ENV_MISSING_PATTERNS = (
    re.compile(r"command not found", re.I),
    re.compile(r"No such file or directory", re.I),
    re.compile(r"ModuleNotFoundError|Cannot find module", re.I),
    re.compile(r"is not recognized as an internal or external command", re.I),
    re.compile(r"ENOENT", re.I),
)

_TEST_RUNNER_PATTERNS = (
    re.compile(r"Ran\s+\d+\s+tests?\s+in\b"),
    re.compile(r"\b(?:FAILED|PASSED)\b.*(?:failures=|errors=|passed|failed)"),
    re.compile(r"Test Files\s+\d+"),
    re.compile(r"Tests:\s+\d+"),
    re.compile(r"Executed\s+\d+\s+tests?"),
    re.compile(r"AssertionError|FAIL\s+"),
)


def _git_status_porcelain(repo_root: Path) -> str:
    return subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=str(repo_root), text=True
    )


def _tail_lines(text: str, max_lines: int = 200) -> str:
    lines = text.splitlines()
    return "\n".join(lines[-max_lines:])


def _looks_like_env_missing(rc: int, output: str) -> bool:
    if rc == 127:
        return True
    return any(p.search(output) for p in _ENV_MISSING_PATTERNS)


def _looks_like_test_runner(output: str) -> bool:
    return any(p.search(output) for p in _TEST_RUNNER_PATTERNS)


def _unittest_qual_to_file_and_case(qual: str, method_name: str) -> Tuple[str, str]:
    """Return `(test_file, full_case_id)` preserving `Class::method` from unittest qualified names."""
    parts = [p for p in qual.split(".") if p]
    cls_name: Optional[str] = None
    if len(parts) >= 3 and parts[-1] == method_name:
        mod_parts = parts[:-2]
        cls_name = parts[-2]
    elif len(parts) >= 2:
        mod_parts = parts[:-1]
        cls_name = parts[-1] if parts[-1] != method_name else None
    else:
        mod_parts = []
        cls_name = parts[0] if (parts and parts[0] != method_name) else None

    if not mod_parts:
        tf = "tests/unknown.py"
    elif mod_parts[0] == "tests":
        tf = "/".join(mod_parts) + ".py"
    else:
        tf = "tests/" + "/".join(mod_parts) + ".py"

    full_case = f"{cls_name}::{method_name}" if cls_name else method_name
    return tf, full_case


def _unittest_status(raw: str) -> str:
    if raw == "ok":
        return "pass"
    if raw.startswith("skipped"):
        return "skip"
    if raw == "ERROR":
        return "error"
    return "fail"


def _parse_cases_from_output(output: str) -> List[Dict[str, Any]]:
    """Structured case parser preserving full framework IDs (`Class::method`) with explicit case-qualified receipts ONLY.

    Mirrors `qsf_rt._parse_runner_cases` identically: unqualified or ambiguous bare-method receipts
    are never guessed onto cases.
    """
    cases: List[Dict[str, Any]] = []
    explicit_receipts: List[Tuple[str, str, str]] = []
    rcpt_re = re.compile(r"(QSF_ASSERT_PASS:[^\s@]+)(?:@([^\s:]+)::([^\s]+))?")
    u_full_re = re.compile(r"^(\w+)\s+\(([\w.]+)\)\s+\.\.\.\s+(ok|FAIL|ERROR|skipped.*)$")
    u_start_re = re.compile(r"^(\w+)\s+\(([\w.]+)\)\s+\.\.\.(?:\s+(.*))?$")
    u_doc_head_re = re.compile(r"^(\w+)\s+\(([\w.]+)\)\s*$")
    u_status_re = re.compile(r"^(?:.*\s+\.\.\.\s+)?(ok|FAIL|ERROR|skipped.*)$")
    p_full_re = re.compile(r"^([^\s:]+\.py)::([^\s]+)\s+(PASSED|FAILED|SKIPPED|ERROR)\b")
    p_start_re = re.compile(r"^([^\s:]+\.py)::([^\s]+)\s*$")
    p_status_re = re.compile(r"^(PASSED|FAILED|SKIPPED|ERROR)\b")
    v_re = re.compile(r"^\s*([✓✔×✕])\s+([^\s]+\.(?:test|spec)\.[tj]sx?)\s*[>›]\s*(.+?)(?:\s+\d+ms)?$")
    sep_re = re.compile(r"^(?:-{5,}|={5,}|Ran\s+\d+\s+tests?\s+in\b)")
    p_st_map = {"PASSED": "pass", "FAILED": "fail", "SKIPPED": "skip", "ERROR": "error"}

    open_u: Optional[Tuple[str, str]] = None
    open_p: Optional[Tuple[str, str]] = None

    for line in output.splitlines():
        for base_r, qf, qn in rcpt_re.findall(line):
            if qf and qn:
                norm_qf = qf[2:] if qf.startswith("./") else qf
                explicit_receipts.append((norm_qf, qn, base_r))

        cleaned = rcpt_re.sub("", line)
        stripped = cleaned.strip()

        if sep_re.match(stripped):
            open_u = None
            open_p = None
            continue

        mu = u_full_re.match(cleaned.rstrip())
        if mu:
            open_u = None
            open_p = None
            tf, case_id = _unittest_qual_to_file_and_case(mu.group(2), mu.group(1))
            cases.append({"test_file": tf, "test_name": case_id, "status": _unittest_status(mu.group(3))})
            continue

        mus = u_start_re.match(cleaned.rstrip())
        if mus:
            open_p = None
            tf, case_id = _unittest_qual_to_file_and_case(mus.group(2), mus.group(1))
            open_u = (tf, case_id)
            continue

        mp = p_full_re.match(cleaned.rstrip())
        if mp:
            open_u = None
            open_p = None
            tf = mp.group(1)[2:] if mp.group(1).startswith("./") else mp.group(1)
            cases.append({"test_file": tf, "test_name": mp.group(2), "status": p_st_map[mp.group(3)]})
            continue

        mps = p_start_re.match(cleaned.rstrip())
        if mps:
            open_u = None
            tf = mps.group(1)[2:] if mps.group(1).startswith("./") else mps.group(1)
            open_p = (tf, mps.group(2))
            continue

        if open_u is not None:
            mst = u_status_re.match(stripped)
            if mst:
                cases.append({"test_file": open_u[0], "test_name": open_u[1], "status": _unittest_status(mst.group(1))})
                open_u = None
                continue
        if open_p is not None:
            mpst = p_status_re.match(stripped)
            if mpst:
                cases.append({"test_file": open_p[0], "test_name": open_p[1], "status": p_st_map[mpst.group(1)]})
                open_p = None
                continue

        mud = u_doc_head_re.match(cleaned.rstrip())
        if mud:
            open_p = None
            tf, case_id = _unittest_qual_to_file_and_case(mud.group(2), mud.group(1))
            open_u = (tf, case_id)
            continue

        mv = v_re.match(cleaned)
        if mv:
            open_u = None
            open_p = None
            tf = mv.group(2)[2:] if mv.group(2).startswith("./") else mv.group(2)
            cases.append({"test_file": tf, "test_name": mv.group(3).strip(), "status": "pass" if mv.group(1) in ("✓", "✔") else "fail"})

    for norm_qf, qn, base_r in explicit_receipts:
        exact = [c for c in cases if c["test_file"] == norm_qf and c["test_name"] == qn]
        if len(exact) == 1:
            exact[0].setdefault("assertion_receipts", []).append(base_r)
            continue
        if len(exact) > 1:
            continue
        if "::" not in qn:
            if "." in qn and "[" not in qn:
                dot_norm = qn.replace(".", "::")
                dot_exact = [c for c in cases if c["test_file"] == norm_qf and c["test_name"] == dot_norm]
                if len(dot_exact) == 1:
                    dot_exact[0].setdefault("assertion_receipts", []).append(base_r)
                    continue
            suffix = f"::{qn}"
            legacy = [c for c in cases if c["test_file"] == norm_qf and c["test_name"].endswith(suffix)]
            if len(legacy) == 1:
                legacy[0].setdefault("assertion_receipts", []).append(base_r)
    return cases


def _prepare_worktree(repo_root: Path, expected_snapshot: Dict[str, Any]) -> Tuple[Optional[Path], Optional[str]]:
    """Create a temporary git worktree synced to the exact working-tree snapshot (including dirty edits)."""
    wt_parent = Path(tempfile.mkdtemp(prefix="qsf-wt-"))
    wt_dir = wt_parent / f"{repo_root.name}-qsf"
    try:
        subprocess.check_call(
            ["git", "worktree", "add", "--detach", str(wt_dir), expected_snapshot["commit"]],
            cwd=str(repo_root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if expected_snapshot.get("dirty"):
            # Sync tracked diff + untracked non-ignored files to match exact tree_sha
            diff_bytes = subprocess.check_output(["git", "diff", "HEAD"], cwd=str(repo_root))
            if diff_bytes:
                proc = subprocess.run(
                    ["git", "apply", "--whitespace=nowarn"],
                    input=diff_bytes,
                    cwd=str(wt_dir),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                if proc.returncode != 0:
                    _cleanup_worktree(repo_root, wt_dir, wt_parent)
                    return None, f"failed to apply dirty diff into worktree: {proc.stderr.decode('utf-8', 'replace')[:200]}"
            untracked = subprocess.check_output(
                ["git", "ls-files", "--others", "--exclude-standard"],
                cwd=str(repo_root),
                text=True,
            ).splitlines()
            for rel in untracked:
                rel = rel.strip()
                if not rel or rel.startswith(".qsf/"):
                    continue
                src = repo_root / rel
                dst = wt_dir / rel
                if src.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
        wt_snap = capture_source_snapshot(wt_dir)
        if not snapshots_equal(wt_snap, expected_snapshot):
            _cleanup_worktree(repo_root, wt_dir, wt_parent)
            return None, "worktree snapshot tree_sha does not match recon snapshot"
        return wt_dir, None
    except Exception as exc:
        _cleanup_worktree(repo_root, wt_dir, wt_parent)
        return None, str(exc)


def _cleanup_worktree(repo_root: Path, wt_dir: Path, wt_parent: Optional[Path] = None) -> None:
    try:
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(wt_dir)],
            cwd=str(repo_root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass
    target = wt_parent if wt_parent is not None else wt_dir.parent
    if target.exists() and str(target).startswith(tempfile.gettempdir()):
        shutil.rmtree(target, ignore_errors=True)


def build_default_fingerprints(repo_root: Path, recon: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Build manifest fingerprint groups deterministically from recon."""
    from qsf.runtime_eval import compute_files_sha256, expand_repo_globs

    groups: Dict[str, List[str]] = {}
    manifest_files = [e["manifest"] for e in recon.get("ecosystems", []) if e.get("manifest")]
    for lock in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock", "poetry.lock", "Package.resolved"):
        if (repo_root / lock).is_file():
            manifest_files.append(lock)
    groups["manifests"] = sorted(set(manifest_files))

    test_globs = [f"{d}/**" for d in recon.get("tests", {}).get("dirs", [])]
    for cfg in ("vite.config.ts", "vitest.config.ts", "jest.config.js", "pytest.ini", "pyproject.toml"):
        if (repo_root / cfg).is_file():
            test_globs.append(cfg)
    groups["test_config"] = sorted(set(test_globs))

    for mod in recon.get("modules", []):
        mpath = mod["path"]
        groups[f"mod_{mod['id']}"] = [f"{mpath}/**" if mpath != "." else "*"]

    doc_files = [d["path"] for d in recon.get("docs", [])]
    if doc_files:
        groups["docs"] = sorted(set(doc_files))

    content_files = [c["path"] for c in recon.get("content_data", [])]
    if content_files:
        groups["content"] = sorted(set(content_files))

    fps: Dict[str, Dict[str, Any]] = {}
    for gname, pats in sorted(groups.items()):
        if not pats:
            continue
        expanded = expand_repo_globs(repo_root, pats)
        fps[gname] = {
            "files": pats,
            "sha256": compute_files_sha256(repo_root, expanded),
        }
    return fps


def infer_cmd_deps(cmd_entry: Dict[str, Any], fingerprints: Dict[str, Any]) -> List[str]:
    deps: List[str] = []
    if "manifests" in fingerprints:
        deps.append("manifests")
    purpose = (cmd_entry.get("purpose") or "").lower()
    cmd_text = (cmd_entry.get("cmd") or "").lower()
    if any(k in purpose or k in cmd_text for k in ("test", "unittest", "pytest", "vitest", "jest", "check")):
        if "test_config" in fingerprints:
            deps.append("test_config")
    if any(k in purpose or k in cmd_text for k in ("sim", "validate", "content")) and "content" in fingerprints:
        deps.append("content")
    if not deps and fingerprints:
        deps.append(sorted(fingerprints.keys())[0])
    return sorted(set(deps))


def generate_h1_artifacts(repo_root: Path, profile: Dict[str, Any]) -> Tuple[Path, Path]:
    """Generate human-readable `.qsf/h1-questions.md` and unanswered `.qsf/h1-answers.json` (DESIGN.md §7.5)."""
    qsf_dir = repo_root / ".qsf"
    qsf_dir.mkdir(parents=True, exist_ok=True)
    questions = profile.get("open_questions", [])
    risks = sorted(profile.get("risks", []), key=lambda r: (-(r.get("likelihood", 1) * r.get("impact", 1)), r.get("id", "")))
    exclusions = profile.get("exclusions", [])
    forbidden = profile.get("environment", {}).get("forbidden_actions", [])

    md_lines: List[str] = [
        "# H1 人工确认问卷（展示用，请填写 `.qsf/h1-answers.json` 后执行 `qsf submit h1 .qsf/h1-answers.json`）",
        "",
        "## 1. 待确认问题（Open Questions）",
    ]
    if not questions:
        md_lines.append("- （无阻塞性未决问题）")
    else:
        for q in questions:
            exp_ref = f" | 绑定对象: `{q['expectation_ref']}`" if q.get("expectation_ref") else ""
            md_lines.append(f"- **{q['id']}**{exp_ref}: {q['question']}")
            md_lines.append(f"  - 阻塞项: {', '.join(q.get('blocks', [])) or '-'}")
            md_lines.append(f"  - 默认假设: {q['default_assumption']}")

    md_lines.extend(["", "## 2. 风险 Top 10（P0/P1/P2 分级）", "| ID | 分级 | 深度 | L×I | 标题 | 覆盖对象 |", "|---|---|---|---:|---|---|"])
    for r in risks[:10]:
        score = r.get("likelihood", 1) * r.get("impact", 1)
        md_lines.append(f"| `{r['id']}` | {r.get('tier', '?')} | {r.get('depth', '?')} | {score} | {r.get('title', '')} | {', '.join(r.get('element_refs', []))} |")

    md_lines.extend(["", "## 3. 免测区（Exclusions / Won't-Test）"])
    if not exclusions:
        md_lines.append("- （无显式免测区）")
    else:
        for ex in exclusions:
            md_lines.append(f"- `{ex['id']}` ({ex.get('status', 'inferred')}): {ex['scope']} — {ex['reason']}")

    md_lines.extend(["", "## 4. 安全红线（Red Lines）"])
    for fa in forbidden:
        md_lines.append(f"- {fa}")

    # Default balance targets / ux thresholds reminder
    default_bts = [
        bt
        for bt in profile.get("game_model", {}).get("balance_targets", [])
        if any(ev.get("kind") == "default" for ev in bt.get("evidence", []))
    ]
    if default_bts:
        md_lines.extend(["", "## 5. 仍采用默认值的平衡目标（确认后方可作门禁）"])
        for bt in default_bts:
            md_lines.append(f"- `{bt.get('id', '?')}`: {bt.get('metric')} {bt.get('op')} {bt.get('value')} (persona={bt.get('persona', '*')})")

    q_path = qsf_dir / "h1-questions.md"
    q_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Build expectation text lookup for stable expectation_sha256 binding
    exp_texts: Dict[str, str] = {}
    for f in profile.get("features", []):
        for ac in f.get("acceptance_criteria", []):
            exp_texts[f"{f['id']}#{ac['acid']}"] = ac["text"]
    for br in profile.get("business_rules", []):
        for act in br.get("actions", []):
            exp_texts[f"{br['id']}#{act['aid']}"] = act["text"]
    for o in profile.get("oracles", []):
        exp_texts[o["id"]] = o["definition"]

    answers: Dict[str, Any] = {}
    for q in questions:
        qid = q["id"]
        eref = q.get("expectation_ref")
        entry: Dict[str, Any] = {
            "decision": "unanswered",
            "answer": "",
        }
        if eref:
            entry["expectation_ref"] = eref
            if eref in exp_texts:
                entry["expectation_sha256"] = compute_expectation_sha256(exp_texts[eref])
        answers[qid] = entry

    a_path = qsf_dir / "h1-answers.json"
    a_path.write_text(json.dumps(answers, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return q_path, a_path


def run_verify(
    repo_root: str | Path,
    profile: Dict[str, Any],
    recon: Dict[str, Any],
    *,
    isolate: str = "auto",
    authorize: bool = False,
    allow_side_effect: bool = False,
    timeout_s: int = 600,
    only_cmd_ids: Optional[Sequence[str]] = None,
    previous_commands: Optional[Sequence[Dict[str, Any]]] = None,
    trust_config_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify candidate commands from `profile.tech_stack.commands[]` per DESIGN.md §7.5 & §16.1.

    Returns dict with:
      - exit_code: 0 (completed) or 3 (awaiting user trust authorization)
      - untrusted_commands: list of commands needing authorization (when exit_code == 3)
      - commands: manifest-compatible command verification records
      - runs: list of `qsf/run@1` run records saved under `.qsf/runs/`
      - fingerprints: computed fingerprint groups
      - h1_questions, h1_answers: paths generated when exit_code == 0
    """
    root = Path(repo_root).resolve()
    current_snap = capture_source_snapshot(root)
    fingerprints = build_default_fingerprints(root, recon)
    candidates = list(profile.get("tech_stack", {}).get("commands", []))
    prev_by_id = {c["id"]: c for c in (previous_commands or []) if isinstance(c, dict) and "id" in c}

    analyzed: List[Tuple[Dict[str, Any], CommandAnalysis]] = []
    for c in candidates:
        a = analyze_command(c["cmd"], root, cwd=c.get("cwd", "."), extra_env=c.get("env_vars"))
        analyzed.append((c, a))

    # Determine which commands actually need execution
    to_check: List[Tuple[Dict[str, Any], CommandAnalysis]] = []
    for c, a in analyzed:
        if only_cmd_ids is not None and c["id"] not in set(only_cmd_ids):
            continue
        if a.level == "destructive":
            continue
        if a.level in ("side_effect", "unknown") and not allow_side_effect:
            continue
        to_check.append((c, a))

    if authorize and to_check:
        grant_command_trust(root, [a for _, a in to_check], granted_by="cli_authorize", config_dir=trust_config_dir)

    untrusted: List[Dict[str, Any]] = []
    for c, a in to_check:
        if not is_command_trusted(root, a, config_dir=trust_config_dir):
            untrusted.append({
                "id": c["id"],
                "cmd": c["cmd"],
                "cwd": c.get("cwd", "."),
                "env_vars": a.env_vars,
                "level": a.level,
                "expanded": a.expanded_text,
                "cmd_signature_sha256": a.cmd_signature_sha256,
                "expanded_script_sha256": a.expanded_script_sha256,
            })

    if untrusted:
        return {
            "exit_code": 3,
            "status": "awaiting_trust_authorization",
            "security_boundary": {
                "cli_enforced": [
                    "non-allowlisted host environment variables stripped",
                    "initial working directory constrained",
                    "recursive script expansion & destructive pattern blocking",
                    "worktree isolation for side_effect/worktree modes",
                ],
                "user_trust_required": [
                    "v0.1 does not add an OS process sandbox; authorized commands execute repository code with current user file/network/device privileges",
                ],
            },
            "untrusted_commands": untrusted,
            "hint": "Inspect expanded scripts above, then re-run `qsf verify --authorize` (persists approval in host ~/.config/qsf/trust.json).",
            "fingerprints": fingerprints,
            "commands": [],
            "runs": [],
        }

    runs_dir = root / ".qsf" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    cmd_records: List[Dict[str, Any]] = []
    run_records: List[Dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for c, a in analyzed:
        cid = c["id"]
        c_deps = infer_cmd_deps(c, fingerprints)
        c_deps_sha = compute_cmd_deps_sha(root, fingerprints, c_deps) if c_deps else sha256_text("")

        # Reuse cached record on incremental refresh when cmd_deps_sha unchanged and skipped from only_cmd_ids
        if only_cmd_ids is not None and cid not in set(only_cmd_ids) and cid in prev_by_id:
            prev = dict(prev_by_id[cid])
            if prev.get("cmd_deps_sha") == c_deps_sha:
                cmd_records.append(prev)
                continue

        if a.level == "destructive" or (a.level in ("side_effect", "unknown") and not allow_side_effect):
            cmd_records.append({
                "id": cid,
                "cmd": a.raw_cmd,
                "cwd": a.cwd,
                "env_vars": a.env_vars,
                "cmd_deps": c_deps,
                "cmd_deps_sha": c_deps_sha,
                "verified_snapshot": current_snap,
                "result": "skipped_unsafe",
                "exit": None,
                "duration_s": 0.0,
                "verified_at": now_iso,
                "output_sha": sha256_text(f"skipped_unsafe:{a.level}"),
            })
            continue

        use_wt = (isolate == "worktree") or (isolate == "auto" and a.level in ("side_effect", "unknown"))
        wt_dir: Optional[Path] = None
        exec_root = root
        if use_wt:
            wt_dir, wt_err = _prepare_worktree(root, current_snap)
            if wt_err is not None or wt_dir is None:
                cmd_records.append({
                    "id": cid,
                    "cmd": a.raw_cmd,
                    "cwd": a.cwd,
                    "env_vars": a.env_vars,
                    "cmd_deps": c_deps,
                    "cmd_deps_sha": c_deps_sha,
                    "verified_snapshot": current_snap,
                    "result": "stale_snapshot",
                    "exit": None,
                    "duration_s": 0.0,
                    "verified_at": now_iso,
                    "output_sha": sha256_text(wt_err or "worktree_sync_failed"),
                })
                continue
            exec_root = wt_dir

        try:
            pre_status = _git_status_porcelain(exec_root) if not use_wt else ""
            work_dir = (exec_root / a.cwd).resolve()
            env = build_sanitized_env(a.env_vars)
            started_iso = datetime.now(timezone.utc).isoformat()
            t0 = time.monotonic()
            try:
                proc = subprocess.run(
                    a.raw_cmd,
                    shell=True,
                    cwd=str(work_dir),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=timeout_s,
                )
                duration = round(time.monotonic() - t0, 3)
                output = proc.stdout or ""
                rc: Optional[int] = int(proc.returncode)
                if rc == 0:
                    result = "pass"
                elif _looks_like_env_missing(rc, output) and not _looks_like_test_runner(output):
                    result = "env_missing"
                else:
                    result = "fail"
            except subprocess.TimeoutExpired as exc:
                duration = round(time.monotonic() - t0, 3)
                out_raw = exc.stdout or b""
                output = out_raw.decode("utf-8", "replace") if isinstance(out_raw, bytes) else str(out_raw)
                rc = None
                result = "timeout"

            post_status = _git_status_porcelain(exec_root) if not use_wt else ""
            mutated_tracked = (not use_wt) and (post_status != pre_status)

            tail = _tail_lines(output, 200)
            out_sha = sha256_text(tail)
            run_id = f"runs/verify-{cid}-{int(time.time() * 1000)}"
            run_dir = root / ".qsf" / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "output.log").write_text(output, encoding="utf-8")

            run_rec: Dict[str, Any] = {
                "schema": "qsf/run@1",
                "run_id": run_id,
                "cmd_id": cid,
                "cmd": a.raw_cmd,
                "cwd": a.cwd,
                "env_vars": a.env_vars,
                "source_snapshot": current_snap,
                "exit": rc if rc is not None else 124,
                "duration_s": duration,
                "started_at": started_iso,
                "output_sha": out_sha,
                "cases": _parse_cases_from_output(output),
            }
            (run_dir / "run.json").write_text(json.dumps(run_rec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            run_records.append(run_rec)

            cmd_records.append({
                "id": cid,
                "cmd": a.raw_cmd,
                "cwd": a.cwd,
                "env_vars": a.env_vars,
                "cmd_deps": c_deps,
                "cmd_deps_sha": c_deps_sha,
                "verified_snapshot": current_snap,
                "result": result,
                "exit": rc,
                "duration_s": duration,
                "verified_at": datetime.now(timezone.utc).isoformat(),
                "output_sha": out_sha,
            })
            if mutated_tracked:
                (run_dir / "side_effect_warning.txt").write_text(
                    "In-place execution mutated git working tree; command should be treated as side_effect.\n",
                    encoding="utf-8",
                )
        finally:
            if wt_dir is not None:
                _cleanup_worktree(root, wt_dir)

    verify_out = {
        "schema": "qsf/verify-report@1",
        "source_snapshot": current_snap,
        "fingerprints": fingerprints,
        "commands": cmd_records,
        "runs": [r["run_id"] for r in run_records],
    }
    (root / ".qsf" / "verify.json").write_text(json.dumps(verify_out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    q_path, a_path = generate_h1_artifacts(root, profile)

    return {
        "exit_code": 0,
        "status": "verified",
        "fingerprints": fingerprints,
        "commands": cmd_records,
        "runs": run_records,
        "h1_questions": str(q_path),
        "h1_answers": str(a_path),
    }
