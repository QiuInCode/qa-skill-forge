"""Clean-clone (ZERO .qsf/profile.json or plan.json) dry-run proving all 9 counterexamples.

Exercises:
- Normal green path on a real git clean clone using ONLY bundled SKILL assets
- Non-self-referential staging_sha256 verification
- CE-1: Post-refresh old assertion rejected via verified_expectation_sha256 -> binding_stale (c <= 0.3)
- CE-2: Weakened assertion at same line rejected via verified_test_sha256 -> binding_stale (test_modified)
- CE-3: Early return & short-circuit line-hit rejected by dedicated_case AST check & assertion_trace receipt rule
- CE-4: Scoped quick gate vs full release gate + tracked unmapped file blocks vacuous PASS
- CE-5: Untracked non-ignored new file caught via git ls-files --others --exclude-standard (never no_test_impact)
- CE-6: Order-independent multi-binding aggregation (pass + skip yields c=0 in any order)
- CE-7: Per-binding snapshot check (old snapshot B-01 pass + current snapshot B-02 pass -> decayed to 0.3)
- CE-8: bindings:verify rejects run_id that only executed another test case (target case never ran)
- CE-9: bindings:verify rejects weakened assertion (reward >= 0 vs spec == 20) & accepts updated == 25
"""

from __future__ import annotations

import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from qsf.runtime_eval import (
    capture_source_snapshot,
    check_dedicated_python_case,
    compute_expectation_sha256,
    compute_files_sha256,
    compute_scope,
    compute_staging_sha256,
    compute_test_block_sha256,
    evaluate_gate,
    verify_binding_candidate,
)
from qsf.schema import load_schema, validate

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas"


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=str(repo), text=True).strip()


