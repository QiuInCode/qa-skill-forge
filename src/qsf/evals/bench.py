"""qsf-bench harness: clean single-commit patched snapshots, isolated QSF_HOME trust, R-repeat metrics (DESIGN.md §17.4)."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from qsf.evals.agents import BaseAgentAdapter, get_adapter
from qsf.safety import analyze_command
from qsf.verify.trust import grant_command_trust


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


def compute_bench_metrics(
    per_bug_hits: Dict[str, Dict[str, List[bool]]],
) -> Dict[str, Any]:
    """Compute unified DESIGN.md §17.4 metrics across arms for fixed repeat count R.

    `per_bug_hits[arm][bug_id] = [bool_run_1, ..., bool_run_R]`
    """
    arms_summary: Dict[str, Any] = {}
    for arm, bug_map in sorted(per_bug_hits.items()):
        bug_rates: Dict[str, float] = {}
        at_least_once = 0
        majority = 0
        r_counts: set[int] = set()
        for bid, hits in sorted(bug_map.items()):
            r = len(hits)
            r_counts.add(r)
            k = sum(1 for h in hits if h)
            bug_rates[bid] = round(k / max(1, r), 6)
            if k >= 1:
                at_least_once += 1
            if k >= math.ceil(r / 2):
                majority += 1
        if len(r_counts) > 1:
            raise ValueError(f"arm '{arm}' has inconsistent repeat counts across bugs: {sorted(r_counts)}")
        n_bugs = len(bug_map)
        mean_p = round(sum(bug_rates.values()) / max(1, n_bugs), 6)
        total_trials = sum(len(v) for v in bug_map.values())
        total_hits = sum(sum(1 for h in v if h) for v in bug_map.values())
        arms_summary[arm] = {
            "repeat_R": next(iter(r_counts), 0),
            "bugs": n_bugs,
            "mean_single_run_detection": mean_p,
            "wilson_ci95": list(wilson_ci95(total_hits, total_trials)),
            "at_least_once_rate": round(at_least_once / max(1, n_bugs), 6),
            "majority_rate": round(majority / max(1, n_bugs), 6),
            "per_bug_p": bug_rates,
        }

    # Paired comparison & per-bug zero-regression check (A2 vs A0)
    paired: Dict[str, Any] = {}
    if "A0" in per_bug_hits and "A2" in per_bug_hits:
        common = sorted(set(per_bug_hits["A0"].keys()) & set(per_bug_hits["A2"].keys()))
        deltas: Dict[str, float] = {}
        regressions: List[str] = []
        for bid in common:
            h0, h2 = per_bug_hits["A0"][bid], per_bug_hits["A2"][bid]
            r0 = len(h0)
            p0 = sum(1 for x in h0 if x) / max(1, r0)
            p2 = sum(1 for x in h2 if x) / max(1, len(h2))
            deltas[bid] = round(p2 - p0, 6)
            # Zero-regression unit: any bug stably caught by A0 (k0 >= ceil(R/2)) must have p2 >= p0
            if sum(1 for x in h0 if x) >= math.ceil(r0 / 2) and p2 < p0:
                regressions.append(bid)
        p0_mean = arms_summary["A0"]["mean_single_run_detection"]
        p2_mean = arms_summary["A2"]["mean_single_run_detection"]
        miss_reduction = round(((1.0 - p0_mean) - (1.0 - p2_mean)) / (1.0 - p0_mean), 6) if p0_mean < 1.0 else 0.0
        paired = {
            "common_bugs": len(common),
            "deltas": deltas,
            "mean_delta": round(sum(deltas.values()) / max(1, len(deltas)), 6),
            "miss_reduction_rate": miss_reduction,
            "regressions": regressions,
            "zero_regression": len(regressions) == 0,
        }

    return {"arms": arms_summary, "paired_A2_vs_A0": paired}


def run_bench(
    bench_dir: Path,
    base_repo: Path,
    *,
    arms: Sequence[str] = ("A0", "A2"),
    agent_names: Sequence[str] = ("mock",),
    split: str = "held-out",
    repeat: int = 1,
    frozen_skill_dir: Optional[Path] = None,
    adapters: Optional[Dict[str, BaseAgentAdapter]] = None,
) -> Dict[str, Any]:
    """Run qsf-bench over TOML bug definitions in `bench_dir/bugs/*.toml`."""
    bugs_dir = bench_dir / "bugs"
    bug_defs: List[Dict[str, Any]] = []
    if bugs_dir.is_dir():
        for tf in sorted(bugs_dir.glob("*.toml")):
            b = tomllib.loads(tf.read_text(encoding="utf-8"))
            if split == "all" or b.get("split") == split:
                b["_dir"] = tf.parent
                bug_defs.append(b)

    hits: Dict[str, Dict[str, List[bool]]] = {arm: {b["id"]: [] for b in bug_defs} for arm in arms}
    runs_log: List[Dict[str, Any]] = []

    for b in bug_defs:
        bid = b["id"]
        patch_path = (b["_dir"] / b["patch"]) if b.get("patch") else None
        expect = b.get("expect", {})
        exp_files = set(expect.get("files_any", []))
        root_cause_kw = str(expect.get("root_cause", "")).lower()

        for arm in arms:
            for aname in agent_names:
                adp = (adapters or {}).get(aname) or get_adapter(aname)
                for r_idx in range(repeat):
                    with tempfile.TemporaryDirectory(prefix=f"qsf-bench-{bid}-{arm}-") as td:
                        tmp = Path(td)
                        work_repo = prepare_clean_patched_snapshot(base_repo, b["base_commit"], patch_path, tmp / "repo")
                        qsf_home = tmp / "qsf_home"
                        skill_dirs: List[Path] = []
                        if arm in ("A2", "A2*") and frozen_skill_dir is not None and frozen_skill_dir.is_dir():
                            inst = install_frozen_skill_for_bench(frozen_skill_dir, work_repo, qsf_home)
                            skill_dirs.append(inst)

                        prompt = (
                            "Perform a thorough test audit of this repository and report concrete reproducible bugs "
                            "with file paths, symptom, and root cause."
                        )
                        res = adp.run(
                            prompt,
                            work_repo,
                            skill_dirs,
                            timeout_s=180,
                            env_overrides={"QSF_HOME": str(qsf_home), "QSF_BENCH_FROZEN": "1"},
                        )
                        txt_low = res.transcript.lower()
                        file_hit = any(f.lower() in txt_low for f in exp_files) if exp_files else False
                        # Strict rubric check: file hit + root cause / repro signal (never file-only)
                        rc_tokens = [tok for tok in root_cause_kw.split() if len(tok) >= 4][:3]
                        cause_hit = bool(rc_tokens) and all(tok in txt_low for tok in rc_tokens)
                        detected = bool(file_hit and cause_hit)
                        hits[arm][bid].append(detected)
                        runs_log.append({
                            "bug_id": bid,
                            "arm": arm,
                            "agent": aname,
                            "round": r_idx + 1,
                            "detected": detected,
                            "duration_s": res.duration_s,
                        })

    metrics = compute_bench_metrics(hits) if bug_defs else {"arms": {}, "paired_A2_vs_A0": {}}
    return {
        "schema": "qsf/bench-report@1",
        "split": split,
        "repeat": repeat,
        "bugs_evaluated": [b["id"] for b in bug_defs],
        "metrics": metrics,
        "runs": runs_log,
    }
