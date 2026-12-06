"""Tests for GTP solvability/sim/Wilson CI, qsf-bench harness, and zero-install meta-skill CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qsf.evals import MockAgentAdapter, compute_bench_metrics, install_frozen_skill_for_bench, make_verified_skill_load_event, prepare_clean_patched_snapshot, run_bench
from qsf.runtime.qsf_gtp import gtp_sim, gtp_solve, wilson_ci95

ROOT = Path(__file__).resolve().parents[1]

_GTP_SOLVABLE_ADAPTER = """
import json, sys
pos = 0
GOAL = 3
for line in sys.stdin:
    req = json.loads(line)
    op = req["op"]
    if op == "hello":
        out = {"ok": True, "gtp": 1, "game": "line", "deterministic": True, "caps": ["reset", "actions", "step", "state_key", "save", "load"]}
    elif op == "reset":
        pos = 0
        out = {"ok": True, "obs": {"pos": pos}, "state_key": f"p:{pos}", "outcome": "ongoing"}
    elif op == "actions":
        acts = [{"id": "fwd", "cost": 1}]
        if pos > 0:
            acts.append({"id": "back", "cost": 1})
        out = {"ok": True, "actions": acts}
    elif op == "step":
        if req["action"] == "fwd":
            pos += 1
        elif req["action"] == "back":
            pos = max(0, pos - 1)
        win = (pos >= GOAL)
        out = {"ok": True, "obs": {"pos": pos}, "state_key": f"p:{pos}", "outcome": "win" if win else "ongoing", "terminal": win, "events": [req["action"]]}
    elif op == "save":
        out = {"ok": True, "blob": str(pos)}
    elif op == "load":
        pos = int(req["blob"])
        out = {"ok": True}
    else:
        out = {"ok": False}
    print(json.dumps(out), flush=True)
"""

_GTP_UNSOLVABLE_ADAPTER = """
import json, sys
pos = 0
for line in sys.stdin:
    req = json.loads(line)
    op = req["op"]
    if op == "hello":
        out = {"ok": True, "gtp": 1, "game": "trap", "deterministic": True, "caps": ["reset", "actions", "step", "state_key", "save", "load"]}
    elif op == "reset":
        pos = 0
        out = {"ok": True, "obs": {"pos": pos}, "state_key": f"p:{pos}", "outcome": "ongoing"}
    elif op == "actions":
        acts = [{"id": "step", "cost": 1}] if pos < 2 else []
        out = {"ok": True, "actions": acts}
    elif op == "step":
        pos = min(2, pos + 1)
        out = {"ok": True, "obs": {"pos": pos}, "state_key": f"p:{pos}", "outcome": "ongoing", "terminal": False, "events": ["step"]}
    elif op == "save":
        out = {"ok": True, "blob": str(pos)}
    elif op == "load":
        pos = int(req["blob"])
        out = {"ok": True}
    else:
        out = {"ok": False}
    print(json.dumps(out), flush=True)
