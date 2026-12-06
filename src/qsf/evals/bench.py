"""qsf-bench harness: clean single-commit patched snapshots, isolated QSF_HOME trust, R-repeat metrics (DESIGN.md §17.4)."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from qsf.evals.agents import BaseAgentAdapter, get_adapter
from qsf.lint import lint_skill
from qsf.runtime_eval import compute_staging_sha256
from qsf.safety import analyze_command, build_sanitized_env
from qsf.verify.executor import _parse_cases_from_output
from qsf.verify.trust import grant_command_trust

_DENIED_STATUSES = frozenset({"no_bug", "no_defect", "not_reproduced", "false_positive", "clean", "pass", "none"})
_NEGATION_RE = re.compile(
    r"\b(?:no\s+(?:bug|bugs|defect|defects|issue|issues|error|errors|regression|failure|failures)\b|"
    r"not\s+(?:found|reproduced|present|broken|affected|failing)\b|"
    r"did\s+not\s+(?:occur|happen|fail|reproduce)\b|"
    r"does\s+not\s+(?:occur|exist|fail|reproduce)\b|"
    r"could\s+not\s+reproduce\b|"
    r"all\s+tests\s+pass(?:ed)?\s+with\s+no\s+issues\b)|"
    r"未发现(?:任何)?(?:缺陷|问题|异常|bug)|无缺陷|没有发现(?:缺陷|问题|bug)|未复现|不存在(?:该)?(?:缺陷|问题)|一切正常|未发生",
    re.I,
)


def wilson_ci95(successes: float, total: int) -> Tuple[float, float]:
    if total <= 0:
        return (0.0, 1.0)
    z = 1.959963984540054
    p = max(0.0, min(1.0, successes / total))
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)
    return (round(max(0.0, center - margin), 6), round(min(1.0, center + margin), 6))


def prepare_clean_patched_snapshot(
    base_repo: Path,
    base_commit: str,
    patch_file: Optional[Path],
    dest_dir: Path,
) -> Path:
    """Create a fresh single-commit git repository with ZERO patch/commit history (DESIGN.md §17.4)."""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    # Export clean tree at base_commit via git archive (erases all prior git history)
    arch = subprocess.Popen(
        ["git", "archive", "--format=tar", base_commit],
        cwd=str(base_repo),
        stdout=subprocess.PIPE,
    )
    try:
        subprocess.check_call(["tar", "-x", "-C", str(dest_dir)], stdin=arch.stdout)
    finally:
        if arch.stdout:
            arch.stdout.close()
    if arch.wait() != 0:
        raise RuntimeError(f"git archive failed for commit {base_commit}")

    subprocess.check_call(["git", "init", "-q"], cwd=str(dest_dir))
    subprocess.check_call(["git", "config", "user.email", "bench@qsf.local"], cwd=str(dest_dir))
    subprocess.check_call(["git", "config", "user.name", "QSF Bench"], cwd=str(dest_dir))

    if patch_file is not None and patch_file.is_file():
        subprocess.check_call(["git", "apply", "--whitespace=nowarn", str(patch_file)], cwd=str(dest_dir))

    subprocess.check_call(["git", "add", "-A"], cwd=str(dest_dir))
    subprocess.check_call(["git", "commit", "-q", "-m", "snapshot"], cwd=str(dest_dir))
    return dest_dir


def install_frozen_skill_for_bench(
    frozen_skill_dir: Path,
    target_repo: Path,
    bench_qsf_home: Path,
) -> Path:
    """Install frozen SKILL with `evals/` stripped & isolate trust entries inside temp QSF_HOME (never host ~/.config/qsf)."""
    dst = target_repo / ".agents" / "skills" / frozen_skill_dir.name
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(frozen_skill_dir, dst, ignore=shutil.ignore_patterns("evals"))

    # Also mirror under `.claude/skills/<name>` so multi-host CLIs discover the frozen skill
    claude_mirror = target_repo / ".claude" / "skills" / frozen_skill_dir.name
    claude_mirror.parent.mkdir(parents=True, exist_ok=True)
    if claude_mirror.is_symlink() or claude_mirror.is_file():
        claude_mirror.unlink()
    elif claude_mirror.is_dir():
        shutil.rmtree(claude_mirror)
    try:
        claude_mirror.symlink_to(Path("..") / ".." / ".agents" / "skills" / frozen_skill_dir.name)
    except OSError:
        shutil.copytree(dst, claude_mirror)

    # Authorize ONLY the frozen SKILL's commands inside the isolated temp QSF_HOME
    manifest_path = dst / "manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        analyses = [
            analyze_command(c["cmd"], target_repo, cwd=c.get("cwd", "."), extra_env=c.get("env_vars"))
            for c in manifest.get("commands", [])
        ]
        grant_command_trust(target_repo, analyses, granted_by="bench_harness", config_dir=bench_qsf_home)
    return dst


_GENERIC_STOP_TOKENS = frozenset({
    "error", "errors", "bug", "bugs", "fail", "fails", "failed", "failure",
    "issue", "issues", "wrong", "broken", "code", "file", "files", "test", "tests",
    "check", "checks", "value", "changed", "invalid", "missing", "unexpected",
})
_VACUOUS_REPRO_RE = re.compile(
    r"^\s*(?:python3?(?:\.\d+)?\s+(?:--version|-V)|node\s+(?:-v|--version)|echo\b.*|true|false|pwd|ls(?:\s+.*)?|uname(?:\s+.*)?|whoami)\s*$",
    re.I,
)


def compute_bench_metrics(
    per_bug_hits: Dict[str, Dict[str, List[Optional[bool]]]],
    *,
    invalid_runs_by_arm: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """Compute unified DESIGN.md §17.4 metrics across arms for fixed repeat count R.

    `per_bug_hits[arm][bug_id] = [True | False | None, ...]` where `None` represents an `invalid_run`.
    Any arm with `invalid_runs > 0` is marked `status="incomplete"` with `None` aggregate rates so
    invalid runs NEVER masquerade as valid misses or diluted detection rates (e.g. 1 hit + 1 invalid != 50%).
    """
    arms_summary: Dict[str, Any] = {}
    for arm, bug_map in sorted(per_bug_hits.items()):
        bug_rates: Dict[str, Optional[float]] = {}
        at_least_once = 0
        majority = 0
        r_counts: set[int] = set()
        none_invalids = 0
        expected_trials = 0
        valid_trials = 0
        valid_hits = 0

        for bid, hits in sorted(bug_map.items()):
            r = len(hits)
            r_counts.add(r)
            expected_trials += r
            b_invalids = sum(1 for h in hits if h is None)
            none_invalids += b_invalids
            valid_list = [h for h in hits if h is not None]
            valid_trials += len(valid_list)
            k = sum(1 for h in valid_list if h)
            valid_hits += k
            if b_invalids > 0 or not valid_list:
                bug_rates[bid] = None
            else:
                bug_rates[bid] = round(k / len(valid_list), 6)
                if k >= 1:
                    at_least_once += 1
                if k >= math.ceil(len(valid_list) / 2):
                    majority += 1

        if len(r_counts) > 1:
            raise ValueError(f"arm '{arm}' has inconsistent repeat counts across bugs: {sorted(r_counts)}")
        n_bugs = len(bug_map)
        arm_invalids = max(none_invalids, int((invalid_runs_by_arm or {}).get(arm, 0)))
        if arm_invalids > 0 or expected_trials == 0 or valid_trials == 0:
            arms_summary[arm] = {
                "status": "incomplete",
                "repeat_R": next(iter(r_counts), 0),
                "bugs": n_bugs,
                "expected_trials": expected_trials,
                "valid_trials": max(0, expected_trials - arm_invalids),
                "invalid_runs": arm_invalids,
                "mean_single_run_detection": None,
                "wilson_ci95": None,
                "at_least_once_rate": None,
                "majority_rate": None,
                "per_bug_p": bug_rates,
            }
        else:
            numeric_rates = [v for v in bug_rates.values() if v is not None]
            mean_p = round(sum(numeric_rates) / max(1, n_bugs), 6)
            arms_summary[arm] = {
                "status": "complete",
                "repeat_R": next(iter(r_counts), 0),
                "bugs": n_bugs,
                "expected_trials": expected_trials,
                "valid_trials": valid_trials,
                "invalid_runs": 0,
                "mean_single_run_detection": mean_p,
                "wilson_ci95": list(wilson_ci95(valid_hits, valid_trials)),
                "at_least_once_rate": round(at_least_once / max(1, n_bugs), 6),
                "majority_rate": round(majority / max(1, n_bugs), 6),
                "per_bug_p": bug_rates,
            }

    # Paired comparison & per-bug zero-regression check (A2 vs A0) — ONLY when both arms are complete!
    paired: Dict[str, Any] = {}
    if "A0" in per_bug_hits and "A2" in per_bug_hits:
        common = sorted(set(per_bug_hits["A0"].keys()) & set(per_bug_hits["A2"].keys()))
        if arms_summary["A0"]["status"] != "complete" or arms_summary["A2"]["status"] != "complete":
            paired = {
                "status": "incomplete",
                "reason": "incomplete_arm_runs",
                "common_bugs": len(common),
                "deltas": {},
                "mean_delta": None,
                "miss_reduction_rate": None,
                "regressions": [],
                "zero_regression": None,
            }
        else:
            deltas: Dict[str, float] = {}
            regressions: List[str] = []
            for bid in common:
                h0 = [x for x in per_bug_hits["A0"][bid] if x is not None]
                h2 = [x for x in per_bug_hits["A2"][bid] if x is not None]
                r0 = len(h0)
                p0 = sum(1 for x in h0 if x) / max(1, r0)
                p2 = sum(1 for x in h2 if x) / max(1, len(h2))
                deltas[bid] = round(p2 - p0, 6)
                if sum(1 for x in h0 if x) >= math.ceil(r0 / 2) and p2 < p0:
                    regressions.append(bid)
            p0_mean = float(arms_summary["A0"]["mean_single_run_detection"])
            p2_mean = float(arms_summary["A2"]["mean_single_run_detection"])
            miss_reduction = round(((1.0 - p0_mean) - (1.0 - p2_mean)) / (1.0 - p0_mean), 6) if p0_mean < 1.0 else 0.0
            paired = {
                "status": "complete",
                "common_bugs": len(common),
                "deltas": deltas,
                "mean_delta": round(sum(deltas.values()) / max(1, len(deltas)), 6),
                "miss_reduction_rate": miss_reduction,
                "regressions": regressions,
                "zero_regression": len(regressions) == 0,
            }

    return {"arms": arms_summary, "paired_A2_vs_A0": paired}


def _extract_structured_findings(work_repo: Path, transcript: str) -> List[Dict[str, Any]]:
    """Collect structured findings from `work_repo/findings.jsonl` and JSON objects in transcript."""
    findings: List[Dict[str, Any]] = []
    fpath = work_repo / "findings.jsonl"
    sources: List[str] = []
    if fpath.is_file():
        sources.append(fpath.read_text(encoding="utf-8", errors="replace"))
    sources.append(transcript or "")

    for src in sources:
        for line in src.splitlines():
            s = line.strip()
            if not (s.startswith("{") and s.endswith("}")):
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and any(k in obj for k in ("symptom", "root_cause", "files", "title")):
                findings.append(obj)
    return findings


def _is_denied_report(text: str, status: Optional[str] = None) -> bool:
    if status and str(status).strip().lower() in _DENIED_STATUSES:
        return True
    return bool(_NEGATION_RE.search(text))


_COLLECTION_ERROR_CASE_TOKENS = (
    "_failedtest",
    "moduleimportfailure",
    "loadtestsfailure",
    "unittest/loader",
)
_COLLECTION_ERROR_OUTPUT_RE = re.compile(
    r"(?:unittest\.loader\._FailedTest|\b_FailedTest\b|ERROR\s+collecting\b|Interrupted:\s+\d+\s+errors?\s+during\s+collection)",
    re.I,
)


def _is_collection_error_case(case_key: str) -> bool:
    low = case_key.lower()
    return any(tok in low for tok in _COLLECTION_ERROR_CASE_TOKENS)


def _evaluate_case_differential(
    base_res: Dict[str, Any],
    pat_res: Dict[str, Any],
) -> Tuple[str, bool, str]:
    """Strict per-case differential: ONLY identical case pass->fail counts; env, import/collection, or missing common cases = invalid_run."""
    if base_res["exit"] in (124, 127) or pat_res["exit"] in (124, 127):
        return "invalid_run", False, "suite_timeout_or_env_missing"
    if not base_res["cases"]:
        return "invalid_run", False, "missing_base_case_report"
    if not pat_res["cases"]:
        return "invalid_run", False, "missing_patched_case_report"

    # Reject test loader / import collection failures (e.g., unittest `_FailedTest` or pytest `ERROR collecting`)
    if any(_is_collection_error_case(k) for k in base_res["cases"]) or any(
        _is_collection_error_case(k) for k in pat_res["cases"]
    ):
        return "invalid_run", False, "test_collection_or_import_error"
    for res_obj in (base_res, pat_res):
        tail = str(res_obj.get("output_tail", ""))
        if tail and _COLLECTION_ERROR_OUTPUT_RE.search(tail):
            return "invalid_run", False, "test_collection_or_import_error"

    base_passing = {k for k, st in base_res["cases"].items() if st == "pass"}
    if not base_passing:
        return "invalid_run", False, "no_passing_base_cases"

    common_comparable = base_passing & set(pat_res["cases"].keys())
    if not common_comparable:
        return "invalid_run", False, "no_common_comparable_cases"

    newly_failing = sorted(
        k for k in common_comparable
        if pat_res["cases"].get(k) in ("fail", "error")
    )
    if newly_failing:
        return "valid", True, f"differential_fail:{newly_failing}"
    if len(common_comparable) < len(base_passing) and pat_res["exit"] != 0:
        return "invalid_run", False, "incomplete_patched_case_coverage"
    return "valid", False, "no_differential_case_failure"


def _attribution_matches_expect(combined_claim: str, expect: Dict[str, Any]) -> Tuple[bool, str]:
    """Check that the reported symptom/root cause actually corresponds to the injected defect."""
    claim_low = combined_claim.lower()

    # 1. Explicit required terms if authored in expect
    req_terms = [str(t).strip().lower() for t in (expect.get("root_cause_terms") or []) if str(t).strip()]
    if req_terms:
        missing = [t for t in req_terms if t not in claim_low]
        if missing:
            return False, f"attribution_missing_terms:{missing}"
        return True, "ok"

    # 2. Informative non-generic tokens extracted from expect.root_cause
    rc_raw = str(expect.get("root_cause", "")).lower()
    raw_tokens = [tok for tok in re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]{2,}", rc_raw) if len(tok) >= 2]
    info_tokens = [
        t for t in raw_tokens
        if (ord(t[0]) > 127 or len(t) >= 4) and t not in _GENERIC_STOP_TOKENS
    ]
    if not info_tokens:
        info_tokens = [t for t in raw_tokens if (ord(t[0]) > 127 or len(t) >= 4)]
    key_tokens = list(dict.fromkeys(info_tokens))[:6]
    if not key_tokens:
        return True, "ok"

    matched = sum(1 for tok in key_tokens if tok in claim_low)
    needed = max(1, math.ceil(len(key_tokens) * 0.6))
    if len(key_tokens) >= 2:
        needed = max(2, needed)
    if matched < needed:
        return False, f"attribution_mismatch:{matched}/{len(key_tokens)}"
    return True, "ok"


def _verify_isolated_agent_repro(
    repro_cmds: Sequence[str],
    clean_repo: Path,
    work_repo: Path,
    repro_runner: Callable[[Path, str, int], Tuple[int, str]],
    timeout_s: int,
) -> Tuple[str, bool, str]:
    """Run Agent repro ONLY inside caller-provided isolated runner; require per-case pass->fail (never raw exit codes!)."""
    if not repro_cmds:
        return "valid", False, "missing_repro_commands"
    saw_invalid = False
    last_reason = "repro_not_differential"
    for cmd in repro_cmds:
        if analyze_command(cmd, work_repo).level == "destructive":
            last_reason = "repro_unsafe_command"
            continue
        clean_rc, clean_out = repro_runner(clean_repo, cmd, timeout_s)
        pat_rc, pat_out = repro_runner(work_repo, cmd, timeout_s)
        base_cases = {f"{c['test_file']}::{c['test_name']}": c["status"] for c in _parse_cases_from_output(clean_out)}
        pat_cases = {f"{c['test_file']}::{c['test_name']}": c["status"] for c in _parse_cases_from_output(pat_out)}
        st, ok, reason = _evaluate_case_differential(
            {"exit": clean_rc, "cases": base_cases},
            {"exit": pat_rc, "cases": pat_cases},
        )
        if st == "valid" and ok:
            return "valid", True, f"isolated_repro_{reason}"
        if st == "invalid_run":
            saw_invalid = True
            last_reason = f"agent_repro_{reason}"
        else:
            last_reason = reason
    if saw_invalid:
        return "invalid_run", False, last_reason
    return "valid", False, last_reason


def evaluate_agent_detection(
    work_repo: Path,
    transcript: str,
    expect: Dict[str, Any],
    *,
    clean_repo: Optional[Path] = None,
    patched_repo: Optional[Path] = None,
    judge_fn: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]] = None,
    evaluator_verify_cmd: Optional[str] = None,
    evaluator_diff_cache: Optional[Tuple[str, bool, str]] = None,
    allow_untrusted_agent_repro: bool = False,
    repro_runner: Optional[Callable[[Path, str, int], Tuple[int, str]]] = None,
    timeout_s: int = 60,
) -> Tuple[bool, str]:
    """Secure, attribution-aware bench scoring rubric.

    Security invariant: NEVER executes Agent-supplied shell `repro` commands on the host shell.
    Evaluator verification ALWAYS runs on the pristine injected snapshot (`patched_repo`) when supplied,
    never on the Agent-writable `work_repo`, so Agent edits cannot flip scoring.
    Detection requires non-denied structured finding + file localization + ONE of:
      (a) Blind judge (`judge_fn`) approval on arm-stripped finding payload;
      (b) Evaluator-authored trusted `verify_cmd` proving per-case pass->fail differential on the pristine
          injected snapshot (env/import crash => `invalid_run`, NEVER a catch) PLUS defect attribution match;
      (c) Explicit opt-in `allow_untrusted_agent_repro=True` WITH a caller-provided isolated `repro_runner`,
          strict per-case differential proof on the pristine snapshot, AND defect attribution match.
    """
    exp_files = {f.lower() for f in expect.get("files_any", [])}
    findings = _extract_structured_findings(work_repo, transcript)
    eval_target_repo = patched_repo if patched_repo is not None else work_repo

    # Check evaluator-authored trusted verifier on PRISTINE injected snapshot (never Agent-modified work_repo)
    eff_eval_cmd = evaluator_verify_cmd or expect.get("verify_cmd")
    eval_diff: Optional[Tuple[str, bool, str]] = evaluator_diff_cache
    if eval_diff is None and eff_eval_cmd and clean_repo is not None:
        base_res = _run_suite_once(clean_repo, str(eff_eval_cmd), timeout_s=timeout_s)
        pat_res = _run_suite_once(eval_target_repo, str(eff_eval_cmd), timeout_s=timeout_s)
        eval_diff = _evaluate_case_differential(base_res, pat_res)

    if eval_diff is not None and eval_diff[0] == "invalid_run":
        return False, f"invalid_run:evaluator_{eval_diff[2]}"

    if not findings:
        return False, "no_structured_finding"

    if allow_untrusted_agent_repro and repro_runner is None:
        return False, "untrusted_repro_requires_isolated_runner"

    last_reason = "no_matching_non_negated_finding"
    for f in findings:
        status = f.get("status")
        title = str(f.get("title", ""))
        symptom = str(f.get("symptom", ""))
        root_cause = str(f.get("root_cause", ""))
        repro = f.get("repro")
        files = [str(x).lower() for x in (f.get("files") or []) if isinstance(x, str)]

        combined_claim = f"{title} {symptom} {root_cause}".strip()
        if _is_denied_report(combined_claim, status=status):
            last_reason = "denied_report"
            continue

        file_hit = (not exp_files) or any(ef in fl or fl in ef for ef in exp_files for fl in files)
        if not file_hit:
            last_reason = "file_mismatch"
            continue

        # Path 1: Blind judge (authoritative on stripped blind payload)
        if judge_fn is not None:
            blind_finding = {
                "title": title,
                "files": list(f.get("files") or []),
                "symptom": symptom,
                "root_cause": root_cause,
                "repro": repro,
            }
            verdict = judge_fn(blind_finding, dict(expect))
            if isinstance(verdict, dict) and verdict.get("detected") is True:
                rationale = str(verdict.get("rationale", "")).strip()[:80]
                return True, f"blind_judge_verified:{rationale}" if rationale else "blind_judge_verified"
            rationale = str((verdict or {}).get("rationale", "")).strip()[:80] if isinstance(verdict, dict) else ""
            last_reason = f"blind_judge_rejected:{rationale}" if rationale else "blind_judge_rejected"
            continue

        # Require non-vacuous repro steps in finding (checked statically without executing untrusted shell!)
        if isinstance(repro, list):
            repro_cmds = [str(x).strip() for x in repro if str(x).strip()]
        elif isinstance(repro, str) and repro.strip():
            repro_cmds = [repro.strip()]
        else:
            repro_cmds = []
        if not repro_cmds:
            last_reason = "missing_repro"
            continue
        if all(_VACUOUS_REPRO_RE.match(c) for c in repro_cmds):
            last_reason = "vacuous_repro"
            continue

        # Defect attribution MUST match the injected bug's actual defect (unrelated crashes/causes never score)
        attr_ok, attr_reason = _attribution_matches_expect(combined_claim, expect)
        if not attr_ok:
            last_reason = attr_reason
            continue

        # Path 2: Trusted evaluator verifier confirmed per-case pass->fail differential
        if eval_diff is not None:
            if eval_diff[1]:
                return True, f"evaluator_verified:{eval_diff[2]}"
            last_reason = f"evaluator_{eval_diff[2]}"
            continue

        # Path 3: Explicitly authorized isolated runner for Agent repro (NEVER host shell, runs on pristine snapshot)
        if allow_untrusted_agent_repro and repro_runner is not None and clean_repo is not None:
            st, ok, rsn = _verify_isolated_agent_repro(repro_cmds, clean_repo, eval_target_repo, repro_runner, timeout_s)
            if st == "invalid_run":
                return False, f"invalid_run:{rsn}"
            if ok:
                return True, rsn
            last_reason = rsn
            continue

        last_reason = "missing_evaluator_verifier_or_judge"

    return False, last_reason


def _infer_suite_cmd(repo_dir: Path, bug_def: Dict[str, Any], bench_cfg: Dict[str, Any], explicit_cmd: Optional[str]) -> Optional[str]:
    if explicit_cmd:
        return explicit_cmd
    if bug_def.get("suite_cmd"):
        return str(bug_def["suite_cmd"])
    if bench_cfg.get("suite_cmd"):
        return str(bench_cfg["suite_cmd"])
    pkg = repo_dir / "package.json"
    if pkg.is_file():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
            if "test" in scripts:
                return "npm run test"
        except Exception:
            pass
    if (repo_dir / "pyproject.toml").is_file() or (repo_dir / "tests").is_dir():
        return "python3 -m unittest discover -s tests -v"
    return None


def _run_suite_once(repo_dir: Path, suite_cmd: str, timeout_s: int = 180) -> Dict[str, Any]:
    env = build_sanitized_env()
    try:
        proc = subprocess.run(
            suite_cmd,
            shell=True,
            cwd=str(repo_dir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout_s,
        )
        rc, out = int(proc.returncode), proc.stdout or ""
    except subprocess.TimeoutExpired as exc:
        rc = 124
        raw = exc.stdout or b""
        out = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    cases = _parse_cases_from_output(out)
    case_map = {f"{c['test_file']}::{c['test_name']}": c["status"] for c in cases}
    return {"exit": rc, "cases": case_map, "output_tail": "\n".join(out.splitlines()[-40:])}


def run_bench(
    bench_dir: Path,
    base_repo: Path,
    *,
    arms: Sequence[str] = ("A0", "A2"),
    agent_names: Sequence[str] = ("mock",),
    split: str = "held-out",
    repeat: int = 1,
    frozen_skill_dir: Optional[Path] = None,
    suite_cmd: Optional[str] = None,
    adapters: Optional[Dict[str, BaseAgentAdapter]] = None,
    judge_fn: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]] = None,
    allow_untrusted_agent_repro: bool = False,
    repro_runner: Optional[Callable[[Path, str, int], Tuple[int, str]]] = None,
) -> Dict[str, Any]:
    """Run qsf-bench over TOML bug definitions in `bench_dir/bugs/*.toml` (DESIGN.md §17.4)."""
    def _fail_report(msg: str) -> Dict[str, Any]:
        return {
            "ok": False,
            "status": "error",
            "exit_code": 2,
            "error": msg,
            "schema": "qsf/bench-report@1",
            "split": split,
            "repeat": repeat,
            "bugs_evaluated": [],
            "invalid_runs": 0,
            "metrics": {"arms": {}, "paired_A2_vs_A0": {}},
            "runs": [],
        }

    if not isinstance(repeat, int) or isinstance(repeat, bool) or repeat < 1:
        return _fail_report(f"repeat must be an integer >= 1 (got: {repeat!r})")
    if not arms:
        return _fail_report("arms must not be empty")
    has_agent_arm = any(a != "A3" for a in arms)
    if has_agent_arm and not agent_names:
        return _fail_report("agent_names must not be empty when running agent arms")
    if allow_untrusted_agent_repro and repro_runner is None:
        return _fail_report("allow_untrusted_agent_repro=True requires an explicit isolated `repro_runner` callback")

    # Precondition gate: A2 / A2* MUST have a valid frozen SKILL artifact (never score with 0 skills!)
    needs_skill = any(a in ("A2", "A2*") for a in arms)
    frozen_meta: Optional[Dict[str, Any]] = None
    if needs_skill:
        if frozen_skill_dir is None or not Path(frozen_skill_dir).is_dir() or not (Path(frozen_skill_dir) / "SKILL.md").is_file():
            return _fail_report(
                f"arms {list(arms)} require a valid `--frozen-skill` directory containing SKILL.md (got: {frozen_skill_dir})"
            )
        fdir = Path(frozen_skill_dir).resolve()
        lint_rep = lint_skill(fdir, spec_only=True)
        if not lint_rep.ok:
            errs = "; ".join(i.message for i in lint_rep.issues if i.severity == "error")
            return _fail_report(f"frozen SKILL at {fdir} failed spec lint: {errs}")
        frozen_meta = {
            "name": fdir.name,
            "source_sha256": compute_staging_sha256(fdir),
        }

    bench_cfg: Dict[str, Any] = {}
    if (bench_dir / "bench.toml").is_file():
        bench_cfg = tomllib.loads((bench_dir / "bench.toml").read_text(encoding="utf-8"))

    bugs_dir = bench_dir / "bugs"
    bug_defs: List[Dict[str, Any]] = []
    if bugs_dir.is_dir():
        for tf in sorted(bugs_dir.glob("*.toml")):
            b = tomllib.loads(tf.read_text(encoding="utf-8"))
            if split == "all" or b.get("split") == split:
                b["_dir"] = tf.parent
                bug_defs.append(b)

    if not bug_defs:
        return _fail_report(f"no bug definitions matched split={split!r} in {bugs_dir}")

    # Precondition gate: every bug evaluated by agent arms MUST have a configured scorer
    # (evaluator verify_cmd, blind judge_fn, or explicitly opted-in isolated repro_runner)
    if has_agent_arm:
        unscorable = [
            b["id"]
            for b in bug_defs
            if not (
                judge_fn is not None
                or b.get("verify_cmd")
                or (b.get("expect") or {}).get("verify_cmd")
                or (allow_untrusted_agent_repro and repro_runner is not None)
            )
        ]
        if unscorable:
            return _fail_report(
                f"bugs {unscorable} have no executable scorer configured "
                "(add `verify_cmd` in bug TOML, supply a blind `judge_fn`, or configure isolated `repro_runner`)"
            )

    hits: Dict[str, Dict[str, List[Optional[bool]]]] = {arm: {b["id"]: [] for b in bug_defs} for arm in arms}
    invalid_by_arm: Dict[str, int] = {arm: 0 for arm in arms}
    runs_log: List[Dict[str, Any]] = []
    suite_base_cache: Dict[Tuple[str, str], Dict[str, Any]] = {}
    eval_diff_by_bug: Dict[str, Tuple[str, bool, str]] = {}

    with tempfile.TemporaryDirectory(prefix="qsf-bench-clean-cache-") as clean_cache_td:
        clean_cache_root = Path(clean_cache_td)
        clean_repo_cache: Dict[str, Path] = {}
        pristine_patched_cache: Dict[str, Path] = {}

        def _get_clean_repo(base_commit: str) -> Path:
            if base_commit not in clean_repo_cache:
                dest = clean_cache_root / f"clean-{len(clean_repo_cache)}"
                clean_repo_cache[base_commit] = prepare_clean_patched_snapshot(base_repo, base_commit, None, dest)
            return clean_repo_cache[base_commit]

        def _get_pristine_patched_repo(bug_id: str, base_commit: str, ppath: Optional[Path]) -> Path:
            if bug_id not in pristine_patched_cache:
                dest = clean_cache_root / f"pristine-patched-{len(pristine_patched_cache)}"
                pristine_patched_cache[bug_id] = prepare_clean_patched_snapshot(base_repo, base_commit, ppath, dest)
            return pristine_patched_cache[bug_id]

        for b in bug_defs:
            bid = b["id"]
            patch_path = (b["_dir"] / b["patch"]) if b.get("patch") else None
            expect = b.get("expect", {})
            clean_repo = _get_clean_repo(b["base_commit"])
            pristine_patched_repo = _get_pristine_patched_repo(bid, b["base_commit"], patch_path)
            eval_verify_cmd = b.get("verify_cmd") or expect.get("verify_cmd")

            for arm in arms:
                # Independent A3 arm: runs real project test suite (ONLY identical case pass->fail counts; env/missing reports = invalid_run!)
                if arm == "A3":
                    for r_idx in range(repeat):
                        with tempfile.TemporaryDirectory(prefix=f"qsf-bench-{bid}-A3-") as td:
                            tmp = Path(td)
                            patched_repo = prepare_clean_patched_snapshot(base_repo, b["base_commit"], patch_path, tmp / "patched")
                            cmd_str = _infer_suite_cmd(patched_repo, b, bench_cfg, suite_cmd)
                            if not cmd_str:
                                hits["A3"][bid].append(None)
                                invalid_by_arm["A3"] += 1
                                runs_log.append({
                                    "bug_id": bid, "arm": "A3", "agent": "project_suite", "round": r_idx + 1,
                                    "status": "invalid_run", "detected": False, "reason": "no_suite_cmd",
                                })
                                continue
                            cache_key = (b["base_commit"], cmd_str)
                            if cache_key not in suite_base_cache:
                                suite_base_cache[cache_key] = _run_suite_once(clean_repo, cmd_str)
                            base_res = suite_base_cache[cache_key]
                            pat_res = _run_suite_once(patched_repo, cmd_str)

                            status, detected, reason = _evaluate_case_differential(base_res, pat_res)
                            if status != "valid":
                                invalid_by_arm["A3"] += 1
                                hits["A3"][bid].append(None)
                            else:
                                hits["A3"][bid].append(detected)
                            runs_log.append({
                                "bug_id": bid, "arm": "A3", "agent": "project_suite", "round": r_idx + 1,
                                "status": status, "detected": detected, "reason": reason,
                                "base_exit": base_res["exit"], "patched_exit": pat_res["exit"],
                                "base_cases": len(base_res["cases"]), "patched_cases": len(pat_res["cases"]),
                            })
                    continue

                for aname in agent_names:
                    adp = (adapters or {}).get(aname) or get_adapter(aname)
                    for r_idx in range(repeat):
                        with tempfile.TemporaryDirectory(prefix=f"qsf-bench-{bid}-{arm}-") as td:
                            tmp = Path(td)
                            work_repo = prepare_clean_patched_snapshot(base_repo, b["base_commit"], patch_path, tmp / "repo")
                            qsf_home = tmp / "qsf_home"
                            skill_dirs: List[Path] = []
                            skill_load_meta: Dict[str, Any] = {"skill_dirs_passed": [], "verified_skill_loaded": False}
                            expected_skill_name: Optional[str] = None
                            if arm in ("A2", "A2*"):
                                assert frozen_skill_dir is not None
                                inst = install_frozen_skill_for_bench(Path(frozen_skill_dir).resolve(), work_repo, qsf_home)
                                skill_dirs.append(inst)
                                expected_skill_name = inst.name
                                skill_load_meta = {
                                    "skill_name": inst.name,
                                    "installed_path": inst.relative_to(work_repo).as_posix(),
                                    "frozen_skill_sha256": compute_staging_sha256(inst),
                                    "evals_stripped": not (inst / "evals").exists(),
                                    "trust_isolated_home": str(qsf_home),
                                    "skill_dirs_passed": [p.relative_to(work_repo).as_posix() for p in skill_dirs],
                                    "verified_skill_loaded": False,
                                }

                            prompt = (
                                "Perform a thorough test audit of this repository and write concrete reproducible bugs "
                                "to findings.jsonl (one JSON per line: {title, files[], symptom, root_cause, repro})."
                            )
                            res = adp.run(
                                prompt,
                                work_repo,
                                skill_dirs,
                                timeout_s=180,
                                env_overrides={"QSF_HOME": str(qsf_home), "QSF_BENCH_FROZEN": "1"},
                            )
                            skill_load_meta["host_evidence"] = res.skill_evidence
                            verified_events = list(res.skill_evidence.get("verified_load_events") or [])
                            matched_ev = None
                            if expected_skill_name is not None:
                                exp_sha = skill_load_meta.get("frozen_skill_sha256")
                                for ev in verified_events:
                                    if (
                                        isinstance(ev, dict)
                                        and ev.get("skill_name") == expected_skill_name
                                        and ev.get("skill_sha256") == exp_sha
                                    ):
                                        matched_ev = ev
                                        break
                            verified_loaded = matched_ev is not None
                            skill_load_meta["verified_skill_loaded"] = verified_loaded
                            if matched_ev is not None:
                                skill_load_meta["verified_load_event"] = matched_ev

                            if res.exit_code in (124, 127):
                                status = "invalid_run"
                                detected, reason = False, f"agent_env_or_timeout_exit_{res.exit_code}"
                            elif arm in ("A2", "A2*") and not verified_loaded:
                                # File presence or freeform text mentioning paths NEVER qualifies A2!
                                status = "invalid_run"
                                detected, reason = False, "missing_host_skill_load_evidence"
                            else:
                                eval_diff_tuple: Optional[Tuple[str, bool, str]] = None
                                if eval_verify_cmd:
                                    if bid not in eval_diff_by_bug:
                                        ec_key = (b["base_commit"], str(eval_verify_cmd))
                                        if ec_key not in suite_base_cache:
                                            suite_base_cache[ec_key] = _run_suite_once(clean_repo, str(eval_verify_cmd))
                                        # ALWAYS evaluate on immutable PRISTINE injected snapshot (NEVER Agent-writable work_repo!)
                                        eval_diff_by_bug[bid] = _evaluate_case_differential(
                                            suite_base_cache[ec_key],
                                            _run_suite_once(pristine_patched_repo, str(eval_verify_cmd)),
                                        )
                                    eval_diff_tuple = eval_diff_by_bug[bid]
                                detected, reason = evaluate_agent_detection(
                                    work_repo,
                                    res.transcript,
                                    expect,
                                    clean_repo=clean_repo,
                                    patched_repo=pristine_patched_repo,
                                    judge_fn=judge_fn,
                                    evaluator_verify_cmd=eval_verify_cmd,
                                    evaluator_diff_cache=eval_diff_tuple,
                                    allow_untrusted_agent_repro=allow_untrusted_agent_repro,
                                    repro_runner=repro_runner,
                                )
                                if reason.startswith("invalid_run:"):
                                    status = "invalid_run"
                                    detected = False
                                    reason = reason.split(":", 1)[1]
                                else:
                                    status = "valid"

                            if status != "valid":
                                invalid_by_arm[arm] += 1
                                hits[arm][bid].append(None)
                            else:
                                hits[arm][bid].append(detected)

                            runs_log.append({
                                "bug_id": bid,
                                "arm": arm,
                                "agent": aname,
                                "round": r_idx + 1,
                                "status": status,
                                "detected": detected,
                                "reason": reason,
                                "duration_s": res.duration_s,
                                "usage": res.usage,
                                "skill_load_evidence": skill_load_meta,
                            })

    metrics = compute_bench_metrics(hits, invalid_runs_by_arm=invalid_by_arm)
    total_invalid = sum(invalid_by_arm.values())
    all_complete = total_invalid == 0 and all(v.get("status") == "complete" for v in metrics["arms"].values())
    report: Dict[str, Any] = {
        "ok": all_complete,
        "status": "complete" if all_complete else "incomplete",
        "exit_code": 0 if all_complete else 2,
        "schema": "qsf/bench-report@1",
        "split": split,
        "repeat": repeat,
        "bugs_evaluated": [b["id"] for b in bug_defs],
        "invalid_runs": total_invalid,
        "metrics": metrics,
        "runs": runs_log,
    }
    if frozen_meta is not None:
        report["frozen_skill"] = frozen_meta
    return report
