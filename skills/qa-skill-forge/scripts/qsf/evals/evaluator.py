"""S6 Evaluator: full lint + consistency bound to staging_sha256, retry cap, optional trigger/behavior evals (DESIGN.md §7.9)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from qsf.conductor import load_state, save_state
from qsf.evals.agents import BaseAgentAdapter, get_adapter
from qsf.lint import lint_skill
from qsf.runtime_eval import compute_staging_sha256

MAX_EVAL_RETRIES = 3


def run_stage_eval(
    repo_root: str | Path,
    *,
    run_trigger: bool = False,
    run_behavior: bool = False,
    agent_name: Optional[str] = None,
    adapter: Optional[BaseAgentAdapter] = None,
) -> Dict[str, Any]:
    """Run S6 eval on `.qsf/skill-staging/<skill_name>/`, bind results to `staging_sha256`, and advance state."""
    root = Path(repo_root).resolve()
    state = load_state(root)
    skill_name = state["skill_name"]
    staging = root / ".qsf" / "skill-staging" / skill_name
    if not staging.is_dir():
        return {"ok": False, "exit_code": 1, "errors": [f"staging directory missing: {staging}"]}

    live_sha = compute_staging_sha256(staging)
    profile_path = root / ".qsf" / "profile.json"
    rep = lint_skill(
        staging,
        spec_only=False,
        repo_root=root,
        profile_path=profile_path if profile_path.is_file() else None,
    )

    trigger_result: Optional[Dict[str, Any]] = None
    behavior_result: Optional[Dict[str, Any]] = None

    if run_trigger or run_behavior:
        adp = adapter or (get_adapter(agent_name) if agent_name else None)
        if adp is not None and adp.is_available():
            if run_trigger:
                trig_path = staging / "evals" / "trigger_evals.json"
                if trig_path.is_file():
                    tdata = json.loads(trig_path.read_text(encoding="utf-8"))
                    correct = 0
                    total = 0
                    for p in tdata.get("should_trigger", []):
                        res = adp.run(p, root, [staging], timeout_s=60)
                        total += 1
                        if skill_name in res.transcript or "SKILL.md" in res.transcript or "qsf_rt" in res.transcript:
                            correct += 1
                    for p in tdata.get("should_not_trigger", []):
                        res = adp.run(p, root, [staging], timeout_s=60)
                        total += 1
                        if skill_name not in res.transcript and "qsf_rt" not in res.transcript:
                            correct += 1
                    acc = round(correct / max(1, total), 4)
                    trigger_result = {"total": total, "correct": correct, "accuracy": acc, "pass": acc >= 0.9}
            if run_behavior:
                tasks_path = staging / "evals" / "tasks.json"
                if tasks_path.is_file():
                    tasks = json.loads(tasks_path.read_text(encoding="utf-8")).get("tasks", [])[:2]
                    runs: List[Dict[str, Any]] = []
                    for t in tasks:
                        res = adp.run(t["prompt"], root, [staging], timeout_s=120)
                        runs.append({"task_id": t["id"], "exit_code": res.exit_code, "duration_s": res.duration_s})
                    behavior_result = {"runs": runs, "pass": all(r["exit_code"] == 0 for r in runs)}

    state["staging_sha256"] = live_sha
    state["lint_state"] = {
        "staging_sha256": live_sha,
        "ok": rep.ok,
        "errors": rep.error_count,
        "warnings": rep.warn_count,
        "issues": rep.to_dict()["issues"],
    }

    if rep.error_count > 0:
        retries = int(state.get("eval_retries", 0)) + 1
        state["eval_retries"] = retries
        # Retry up to 3 rounds back to emit; after 3 rounds enter h2 for diagnostic presentation (install still hard-blocks!)
        state["stage"] = "emit" if retries < MAX_EVAL_RETRIES else "h2"
        state["h2_approval"] = None
    else:
        state["stage"] = "h2"

    save_state(root, state)

    eval_report = {
        "schema": "qsf/eval-report@1",
        "staging_sha256": live_sha,
        "lint": rep.to_dict(),
        "trigger": trigger_result,
        "behavior": behavior_result,
        "eval_retries": state.get("eval_retries", 0),
        "next_stage": state["stage"],
    }
    (root / ".qsf" / "eval.json").write_text(json.dumps(eval_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "ok": rep.ok,
        "exit_code": 0 if rep.ok else 2,
        **eval_report,
    }