"""


class TestGTPAndBench(unittest.TestCase):
    def test_gtp_exact_shortest_unsolvable_cap_unknown_and_wilson_sim(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            sol_script = d / "sol.py"
            unsol_script = d / "unsol.py"
            sol_script.write_text(_GTP_SOLVABLE_ADAPTER, encoding="utf-8")
            unsol_script.write_text(_GTP_UNSOLVABLE_ADAPTER, encoding="utf-8")

            # 1. Exact shortest path (3 steps)
            r_sol = gtp_solve(f"{sys.executable} {sol_script}", d, max_nodes=100, max_depth=10)
            self.assertEqual(r_sol["status"], "solvable")
            self.assertEqual(r_sol["bound_kind"], "exact_shortest")
            self.assertEqual(r_sol["length"], 3)

            # 2. Exhaustively unsolvable finite graph with dead end
            r_unsol = gtp_solve(f"{sys.executable} {unsol_script}", d, max_nodes=100, max_depth=10)
            self.assertEqual(r_unsol["status"], "unsolvable")
            self.assertGreaterEqual(r_unsol["dead_ends"], 1)

            # 3. Node cap reached -> MUST return unknown, NEVER falsely unsolvable!
            r_cap = gtp_solve(f"{sys.executable} {unsol_script}", d, max_nodes=1, max_depth=10)
            self.assertEqual(r_cap["status"], "unknown")

            # 4. Persona sim + Wilson 95% CI + threshold verdict
            sim_r = gtp_sim(f"{sys.executable} {sol_script}", d, persona="greedy", runs=20, max_steps=10, threshold_op=">=", threshold_val=0.8)
            self.assertEqual(sim_r["wins"], 20)
            self.assertEqual(sim_r["threshold_verdict"], "pass")
            lo, hi = wilson_ci95(20, 20)
            self.assertGreater(lo, 0.83)
            self.assertEqual(hi, 1.0)

    def test_bench_clean_snapshot_trust_isolation_and_r_repeat_metrics(self) -> None:
        # 1. Per-bug R-repeat mean & zero-regression check (DESIGN.md §17.4)
        metrics = compute_bench_metrics({
            "A0": {"B1": [True, True, False], "B2": [False, False, False]},
            "A2": {"B1": [True, True, True], "B2": [True, False, False]},
        })
        # B2 caught 1/3 -> p_b = 0.333333 (NOT 1.0!); A2 mean = (1.0 + 0.333333) / 2 = 0.666667
        self.assertAlmostEqual(metrics["arms"]["A2"]["per_bug_p"]["B2"], 1 / 3, places=5)
        self.assertAlmostEqual(metrics["arms"]["A2"]["mean_single_run_detection"], 2 / 3, places=5)
        self.assertTrue(metrics["paired_A2_vs_A0"]["zero_regression"])
        self.assertGreater(metrics["paired_A2_vs_A0"]["miss_reduction_rate"], 0.4)

        # Regression detected if A2 drops below stably-caught A0 bug
        reg = compute_bench_metrics({
            "A0": {"B1": [True, True, False]},
            "A2": {"B1": [True, False, False]},
        })
        self.assertFalse(reg["paired_A2_vs_A0"]["zero_regression"])
        self.assertEqual(reg["paired_A2_vs_A0"]["regressions"], ["B1"])

        # 2. Clean single-commit patched snapshot + evals stripped + isolated QSF_HOME trust
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_repo = root / "base"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            subprocess.check_call(["git", "init", "-q"], cwd=str(base_repo))
            subprocess.check_call(["git", "config", "user.email", "t@t"], cwd=str(base_repo))
            subprocess.check_call(["git", "config", "user.name", "QSF Test"], cwd=str(base_repo))
            subprocess.check_call(["git", "add", "-A"], cwd=str(base_repo))
            subprocess.check_call(["git", "commit", "-q", "-m", "c1"], cwd=str(base_repo))
            (base_repo / "README.md").write_text("# Demo\n", encoding="utf-8")
            subprocess.check_call(["git", "add", "-A"], cwd=str(base_repo))
            subprocess.check_call(["git", "commit", "-q", "-m", "c2"], cwd=str(base_repo))
            base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(base_repo), text=True).strip()

            patch = root / "bug.patch"
            patch.write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")

            snap_repo = prepare_clean_patched_snapshot(base_repo, base_sha, patch, root / "snap")
            commit_cnt = int(subprocess.check_output(["git", "rev-list", "--count", "HEAD"], cwd=str(snap_repo), text=True).strip())
            self.assertEqual(commit_cnt, 1)  # Prior commit history completely erased!
            self.assertEqual((snap_repo / "app.py").read_text(encoding="utf-8"), "VALUE = 19\n")

            # Frozen skill installation strips evals/ and writes trust only to temp qsf_home
            frozen = root / "demo-testing"
            (frozen / "evals").mkdir(parents=True)
            (frozen / "SKILL.md").write_text(
                "---\nname: \"demo-testing\"\ndescription: \"Tests demo-testing core behavior. Use when testing demo.\"\n---\n\n"
                "# demo-testing\n\n## Red lines\n- No destructive operations.\n",
                encoding="utf-8",
            )
            (frozen / "evals" / "secret.json").write_text("{}", encoding="utf-8")
            (frozen / "manifest.json").write_text(json.dumps({"commands": [{"id": "cmd-01", "cmd": "python3 -m unittest", "cwd": ".", "env_vars": {}}]}), encoding="utf-8")

            bench_home = root / "bench_qsf_home"
            inst = install_frozen_skill_for_bench(frozen, snap_repo, bench_home)
            self.assertFalse((inst / "evals").exists())
            self.assertTrue((bench_home / "trust.json").is_file())

            # Full run_bench with trusted evaluator verify_cmd and mock adapter emitting verifiable load event
            bdir = root / "bench_case"
            (bdir / "bugs").mkdir(parents=True)
            (bdir / "bugs" / "B-01.patch").write_text(patch.read_text(encoding="utf-8"), encoding="utf-8")
            (bdir / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward nineteen instead twenty"\n',
                encoding="utf-8",
            )
            mock_adp = MockAgentAdapter(
                lambda p, cwd, sdirs: {
                    "transcript": json.dumps({
                        "title": "VALUE off by one",
                        "files": ["app.py"],
                        "symptom": "reward returns nineteen instead of twenty",
                        "root_cause": "app.VALUE returns nineteen instead of twenty",
                        "repro": ["python3 -m unittest discover -s tests -v"],
                    }),
                    "loaded_skill_events": [make_verified_skill_load_event(d) for d in sdirs],
                } if sdirs else json.dumps({
                    "title": "Clean audit",
                    "files": ["app.py"],
                    "symptom": "No defect found; reward nineteen did not occur",
                    "root_cause": "none",
                    "repro": [],
                    "status": "no_bug",
                })
            )
            rep = run_bench(bdir, base_repo, arms=("A0", "A2"), agent_names=("mock",), split="held-out", repeat=2, frozen_skill_dir=frozen, adapters={"mock": mock_adp})
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["status"], "complete")
            self.assertEqual(rep["metrics"]["arms"]["A0"]["mean_single_run_detection"], 0.0)
            self.assertEqual(rep["metrics"]["arms"]["A2"]["mean_single_run_detection"], 1.0)
            self.assertEqual(rep["frozen_skill"]["name"], "demo-testing")
            a2_runs = [r for r in rep["runs"] if r["arm"] == "A2"]
            self.assertTrue(all(r["skill_load_evidence"]["evals_stripped"] for r in a2_runs))
            self.assertTrue(all(r["skill_load_evidence"]["verified_skill_loaded"] for r in a2_runs))
            self.assertTrue(all(r["skill_load_evidence"]["host_evidence"]["verified_loaded_skills"] == ["demo-testing"] for r in a2_runs))

    def test_zero_install_meta_skill_cli(self) -> None:
        shim = ROOT / "skills" / "qa-skill-forge" / "scripts" / "qsf.py"
        out = subprocess.check_output([sys.executable, str(shim), "doctor", "--json"], text=True)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["schemas_ok"], 10)
        self.assertGreaterEqual(data["kb_tomls_ok"], 8)


if __name__ == "__main__":
    unittest.main()