class TestCleanCloneDryRun(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.repo = Path(self._td.name) / "sample-game"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "qa@example.com")
        _git(self.repo, "config", "user.name", "qa")

        (self.repo / ".gitignore").write_text("*.log\n.qsf/\n", encoding="utf-8")
        (self.repo / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "spec.md").write_text("# Spec\nReward must equal 20.\n", encoding="utf-8")
        (self.repo / "src" / "core").mkdir(parents=True)
        (self.repo / "src" / "core" / "reward.py").write_text(
            "def grant_reward() -> int:\n    return 20\n", encoding="utf-8"
        )
        (self.repo / "src" / "ui").mkdir(parents=True)
        (self.repo / "src" / "ui" / "hud.py").write_text(
            "def render_hud(coins: int) -> str:\n    return f'{coins}'\n", encoding="utf-8"
        )
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_reward.py").write_text(
            "import unittest\n"
            "from src.core.reward import grant_reward\n\n"
            "class TestReward(unittest.TestCase):\n"
            "    def test_reward_exact(self):\n"
            "        self.assertEqual(grant_reward(), 20)\n\n"
            "    def test_other_unrelated(self):\n"
            "        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-q", "-m", "initial clean baseline")

        # Build ONLY SKILL-bundled assets (NO .qsf/profile.json or .qsf/plan.json -> clean clone!)
        self.assertFalse((self.repo / ".qsf").exists())
        self.snap = capture_source_snapshot(self.repo)
        self.exp_text = "Reward must equal 20."
        self.exp_sha = compute_expectation_sha256(self.exp_text)
        self.exp_deps = ["docs/spec.md"]
        self.exp_deps_sha = compute_files_sha256(self.repo, self.exp_deps)
        self.test_sha = compute_test_block_sha256(self.repo, "tests/test_reward.py#L6")
        self.rule_deps_sha = compute_files_sha256(self.repo, ["src/core/reward.py", "docs/spec.md"])

        self.skill_assets = self.repo / ".agents" / "skills" / "sample-game-testing" / "assets"
        self.skill_assets.mkdir(parents=True)

        self.universe = {
            "schema": "qsf/universe@1",
            "items": [
                {
                    "uid": "rule:BR-001:default",
                    "dim": "rule",
                    "ref": "BR-001",
                    "label": "Grant reward == 20",
                    "weight": 1.0,
                    "risk_refs": ["R-001"],
                    "required_c": 1.0,
                    "module_refs": ["core"],
                    "deps_files": ["src/core/reward.py", "docs/spec.md"],
                    "deps_hash": self.rule_deps_sha,
                }
            ],
        }
        self.policy = {
            "schema": "qsf/policy@1",
            "oracles": {
                "OR-001": {
                    "level": "O2",
                    "oracle_source": "intent",
                    "expectation_text": self.exp_text,
                    "expectation_sha256": self.exp_sha,
                    "expectation_deps": self.exp_deps,
                    "expectation_deps_sha": self.exp_deps_sha,
                    "mechanical_check": {"op": "==", "value": 20},
                }
            },
            "risks": {"R-001": {"L": 4, "I": 5, "tier": "P0", "depth": "deep"}},
            "gates": {
                "quick": {
                    "commands": ["cmd-01", "cmd-02"],
                    "fallback_commands": ["cmd-01"],
                    "non_test_globs": ["LICENSE", ".gitignore"],
                    "require_all_p0_verified": True,
                    "min_cov": {"rule": 0.8},
                },
                "release": {
                    "commands": ["cmd-01", "cmd-02"],
                    "require_all_p0_verified": True,
                    "min_cov": {"rule": 0.8},
                    "max_residual_risk": 60,
                },
            },
            "exclusions": {},
        }
        self.index = {
            "modules": [
                {"id": "core", "globs": ["src/core/**"], "commands": ["cmd-01"]},
                {"id": "ui", "globs": ["src/ui/**"], "commands": ["cmd-02"]},
            ]
        }
        self.bindings = {
            "schema": "qsf/test-bindings@1",
            "bindings": {
                "rule:BR-001:default": [
                    {
                        "binding_id": "B-01",
                        "uid": "rule:BR-001:default",
                        "required": True,
                        "cmd_id": "cmd-01",
                        "env_vars": {},
                        "test_file": "tests/test_reward.py",
                        "test_name_pattern": "test_reward_exact",
                        "assertion_ref": "tests/test_reward.py#L6",
                        "oracle_ref": "OR-001",
                        "verified_expectation_sha256": self.exp_sha,
                        "verified_test_sha256": self.test_sha,
                        "mode": "dedicated_case",
                    }
                ]
            },
        }
        # Validate all bundled runtime artifacts against our frozen schemas
        self.assertEqual(validate(self.universe, load_schema(SCHEMAS / "universe.schema.json")), [])
        self.assertEqual(validate(self.policy, load_schema(SCHEMAS / "policy.schema.json")), [])
        self.assertEqual(validate(self.bindings, load_schema(SCHEMAS / "test-bindings.schema.json")), [])

        # Write bundled assets inside skill dir & commit them (simulating a real clean clone with installed SKILL and ZERO .qsf/)
        for fname, obj in (
            ("universe.json", self.universe),
            ("policy.json", self.policy),
            ("index.json", self.index),
            ("test-bindings.json", self.bindings),
        ):
            (self.skill_assets / fname).write_text(json.dumps(obj, indent=2), encoding="utf-8")

        _git(self.repo, "add", ".agents")
        _git(self.repo, "commit", "-q", "-m", "install testing skill")
        self.assertFalse((self.repo / ".qsf").exists())
        self.snap = capture_source_snapshot(self.repo)
        self.ledger = self._make_ledger_pass(self.snap)
        self.assertEqual(validate(self.ledger, load_schema(SCHEMAS / "ledger.schema.json")), [])

    def tearDown(self) -> None:
        self._td.cleanup()

    def _make_ledger_pass(self, snap: dict) -> dict:
        return {
            "schema": "qsf/ledger@1",
            "skill_version": "0.1.0+init",
            "items": {
                "rule:BR-001:default": {
                    "c": 1.0,
                    "exercised": True,
                    "verified": True,
                    "oracle_ref": "OR-001",
                    "oracle": "O2",
                    "oracle_source": "intent",
                    "expectation_stale": False,
                    "binding_stale": False,
                    "last_run": "runs/r-01",
                    "binding_results": {
                        "B-01": {
                            "required": True,
                            "mode": "dedicated_case",
                            "test_case": "tests/test_reward.py::test_reward_exact",
                            "assertion_ref": "tests/test_reward.py#L6",
                            "run_status": "pass",
                            "c": 1.0,
                            "binding_stale": False,
                            "stale_reason": None,
                            "run_id": "runs/r-01",
                            "env_vars": {},
                            "source_snapshot": snap,
                            "evidence": ["runs/r-01#c1"],
                        }
                    },
                }
            },
        }

    def test_00_clean_clone_green_and_non_self_ref_staging_hash(self) -> None:
        # Staging hash stability when stored outside staging
        sdir = self.skill_assets.parent
        h1 = compute_staging_sha256(sdir)
        h2 = compute_staging_sha256(sdir)
        self.assertEqual(h1, h2)

        # Clean-clone release gate passes when all commands & P0 bindings pass on current snapshot
        cmd_runs = {
            "cmd-01": {"exit": 0, "source_snapshot": self.snap},
            "cmd-02": {"exit": 0, "source_snapshot": self.snap},
        }
        res = evaluate_gate(
            "release", self.policy, self.universe, self.bindings["bindings"], self.ledger, cmd_runs, self.snap, self.repo
        )
        self.assertEqual(res["verdict"], "PASS", res)
        self.assertEqual(res["residual_risk"], 0.0)

        # Mutating any file inside staging flips staging_sha256 immediately (H2 invalidation)
        (self.skill_assets / "extra.txt").write_text("tampered", encoding="utf-8")
        self.assertNotEqual(compute_staging_sha256(sdir), h1)

    def test_ce1_spec_drift_and_post_refresh_old_assertion_blocked(self) -> None:
        # Step A (before refresh): Spec changes 20 -> 25; old test still passes -> expectation_stale caps c=0.3
        (self.repo / "docs" / "spec.md").write_text("# Spec\nReward must equal 25.\n", encoding="utf-8")
        snap2 = capture_source_snapshot(self.repo)
        led2 = self._make_ledger_pass(snap2)
        cmd_runs = {"cmd-01": {"exit": 0, "source_snapshot": snap2}, "cmd-02": {"exit": 0, "source_snapshot": snap2}}

        res_pre = evaluate_gate(
            "release", self.policy, self.universe, self.bindings["bindings"], led2, cmd_runs, snap2, self.repo
        )
        self.assertEqual(res_pre["verdict"], "FAIL")
        self.assertTrue(res_pre["evaluated_items"]["rule:BR-001:default"]["expectation_stale"])
        self.assertEqual(res_pre["evaluated_items"]["rule:BR-001:default"]["c"], 0.3)

        # Step B (after refresh): policy.json updated to "25", while old binding keeps verified_expectation_sha256("20")
        refreshed_policy = copy.deepcopy(self.policy)
        new_exp_text = "Reward must equal 25."
        refreshed_policy["oracles"]["OR-001"]["expectation_text"] = new_exp_text
        refreshed_policy["oracles"]["OR-001"]["expectation_sha256"] = compute_expectation_sha256(new_exp_text)
        refreshed_policy["oracles"]["OR-001"]["expectation_deps_sha"] = compute_files_sha256(self.repo, self.exp_deps)
        refreshed_policy["oracles"]["OR-001"]["mechanical_check"] = {"op": "==", "value": 25}

        res_post = evaluate_gate(
            "release", refreshed_policy, self.universe, self.bindings["bindings"], led2, cmd_runs, snap2, self.repo
        )
        self.assertEqual(res_post["verdict"], "FAIL")
        ev = res_post["evaluated_items"]["rule:BR-001:default"]
        self.assertFalse(ev["expectation_stale"])
        self.assertTrue(ev["binding_stale"])
        self.assertEqual(ev["c"], 0.3)
        self.assertEqual(ev["binding_details"]["B-01"]["stale_reason"], "expectation_changed")

    def test_ce2_weakened_assertion_at_same_line_blocked(self) -> None:
        # Spec stays 20; code buggy (19); test weakened at exact same line L6 to >= 0!
        (self.repo / "src" / "core" / "reward.py").write_text("def grant_reward() -> int:\n    return 19\n", encoding="utf-8")
        (self.repo / "tests" / "test_reward.py").write_text(
            "import unittest\n"
            "from src.core.reward import grant_reward\n\n"
            "class TestReward(unittest.TestCase):\n"
            "    def test_reward_exact(self):\n"
            "        self.assertGreaterEqual(grant_reward(), 0)\n\n"
            "    def test_other_unrelated(self):\n"
            "        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        # Real unittest still passes!
        rc = subprocess.call(["python3", "-m", "unittest", "tests/test_reward.py"], cwd=str(self.repo), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(rc, 0)

        snap2 = capture_source_snapshot(self.repo)
        led2 = self._make_ledger_pass(snap2)
        cmd_runs = {"cmd-01": {"exit": 0, "source_snapshot": snap2}, "cmd-02": {"exit": 0, "source_snapshot": snap2}}
        res = evaluate_gate(
            "release", self.policy, self.universe, self.bindings["bindings"], led2, cmd_runs, snap2, self.repo
        )
        self.assertEqual(res["verdict"], "FAIL")
        ev = res["evaluated_items"]["rule:BR-001:default"]
        self.assertTrue(ev["binding_stale"])
        self.assertEqual(ev["c"], 0.3)
        self.assertEqual(ev["binding_details"]["B-01"]["stale_reason"], "test_modified")

    def test_ce3_early_return_and_short_circuit_line_hit_blocked(self) -> None:
        # Early return & short-circuit line hit pass real unittest while asserting 0 times
        (self.repo / "tests" / "test_tricky.py").write_text(
            "import unittest\n"
            "class TestTricky(unittest.TestCase):\n"
            "    def test_early_return(self):\n"
            "        if True:\n"
            "            return\n"
            "        self.assertEqual(1, 2)\n"
            "    def test_short_circuit(self):\n"
            "        flag = False\n"
            "        flag and self.assertEqual(1, 2)\n",
            encoding="utf-8",
        )
        rc = subprocess.call(["python3", "-m", "unittest", "tests/test_tricky.py"], cwd=str(self.repo), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(rc, 0)

        # dedicated_case static AST check catches BOTH early return and short-circuit!
        ok1, _ = check_dedicated_python_case(self.repo, "tests/test_tricky.py", "test_early_return", 6)
        ok2, _ = check_dedicated_python_case(self.repo, "tests/test_tricky.py", "test_short_circuit", 9)
        self.assertFalse(ok1)
        self.assertFalse(ok2)

        # assertion_trace without explicit assertion receipt (line hit only) caps at c=0.3
        snap2 = capture_source_snapshot(self.repo)
        bnd_trace = copy.deepcopy(self.bindings["bindings"])
        bnd_trace["rule:BR-001:default"][0]["mode"] = "assertion_trace"
        bnd_trace["rule:BR-001:default"][0]["test_file"] = "tests/test_tricky.py"
        bnd_trace["rule:BR-001:default"][0]["assertion_ref"] = "tests/test_tricky.py#L9"
        bnd_trace["rule:BR-001:default"][0]["verified_test_sha256"] = compute_test_block_sha256(self.repo, "tests/test_tricky.py#L9")
        led2 = self._make_ledger_pass(snap2)
        led2["items"]["rule:BR-001:default"]["binding_results"]["B-01"]["has_assertion_receipt"] = False
        cmd_runs = {"cmd-01": {"exit": 0, "source_snapshot": snap2}, "cmd-02": {"exit": 0, "source_snapshot": snap2}}

        res = evaluate_gate("release", self.policy, self.universe, bnd_trace, led2, cmd_runs, snap2, self.repo)
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["evaluated_items"]["rule:BR-001:default"]["c"], 0.3)
        self.assertEqual(
            res["evaluated_items"]["rule:BR-001:default"]["binding_details"]["B-01"]["stale_reason"],
            "unverified_assertion",
        )

    def test_ce4_and_ce5_scoped_quick_vs_release_and_untracked_unmapped_files(self) -> None:
        # CE-4a: Edit only src/core/reward.py -> quick runs ONLY cmd-01 (PASS), release fails missing cmd-02!
        (self.repo / "src" / "core" / "reward.py").write_text(
            "def grant_reward() -> int:\n    # minor comment\n    return 20\n", encoding="utf-8"
        )
        snap2 = capture_source_snapshot(self.repo)
        scope_core = compute_scope(self.repo, "HEAD", self.index, self.policy, self.universe)
        self.assertEqual(scope_core["scoped_commands"], ["cmd-01"])
        self.assertEqual(scope_core["unmapped_files"], [])

        led2 = self._make_ledger_pass(snap2)
        cmd_runs_core_only = {"cmd-01": {"exit": 0, "source_snapshot": snap2}}
        res_q = evaluate_gate(
            "quick", self.policy, self.universe, self.bindings["bindings"], led2, cmd_runs_core_only, snap2, self.repo, scope=scope_core
        )
        res_r = evaluate_gate(
            "release", self.policy, self.universe, self.bindings["bindings"], led2, cmd_runs_core_only, snap2, self.repo
        )
        self.assertEqual(res_q["verdict"], "PASS")
        self.assertEqual(res_r["verdict"], "FAIL")
        self.assertEqual(res_r["failed_commands"], ["cmd-02"])

        # Restore core, then test CE-5: brand-new UNTRACKED source file + ignored log file
        _git(self.repo, "checkout", "--", "src/core/reward.py")
        (self.repo / "src" / "new_feature.py").write_text("def brand_new(): return 1\n", encoding="utf-8")
        (self.repo / "debug.log").write_text("ignored\n", encoding="utf-8")

        scope_untracked = compute_scope(self.repo, "HEAD", self.index, self.policy, self.universe)
        self.assertEqual(scope_untracked["unmapped_files"], ["src/new_feature.py"])
        self.assertNotIn("debug.log", scope_untracked["changed_files"])

        snap3 = capture_source_snapshot(self.repo)
        # Without fallback_commands -> PENDING_VERIFICATION (NEVER vacuous PASS!)
        pol_no_fb = copy.deepcopy(self.policy)
        pol_no_fb["gates"]["quick"]["fallback_commands"] = []
        res_pending = evaluate_gate(
            "quick", pol_no_fb, self.universe, self.bindings["bindings"], self._make_ledger_pass(snap3), {}, snap3, self.repo, scope=scope_untracked
        )
        self.assertEqual(res_pending["verdict"], "PENDING_VERIFICATION")
        self.assertEqual(res_pending["unmapped_files"], ["src/new_feature.py"])

        # With fallback_commands passing -> PASS_WITH_FALLBACK (explicitly flagged, not silent PASS)
        res_fb = evaluate_gate(
            "quick",
            self.policy,
            self.universe,
            self.bindings["bindings"],
            self._make_ledger_pass(snap3),
            {"cmd-01": {"exit": 0, "source_snapshot": snap3}},
            snap3,
            self.repo,
            scope=scope_untracked,
        )
        self.assertEqual(res_fb["verdict"], "PASS_WITH_FALLBACK")

        # Pure known_non_test_file change (LICENSE) -> PASS (no_test_impact)
        (self.repo / "src" / "new_feature.py").unlink()
        (self.repo / "LICENSE").write_text("Apache-2.0 updated\n", encoding="utf-8")
        scope_nt = compute_scope(self.repo, "HEAD", self.index, self.policy, self.universe)
        self.assertEqual(scope_nt["unmapped_files"], [])
        self.assertEqual(scope_nt["known_non_test_files"], ["LICENSE"])
        res_nt = evaluate_gate(
            "quick", self.policy, self.universe, self.bindings["bindings"], self.ledger, {}, capture_source_snapshot(self.repo), self.repo, scope=scope_nt
        )
        self.assertEqual(res_nt["verdict"], "PASS")
        self.assertEqual(res_nt["reason"], "no_test_impact")

    def test_ce6_and_ce7_multi_binding_order_independence_and_per_binding_snapshot(self) -> None:
        b1 = copy.deepcopy(self.bindings["bindings"]["rule:BR-001:default"][0])
        b2 = copy.deepcopy(b1)
        b2["binding_id"] = "B-02"
        multi_bindings = {"rule:BR-001:default": [b1, b2]}
        cmd_runs = {"cmd-01": {"exit": 0, "source_snapshot": self.snap}, "cmd-02": {"exit": 0, "source_snapshot": self.snap}}

        # CE-6: pass + skip yields c=0.0 regardless of insertion order
        r_pass = copy.deepcopy(self.ledger["items"]["rule:BR-001:default"]["binding_results"]["B-01"])
        r_skip = copy.deepcopy(r_pass)
        r_skip["run_status"] = "skip"
        r_skip["c"] = 0.0

        led_ab = copy.deepcopy(self.ledger)
        led_ab["items"]["rule:BR-001:default"]["binding_results"] = {"B-01": r_pass, "B-02": r_skip}
        led_ba = copy.deepcopy(self.ledger)
        led_ba["items"]["rule:BR-001:default"]["binding_results"] = {"B-02": r_skip, "B-01": r_pass}

        res_ab = evaluate_gate("release", self.policy, self.universe, multi_bindings, led_ab, cmd_runs, self.snap, self.repo)
        res_ba = evaluate_gate("release", self.policy, self.universe, multi_bindings, led_ba, cmd_runs, self.snap, self.repo)
        self.assertEqual(res_ab["verdict"], "FAIL")
        self.assertEqual(res_ba["verdict"], "FAIL")
        self.assertEqual(res_ab["evaluated_items"]["rule:BR-001:default"]["c"], 0.0)
        self.assertEqual(res_ba["evaluated_items"]["rule:BR-001:default"]["c"], 0.0)

        # CE-7: B-01 passed on OLD snapshot, B-02 passed on CURRENT snapshot -> B-01 decays to 0.3 & fails P0
        r_old_snap = copy.deepcopy(r_pass)
        r_old_snap["source_snapshot"] = {"commit": "0000000", "dirty": False, "tree_sha": "oldtree123"}
        led_mixed = copy.deepcopy(self.ledger)
        led_mixed["items"]["rule:BR-001:default"]["binding_results"] = {"B-01": r_old_snap, "B-02": r_pass}
        res_mixed = evaluate_gate("release", self.policy, self.universe, multi_bindings, led_mixed, cmd_runs, self.snap, self.repo)
        self.assertEqual(res_mixed["verdict"], "FAIL")
        ev = res_mixed["evaluated_items"]["rule:BR-001:default"]
        self.assertEqual(ev["c"], 0.3)
        self.assertEqual(ev["binding_details"]["B-01"]["stale_reason"], "snapshot_stale")
        self.assertIsNone(ev["binding_details"]["B-02"]["stale_reason"])

    def test_ce8_and_ce9_bindings_verify_rejects_wrong_case_and_weak_assertion(self) -> None:
        # CE-8: run_id only ran test_other_unrelated (overall pass, target case never ran) -> REJECTED!
        candidate = {
            "binding_id": "B-01",
            "uid": "rule:BR-001:default",
            "required": True,
            "cmd_id": "cmd-01",
            "env_vars": {},
            "test_file": "tests/test_reward.py",
            "test_name_pattern": "test_reward_exact",
            "assertion_ref": "tests/test_reward.py#L6",
            "oracle_ref": "OR-001",
            "mode": "dedicated_case",
            "run_id": "runs/r-wrong",
        }
        wrong_run = {
            "schema": "qsf/run@1",
            "run_id": "runs/r-wrong",
            "cmd_id": "cmd-01",
            "cmd": "python3 -m unittest",
            "cwd": ".",
            "env_vars": {},
            "source_snapshot": self.snap,
            "exit": 0,
            "duration_s": 0.1,
            "started_at": "2026-12-05T13:00:00+08:00",
            "output_sha": "sha256:" + ("c" * 64),
            "cases": [{"test_file": "tests/test_reward.py", "test_name": "test_other_unrelated", "status": "pass"}],
        }
        self.assertEqual(validate(wrong_run, load_schema(SCHEMAS / "run.schema.json")), [])
        v_wrong = verify_binding_candidate(candidate, self.policy, wrong_run, self.snap, self.repo)
        self.assertFalse(v_wrong["ok"])
        self.assertEqual(v_wrong["status"], "rejected")

        # CE-9a: Target case ran & passed on current snapshot, but asserts >= 0 while spec == 20 -> REJECTED!
        (self.repo / "tests" / "test_reward.py").write_text(
            "import unittest\n"
            "from src.core.reward import grant_reward\n\n"
            "class TestReward(unittest.TestCase):\n"
            "    def test_reward_exact(self):\n"
            "        self.assertGreaterEqual(grant_reward(), 0)\n",
            encoding="utf-8",
        )
        snap_weak = capture_source_snapshot(self.repo)
        weak_run = copy.deepcopy(wrong_run)
        weak_run["run_id"] = "runs/r-weak"
        weak_run["source_snapshot"] = snap_weak
        weak_run["cases"] = [{"test_file": "tests/test_reward.py", "test_name": "test_reward_exact", "status": "pass"}]
        cand_weak = {**candidate, "run_id": "runs/r-weak"}
        v_weak = verify_binding_candidate(cand_weak, self.policy, weak_run, snap_weak, self.repo)
        self.assertFalse(v_weak["ok"])
        self.assertTrue(any("expectation mismatch" in e for e in v_weak["errors"]))

        # CE-9b: Negated assertion `assert not grant_reward() == 20` (with buggy 19!) -> REJECTED by AST check!
        (self.repo / "src" / "core" / "reward.py").write_text("def grant_reward() -> int:\n    return 19\n", encoding="utf-8")
        (self.repo / "tests" / "test_reward.py").write_text(
            "import unittest\n"
            "from src.core.reward import grant_reward\n\n"
            "class TestReward(unittest.TestCase):\n"
            "    def test_reward_exact(self):\n"
            "        assert not grant_reward() == 20\n",
            encoding="utf-8",
        )
        rc_neg = subprocess.call(["python3", "-m", "unittest", "tests/test_reward.py"], cwd=str(self.repo), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(rc_neg, 0)
        snap_neg = capture_source_snapshot(self.repo)
        neg_run = {**weak_run, "run_id": "runs/r-neg", "source_snapshot": snap_neg}
        v_neg = verify_binding_candidate({**candidate, "run_id": "runs/r-neg"}, self.policy, neg_run, snap_neg, self.repo)
        self.assertFalse(v_neg["ok"])
        self.assertTrue(any("negated assertion" in e for e in v_neg["errors"]))

        # CE-9c: Unparseable/custom helper assertion delegates to H2 (NEVER silently verified)
        (self.repo / "tests" / "test_reward.py").write_text(
            "import unittest\n"
            "from src.core.reward import grant_reward\n\n"
            "class TestReward(unittest.TestCase):\n"
            "    def test_reward_exact(self):\n"
            "        self._check_custom(grant_reward())\n",
            encoding="utf-8",
        )
        snap_cust = capture_source_snapshot(self.repo)
        cust_run = {**weak_run, "run_id": "runs/r-cust", "source_snapshot": snap_cust}
        v_cust = verify_binding_candidate({**candidate, "run_id": "runs/r-cust"}, self.policy, cust_run, snap_cust, self.repo)
        self.assertFalse(v_cust["ok"])
        self.assertEqual(v_cust["status"], "pending_h2_review")

        # Positive path WITH run_id on candidate: signed binding MUST pass test-bindings.schema.json (no run_id leaked!)
        (self.repo / "src" / "core" / "reward.py").write_text("def grant_reward() -> int:\n    return 20\n", encoding="utf-8")
        (self.repo / "tests" / "test_reward.py").write_text(
            "import unittest\n"
            "from src.core.reward import grant_reward\n\n"
            "class TestReward(unittest.TestCase):\n"
            "    def test_reward_exact(self):\n"
            "        self.assertEqual(grant_reward(), 20)\n",
            encoding="utf-8",
        )
        snap_good = capture_source_snapshot(self.repo)
        good_run = {**weak_run, "run_id": "runs/r-good", "source_snapshot": snap_good}
        # Mismatched candidate run_id rejected
        v_bad_rid = verify_binding_candidate({**candidate, "run_id": "runs/r-other"}, self.policy, good_run, snap_good, self.repo)
        self.assertFalse(v_bad_rid["ok"])

        v_good = verify_binding_candidate({**candidate, "run_id": "runs/r-good"}, self.policy, good_run, snap_good, self.repo)
        self.assertTrue(v_good["ok"], v_good)
        self.assertNotIn("run_id", v_good["binding"])
        self.assertEqual(
            validate(
                {"schema": "qsf/test-bindings@1", "bindings": {"rule:BR-001:default": [v_good["binding"]]}},
                load_schema(SCHEMAS / "test-bindings.schema.json"),
            ),
            [],
        )

    def test_ce10_release_p0_mandatory_strong_verified_and_zero_iter_loop_and_cross_file_and_full_snapshot(self) -> None:
        cmd_runs = {"cmd-01": {"exit": 0, "source_snapshot": self.snap}, "cmd-02": {"exit": 0, "source_snapshot": self.snap}}

        # 1. Tampered policy with release.require_all_p0_verified=False MUST still fail release!
        pol_tampered = copy.deepcopy(self.policy)
        pol_tampered["gates"]["release"]["require_all_p0_verified"] = False
        led_untested = copy.deepcopy(self.ledger)
        led_untested["items"] = {}
        res_tampered = evaluate_gate("release", pol_tampered, self.universe, self.bindings["bindings"], led_untested, cmd_runs, self.snap, self.repo)
        self.assertEqual(res_tampered["verdict"], "FAIL")
        self.assertTrue(res_tampered["policy_violations"])
        self.assertTrue(res_tampered["failed_p0"])

        # 2. P0 item with required_c=0.7 and only O6 snapshot (c=0.7) MUST FAIL release StrongVerified check!
        pol_o6 = copy.deepcopy(self.policy)
        pol_o6["oracles"]["OR-001"]["level"] = "O6"
        uni_07 = copy.deepcopy(self.universe)
        uni_07["items"][0]["required_c"] = 0.7
        res_o6 = evaluate_gate("release", pol_o6, uni_07, self.bindings["bindings"], self.ledger, cmd_runs, self.snap, self.repo)
        self.assertEqual(res_o6["verdict"], "FAIL")
        self.assertTrue(res_o6["failed_p0"])
        self.assertFalse(res_o6["failed_p0"][0]["strong_verified"])

        # 3. Zero-iteration loop (`for _ in []:`), `with suppress`, and semicolon-packed `return; assert` REJECTED!
        (self.repo / "tests" / "test_loop.py").write_text(
            "import contextlib, unittest\n"
            "class TestLoop(unittest.TestCase):\n"
            "    def test_zero_loop(self):\n"
            "        for _ in []:\n"
            "            self.assertEqual(1, 20)\n"
            "    def test_with_suppress(self):\n"
            "        with contextlib.suppress(AssertionError):\n"
            "            self.assertEqual(1, 20)\n"
            "    def test_semicolon_return(self):\n"
            "        return; self.assertEqual(1, 20)\n",
            encoding="utf-8",
        )
        self.assertFalse(check_dedicated_python_case(self.repo, "tests/test_loop.py", "test_zero_loop", 5)[0])
        self.assertFalse(check_dedicated_python_case(self.repo, "tests/test_loop.py", "test_with_suppress", 8)[0])
        self.assertFalse(check_dedicated_python_case(self.repo, "tests/test_loop.py", "test_semicolon_return", 10)[0])

        # 3b. Non-Python dedicated_case without static prover MUST be rejected (requires assertion_trace receipt)
        (self.repo / "tests" / "reward.test.ts").write_text(
            "test('reward', () => { expect(grantReward()).toBe(20); });\n",
            encoding="utf-8",
        )
        snap_ts = capture_source_snapshot(self.repo)
        run_ts = {
            "schema": "qsf/run@1",
            "run_id": "runs/r-ts",
            "cmd_id": "cmd-01",
            "cmd": "vitest run",
            "cwd": ".",
            "env_vars": {},
            "source_snapshot": snap_ts,
            "exit": 0,
            "duration_s": 0.1,
            "started_at": "2026-12-05T13:00:00+08:00",
            "output_sha": "sha256:" + ("c" * 64),
            "cases": [{"test_file": "tests/reward.test.ts", "test_name": "reward", "status": "pass"}],
        }
        cand_ts = {
            "binding_id": "B-01",
            "uid": "rule:BR-001:default",
            "required": True,
            "cmd_id": "cmd-01",
            "env_vars": {},
            "test_file": "tests/reward.test.ts",
            "test_name_pattern": "reward",
            "assertion_ref": "tests/reward.test.ts#L1",
            "oracle_ref": "OR-001",
            "mode": "dedicated_case",
            "run_id": "runs/r-ts",
        }
        v_ts = verify_binding_candidate(cand_ts, self.policy, run_ts, snap_ts, self.repo)
        self.assertFalse(v_ts["ok"])
        self.assertTrue(any("assertion_trace" in e for e in v_ts["errors"]))
        (self.repo / "tests" / "reward.test.ts").unlink()

        # 4. Cross-file spoof: run reports tests/test_reward.py while assertion_ref points to tests/other.py -> REJECTED!
        (self.repo / "tests" / "other.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_reward_exact(self):\n        self.assertEqual(1, 20)\n",
            encoding="utf-8",
        )
        snap_cf = capture_source_snapshot(self.repo)
        run_cf = {
            "schema": "qsf/run@1",
            "run_id": "runs/r-cf",
            "cmd_id": "cmd-01",
            "cmd": "python3 -m unittest",
            "cwd": ".",
            "env_vars": {},
            "source_snapshot": snap_cf,
            "exit": 0,
            "duration_s": 0.1,
            "started_at": "2026-12-05T13:00:00+08:00",
            "output_sha": "sha256:" + ("c" * 64),
            "cases": [{"test_file": "tests/test_reward.py", "test_name": "test_reward_exact", "status": "pass"}],
        }
        cand_cf = {
            "binding_id": "B-01",
            "uid": "rule:BR-001:default",
            "required": True,
            "cmd_id": "cmd-01",
            "env_vars": {},
            "test_file": "tests/test_reward.py",
            "test_name_pattern": "test_reward_exact",
            "assertion_ref": "tests/other.py#L4",
            "oracle_ref": "OR-001",
            "mode": "dedicated_case",
            "run_id": "runs/r-cf",
        }
        v_cf = verify_binding_candidate(cand_cf, self.policy, run_cf, snap_cf, self.repo)
        self.assertFalse(v_cf["ok"])
        self.assertTrue(any("must match candidate test_file" in e for e in v_cf["errors"]))

        # 5. Full snapshot equality: empty commit keeps IDENTICAL tree_sha but changes commit -> old run REJECTED!
        (self.repo / "tests" / "test_loop.py").unlink()
        (self.repo / "tests" / "other.py").unlink()
        old_snap = capture_source_snapshot(self.repo)
        _git(self.repo, "commit", "--allow-empty", "-q", "-m", "empty commit same tree")
        new_snap = capture_source_snapshot(self.repo)
        self.assertEqual(old_snap["tree_sha"], new_snap["tree_sha"])
        self.assertNotEqual(old_snap["commit"], new_snap["commit"])

        old_cmd_runs = {"cmd-01": {"exit": 0, "source_snapshot": old_snap}, "cmd-02": {"exit": 0, "source_snapshot": old_snap}}
        old_led = self._make_ledger_pass(old_snap)
        res_empty_commit = evaluate_gate(
            "release", self.policy, self.universe, self.bindings["bindings"], old_led, old_cmd_runs, new_snap, self.repo
        )
        self.assertEqual(res_empty_commit["verdict"], "FAIL")
        self.assertEqual(res_empty_commit["failed_commands"], ["cmd-01", "cmd-02"])
        self.assertEqual(res_empty_commit["evaluated_items"]["rule:BR-001:default"]["c"], 0.3)

        old_run_rec = {**run_cf, "run_id": "runs/r-old", "source_snapshot": old_snap}
        cand_same = {**cand_cf, "assertion_ref": "tests/test_reward.py#L6", "run_id": "runs/r-old"}
        v_old_commit = verify_binding_candidate(cand_same, self.policy, old_run_rec, new_snap, self.repo)
        self.assertFalse(v_old_commit["ok"])
        self.assertTrue(any("source_snapshot" in e for e in v_old_commit["errors"]))


if __name__ == "__main__":
    unittest.main()
