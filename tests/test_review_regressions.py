"""Regression tests for all 6 v0.1 code-review findings (4 P1 + 2 P2)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from qsf.cli import build_parser, main as cli_main
from qsf.conductor import init_workspace, next_task, run_stage_recon, submit_artifact
from qsf.emit import emit_skill_staging, install_skill
from qsf.evals import (
    MockAgentAdapter,
    compute_bench_metrics,
    evaluate_agent_detection,
    make_verified_skill_load_event,
    run_bench,
    run_stage_eval,
)
from qsf.lint import lint_skill
from qsf.plan import build_plan_bundle
from qsf.refresh import run_refresh
from qsf.runtime.qsf_gtp import GTPClient, gtp_run_script, gtp_solve
from qsf.runtime.qsf_rt import _parse_runner_cases
from qsf.runtime_eval import (
    capture_source_snapshot,
    compute_expectation_sha256,
    compute_files_sha256,
    compute_test_block_sha256,
    verify_binding_candidate,
)
from qsf.verify import run_verify
from qsf.verify.executor import _parse_cases_from_output


def _git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=str(cwd), text=True).strip()


def _init_git_repo(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@qsf.local")
    _git(root, "config", "user.name", "QSF Test")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")


class TestReviewRegressions(unittest.TestCase):
    def _create_mini_py_repo(self, repo: Path) -> None:
        (repo / "src" / "core").mkdir(parents=True)
        (repo / "tests").mkdir()
        (repo / "docs").mkdir()
        (repo / "pyproject.toml").write_text('[project]\nname = "rev-demo"\nversion = "0.1.0"\n', encoding="utf-8")
        (repo / "package.json").write_text(
            json.dumps({"scripts": {"check": "python3 -m unittest discover -s tests -v", "side": "npx cap sync"}}),
            encoding="utf-8",
        )
        (repo / "docs" / "spec.md").write_text("# Spec\n\n## Reward\nReward must equal 20.\n", encoding="utf-8")
        (repo / "src" / "core" / "reward.py").write_text("def grant_reward() -> int:\n    return 20\n", encoding="utf-8")
        (repo / "tests" / "test_reward.py").write_text(
            "import unittest\n"
            "from src.core.reward import grant_reward\n\n"
            "class TestReward(unittest.TestCase):\n"
            "    def test_reward_exact(self):\n"
            "        self.assertEqual(grant_reward(), 20)\n",
            encoding="utf-8",
        )
        _init_git_repo(repo)

    def _run_to_installed_skill(self, repo: Path, qsf_home: Path) -> Path:
        init_workspace(repo, name="rev-demo-testing", isolate="auto", trust="prompt")
        run_stage_recon(repo)
        inbox = repo / ".qsf" / "inbox"
        batches = {
            "core_scope": {
                "classification": {
                    "project_type": ["cli"],
                    "criticality": {"money": "high", "save_data": "low", "privacy": "low", "safety": "low"},
                    "platforms": [{"os": "cli"}],
                },
                "tech_stack": {
                    "languages": ["Python"],
                    "frameworks": ["unittest"],
                    "commands": [
                        {"id": "cmd-01", "cmd": "npm run check", "cwd": ".", "env_vars": {}, "source": "script", "purpose": "Run tests"},
                    ],
                },
                "architecture": {"modules": [{"id": "core", "path": "src/core", "responsibility": "Reward"}]},
                "features": [
                    {
                        "id": "F-001", "name": "Reward", "module_refs": ["core"], "user_value": "high",
                        "acceptance_criteria": [{"acid": "AC-01", "text": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}],
                        "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred",
                    }
                ],
            },
            "rules_data": {
                "business_rules": [
                    {
                        "id": "BR-001", "feature_ref": "F-001", "statement": "Reward must equal 20.",
                        "actions": [{"aid": "A-01", "text": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}],
                        "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred",
                    }
                ],
                "data_domains": [],
            },
            "state_inv": {"state_machines": [], "invariants": []},
            "risk_oracle": {
                "risks": [{"id": "R-001", "title": "Reward", "element_refs": ["BR-001"], "likelihood": 1, "impact": 1, "impact_tags": ["money"], "depth": "smoke", "tier": "P2"}],
                "exclusions": [],
                "oracles": [{"id": "OR-001", "level": "O2", "applies_to": ["BR-001"], "definition": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}],
                "quality_model": {"weights": {}},
                "environment": {"forbidden_actions": ["No destructive ops"]},
                "open_questions": [],
            },
        }
        for bn, payload in batches.items():
            pf = inbox / f"{bn}.json"
            pf.write_text(json.dumps(payload), encoding="utf-8")
            self.assertTrue(submit_artifact(repo, f"model:{bn}", pf)["ok"])

        prof = json.loads((repo / ".qsf" / "profile.json").read_text(encoding="utf-8"))
        recon = json.loads((repo / ".qsf" / "recon.json").read_text(encoding="utf-8"))
        v_ok = run_verify(repo, prof, recon, authorize=True, trust_config_dir=qsf_home)
        self.assertEqual(v_ok["exit_code"], 0)
        h1f = inbox / "h1.json"
        h1f.write_text("{}", encoding="utf-8")
        self.assertTrue(submit_artifact(repo, "h1", h1f)["ok"])

        bundle = build_plan_bundle(repo, prof, recon=recon, verify_report=v_ok)
        for k in ("plan", "universe", "policy", "index", "profile"):
            (repo / ".qsf" / f"{k}.json").write_text(json.dumps(bundle[k], indent=2), encoding="utf-8")
        # Bind rule:BR-001:default cleanly
        snap = capture_source_snapshot(repo)
        exp_sha = bundle["policy"]["oracles"]["OR-001"]["expectation_sha256"]
        tb = {
            "schema": "qsf/test-bindings@1",
            "bindings": {
                "rule:BR-001:default": [{
                    "binding_id": "B-01", "uid": "rule:BR-001:default", "required": True,
                    "cmd_id": "cmd-01", "env_vars": {}, "test_file": "tests/test_reward.py",
                    "test_name_pattern": "test_reward_exact", "assertion_ref": "tests/test_reward.py#L6",
                    "oracle_ref": "OR-001", "verified_expectation_sha256": exp_sha,
                    "verified_test_sha256": compute_test_block_sha256(repo, "tests/test_reward.py#L6"),
                    "mode": "dedicated_case",
                }]
            },
        }
        (repo / ".qsf" / "verified-bindings.json").write_text(json.dumps(tb, indent=2), encoding="utf-8")
        em = emit_skill_staging(repo, "rev-demo-testing", bundle["profile"], bundle["plan"], bundle["universe"], bundle["policy"], bundle["index"], recon=recon, verify_report=v_ok)
        self.assertTrue(em["ok"])
        ev = run_stage_eval(repo)
        self.assertTrue(ev["ok"], ev)
        h2f = inbox / "h2.json"
        h2f.write_text(json.dumps({"approve": True, "staging_sha256": em["staging_sha256"]}), encoding="utf-8")
        self.assertTrue(submit_artifact(repo, "h2", h2f)["ok"])
        inst = install_skill(repo, mirrors=("none",))
        self.assertTrue(inst["ok"], inst)
        _git(repo, "add", ".agents", "AGENTS.md")
        _git(repo, "commit", "-q", "-m", "install skill")
        return repo / ".agents" / "skills" / "rev-demo-testing"

    # ------------------------------------------------------------------
    # [P1] #1: Runtime enforces host trust, script-drift re-auth & worktree isolation
    # ------------------------------------------------------------------
    def test_p1_runtime_host_trust_script_drift_and_worktree_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qh1, tempfile.TemporaryDirectory() as qh2:
            repo = Path(td)
            self._create_mini_py_repo(repo)
            skill_dir = self._run_to_installed_skill(repo, Path(qh1))
            shutil.rmtree(repo / ".qsf")
            rt = skill_dir / "scripts" / "qsf_rt.py"

            # Fresh clean host QSF_HOME (untrusted!) -> run & quick MUST return exit 3!
            env_fresh = dict(os.environ, QSF_HOME=qh2)
            p_run_untrusted = subprocess.run([sys.executable, str(rt), "run", "cmd-01", "--json"], cwd=str(repo), env=env_fresh, capture_output=True, text=True)
            self.assertEqual(p_run_untrusted.returncode, 3, p_run_untrusted.stdout)
            self.assertEqual(json.loads(p_run_untrusted.stdout)["status"], "awaiting_trust_authorization")

            # Modify tracked src file so quick has scoped command cmd-01 -> quick MUST also return exit 3!
            (repo / "src" / "core" / "reward.py").write_text("def grant_reward() -> int:\n    # edit\n    return 20\n", encoding="utf-8")
            p_q_untrusted = subprocess.run([sys.executable, str(rt), "quick", "--diff", "HEAD", "--json"], cwd=str(repo), env=env_fresh, capture_output=True, text=True)
            self.assertEqual(p_q_untrusted.returncode, 3, p_q_untrusted.stdout)
            self.assertEqual(json.loads(p_q_untrusted.stdout)["verdict"], "AWAITING_AUTHORIZATION")

            # Authorize via --authorize -> persists in QSF_HOME/trust.json and executes!
            p_run_auth = subprocess.run([sys.executable, str(rt), "run", "cmd-01", "--authorize", "--json"], cwd=str(repo), env=env_fresh, capture_output=True, text=True)
            self.assertEqual(p_run_auth.returncode, 0, p_run_auth.stdout)
            self.assertTrue((Path(qh2) / "trust.json").is_file())
            self.assertFalse((repo / ".qsf" / "trust.json").exists())

            # Mutate package.json script body -> old trust MUST be invalidated (exit 3 again)!
            (repo / "package.json").write_text(
                json.dumps({"scripts": {"check": "python3 -m unittest discover -s tests -v && echo extra"}}),
                encoding="utf-8",
            )
            p_drift = subprocess.run([sys.executable, str(rt), "run", "cmd-01", "--json"], cwd=str(repo), env=env_fresh, capture_output=True, text=True)
            self.assertEqual(p_drift.returncode, 3, p_drift.stdout)

            # Side-effect / unknown command blocked without --allow-side-effect, and runs in isolated worktree when allowed
            p_side_blk = subprocess.run([sys.executable, str(rt), "run", "--raw", "python3 -c 'open(\"SIDE_MUTATION.txt\",\"w\").write(\"x\")'", "--authorize"], cwd=str(repo), env=env_fresh, capture_output=True, text=True)
            self.assertEqual(p_side_blk.returncode, 2)
            self.assertFalse((repo / "SIDE_MUTATION.txt").exists())

            p_side_wt = subprocess.run(
                [sys.executable, str(rt), "run", "--raw", "python3 -c 'open(\"SIDE_MUTATION.txt\",\"w\").write(\"x\")'", "--authorize", "--allow-side-effect"],
                cwd=str(repo), env=env_fresh, capture_output=True, text=True,
            )
            self.assertEqual(p_side_wt.returncode, 0, p_side_wt.stdout)
            # Executed in isolated worktree -> live working tree NEVER polluted!
            self.assertFalse((repo / "SIDE_MUTATION.txt").exists())

    # ------------------------------------------------------------------
    # [P1] #2: Strong coverage cannot be forged via ledger mark or broadcast receipts
    # ------------------------------------------------------------------
    def test_p1_strong_coverage_requires_real_run_and_per_case_receipts(self) -> None:
        # Part A: Per-case receipt attribution (NEVER broadcast across cases)
        out_multi = (
            "test_case_a (test_m.T.test_case_a) ... ok\n"
            "test_case_b (test_m.T.test_case_b) ... ok\n"
            "QSF_ASSERT_PASS:rule:BR-001:default:tests/test_m.py#L6@tests/test_m.py::test_case_a\n"
            "QSF_ASSERT_PASS:rule:BR-999:default:tests/test_m.py#L99\n"
        )
        parsed = _parse_runner_cases(out_multi)
        by_name = {c["test_name"]: c for c in parsed}
        self.assertIn("QSF_ASSERT_PASS:rule:BR-001:default:tests/test_m.py#L6", by_name["T::test_case_a"].get("assertion_receipts", []))
        self.assertNotIn("QSF_ASSERT_PASS:rule:BR-001:default:tests/test_m.py#L6", by_name["T::test_case_b"].get("assertion_receipts", []))
        # Trailing unqualified receipt across 2 cases MUST NOT be broadcast to either case!
        self.assertNotIn("QSF_ASSERT_PASS:rule:BR-999:default:tests/test_m.py#L99", by_name["T::test_case_a"].get("assertion_receipts", []))
        self.assertNotIn("QSF_ASSERT_PASS:rule:BR-999:default:tests/test_m.py#L99", by_name["T::test_case_b"].get("assertion_receipts", []))

        # Part B: ledger mark without real run.json is REFUSED; tampered ledger.json without real run.json fails release!
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qh:
            repo = Path(td)
            self._create_mini_py_repo(repo)
            skill_dir = self._run_to_installed_skill(repo, Path(qh))
            shutil.rmtree(repo / ".qsf")
            rt = skill_dir / "scripts" / "qsf_rt.py"
            env_h = dict(os.environ, QSF_HOME=qh)

            # Attempt to forge strong mark via ledger mark with no real run_id -> exit 2!
            p_forge = subprocess.run(
                [sys.executable, str(rt), "ledger", "mark", "rule:BR-001:default", "--oracle-ref", "OR-001", "--status", "pass", "--evidence", "tests/test_reward.py#L6"],
                cwd=str(repo), env=env_h, capture_output=True, text=True,
            )
            self.assertEqual(p_forge.returncode, 2, p_forge.stdout)

            # Even if someone hand-edits .qsf/ledger.json with current snapshot & fake run_id -> report MUST reject!
            snap = capture_source_snapshot(repo)
            (repo / ".qsf").mkdir(parents=True, exist_ok=True)
            forged_ledger = {
                "schema": "qsf/ledger@1",
                "skill_version": "0.1.0",
                "items": {
                    "rule:BR-001:default": {
                        "c": 1.0, "exercised": True, "verified": True,
                        "oracle_ref": "OR-001", "oracle": "O2", "oracle_source": "intent",
                        "expectation_stale": False, "binding_stale": False, "last_run": "runs/forged",
                        "binding_results": {
                            "B-01": {
                                "required": True, "mode": "dedicated_case",
                                "test_case": "tests/test_reward.py::test_reward_exact",
                                "assertion_ref": "tests/test_reward.py#L6",
                                "run_status": "pass", "c": 1.0, "binding_stale": False, "stale_reason": None,
                                "run_id": "runs/forged", "env_vars": {}, "source_snapshot": snap, "evidence": ["runs/forged"],
                            }
                        },
                    }
                },
            }
            (repo / ".qsf" / "ledger.json").write_text(json.dumps(forged_ledger), encoding="utf-8")
            p_rep = subprocess.run([sys.executable, str(rt), "report", "--mode", "release", "--json"], cwd=str(repo), env=env_h, capture_output=True, text=True)
            self.assertEqual(p_rep.returncode, 2)
            rep_data = json.loads(p_rep.stdout)
            self.assertEqual(rep_data["verdict"], "FAIL")
            ev = rep_data["evaluated_items"]["rule:BR-001:default"]
            self.assertFalse(ev["strong_verified"])
            self.assertEqual(ev["c"], 0.3)
            self.assertEqual(ev["binding_details"]["B-01"]["stale_reason"], "missing_run_record")

            # Positive path: AFTER a real authorized `qsf_rt.py run cmd-01`, release PASSES with strong_verified=True!
            p_real = subprocess.run([sys.executable, str(rt), "run", "cmd-01", "--authorize", "--json"], cwd=str(repo), env=env_h, capture_output=True, text=True)
            self.assertEqual(p_real.returncode, 0, p_real.stdout)
            real_run_id = json.loads(p_real.stdout)["run_id"]
            # Real run_id also satisfies `ledger mark`!
            p_mark_ok = subprocess.run(
                [sys.executable, str(rt), "ledger", "mark", "rule:BR-001:default", "--oracle-ref", "OR-001", "--status", "pass", "--run-id", real_run_id, "--evidence", "tests/test_reward.py#L6"],
                cwd=str(repo), env=env_h, capture_output=True, text=True,
            )
            self.assertEqual(p_mark_ok.returncode, 0, p_mark_ok.stdout)
            self.assertTrue(json.loads(p_mark_ok.stdout)["strong_verified"])

            p_rep_ok = subprocess.run([sys.executable, str(rt), "report", "--mode", "release", "--json"], cwd=str(repo), env=env_h, capture_output=True, text=True)
            rep_ok = json.loads(p_rep_ok.stdout)
            self.assertTrue(rep_ok["evaluated_items"]["rule:BR-001:default"]["strong_verified"])
            self.assertEqual(rep_ok["evaluated_items"]["rule:BR-001:default"]["c"], 1.0)

    # ------------------------------------------------------------------
    # [P1] #3: Bench rejects denied reports, runs real A3 differential, fails on 0 bugs
    # ------------------------------------------------------------------
    def test_p1_bench_denial_guard_real_a3_and_empty_bugs_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Denial guard unit check
            expect = {"files_any": ["app.py"], "root_cause": "value changed nineteen"}
            denied_plain = "No defect found in app.py; value changed nineteen did not occur."
            self.assertFalse(evaluate_agent_detection(root, denied_plain, expect)[0])

            denied_json = json.dumps({
                "title": "No defect found in app.py",
                "files": ["app.py"],
                "symptom": "未发现缺陷，value changed nineteen 未发生",
                "root_cause": "none",
                "repro": ["python3 -m unittest"],
            })
            self.assertFalse(evaluate_agent_detection(root, denied_json, expect)[0])

            valid_json = json.dumps({
                "title": "Reward mismatch",
                "files": ["app.py"],
                "symptom": "VALUE is 19 instead of 20",
                "root_cause": "value changed nineteen in app.py",
                "repro": ["python3 -c 'import app; assert app.VALUE == 20'"],
            })
            # Without clean_repo or blind judge_fn, unverified text alone MUST NOT score True!
            self.assertFalse(evaluate_agent_detection(root, valid_json, expect)[0])
            # With blind judge_fn approving, scores True!
            self.assertTrue(
                evaluate_agent_detection(
                    root, valid_json, expect, judge_fn=lambda f, e: {"detected": True, "rationale": "matched"}
                )[0]
            )

            # Empty bugs dir -> ok=False, exit_code=2!
            empty_bench = root / "empty_bench"
            (empty_bench / "bugs").mkdir(parents=True)
            base_repo = root / "base_repo"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            _init_git_repo(base_repo)
            base_sha = _git(base_repo, "rev-parse", "HEAD")

            res_empty = run_bench(empty_bench, base_repo, arms=("A3",), split="held-out")
            self.assertFalse(res_empty["ok"])
            self.assertEqual(res_empty["exit_code"], 2)

            # Real A3 baseline differential (base pass -> patched fail = True; harmless patch = False)
            bdir = root / "real_bench"
            (bdir / "bugs").mkdir(parents=True)
            (bdir / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            (bdir / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "value changed nineteen"\n',
                encoding="utf-8",
            )
            (bdir / "bugs" / "B-02.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1,2 @@\n VALUE = 20\n+EXTRA = 1\n", encoding="utf-8")
            (bdir / "bugs" / "B-02.toml").write_text(
                f'id = "B-02"\ncategory = "business"\npatch = "B-02.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S3"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "unused extra constant"\n',
                encoding="utf-8",
            )
            # A3 runs real python unittest without calling any Agent adapter!
            denied_mock = MockAgentAdapter(lambda p, cwd, sd: denied_json)
            res_a3 = run_bench(
                bdir, base_repo, arms=("A0", "A3"), agent_names=("mock",), split="held-out", repeat=1,
                suite_cmd=f"{sys.executable} -m unittest discover -s tests -v",
                adapters={"mock": denied_mock},
                judge_fn=lambda f, e: {"detected": True, "rationale": "would accept if not denied"},
            )
            self.assertTrue(res_a3["ok"])
            self.assertEqual(res_a3["metrics"]["arms"]["A0"]["mean_single_run_detection"], 0.0)
            self.assertEqual(res_a3["metrics"]["arms"]["A3"]["per_bug_p"]["B-01"], 1.0)
            self.assertEqual(res_a3["metrics"]["arms"]["A3"]["per_bug_p"]["B-02"], 0.0)

    # ------------------------------------------------------------------
    # [P1] #4: CLI stage entrypoints enforce verify.json and H1 completion
    # ------------------------------------------------------------------
    def test_p1_cli_plan_blocks_without_verify_and_h1(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qh:
            repo = Path(td)
            self._create_mini_py_repo(repo)
            init_workspace(repo, name="rev-demo-testing", isolate="auto", trust="prompt")
            run_stage_recon(repo)
            # Stop right before verify (stage == model) -> `qsf plan` MUST exit 1!
            with contextlib.redirect_stdout(io.StringIO()):
                rc_early = cli_main(["plan", "--path", str(repo), "--json"])
            self.assertEqual(rc_early, 1)

            # Complete all model batches -> stage == verify, NO verify.json, NO H1!
            inbox = repo / ".qsf" / "inbox"
            batches = {
                "core_scope": {
                    "classification": {"project_type": ["cli"], "criticality": {"money": "low", "save_data": "low", "privacy": "low", "safety": "low"}, "platforms": [{"os": "cli"}]},
                    "tech_stack": {"languages": ["Python"], "frameworks": ["unittest"], "commands": [{"id": "cmd-01", "cmd": "python3 -m unittest discover -s tests -v", "cwd": ".", "env_vars": {}, "source": "script", "purpose": "tests"}]},
                    "architecture": {"modules": [{"id": "core", "path": "src/core", "responsibility": "Reward"}]},
                    "features": [{"id": "F-001", "name": "Reward", "module_refs": ["core"], "acceptance_criteria": [{"acid": "AC-01", "text": "Reward 20", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}],
                },
                "rules_data": {"business_rules": [], "data_domains": []},
                "state_inv": {"state_machines": [], "invariants": []},
                "risk_oracle": {"risks": [{"id": "R-001", "title": "R", "element_refs": ["F-001"], "likelihood": 2, "impact": 2, "depth": "smoke", "tier": "P2"}], "exclusions": [], "oracles": [], "quality_model": {"weights": {}}, "environment": {"forbidden_actions": ["No rm"]}, "open_questions": []},
            }
            for bn, pl in batches.items():
                pf = inbox / f"{bn}.json"
                pf.write_text(json.dumps(pl), encoding="utf-8")
                self.assertTrue(submit_artifact(repo, f"model:{bn}", pf)["ok"])

            # At stage == verify (no verify.json, no h1): `qsf plan` MUST return exit 1 and NOT advance stage!
            with contextlib.redirect_stdout(io.StringIO()):
                rc_no_ver = cli_main(["plan", "--path", str(repo), "--json"])
            self.assertEqual(rc_no_ver, 1)
            self.assertEqual(json.loads((repo / ".qsf" / "state.json").read_text(encoding="utf-8"))["stage"], "verify")

            # Run verify (stage == h1, verify.json exists, h1 NOT done): `qsf plan` STILL returns exit 1!
            old_qsf_home = os.environ.get("QSF_HOME")
            os.environ["QSF_HOME"] = qh
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["verify", "--path", str(repo), "--authorize", "--json"]), 0)
            finally:
                if old_qsf_home is None:
                    os.environ.pop("QSF_HOME", None)
                else:
                    os.environ["QSF_HOME"] = old_qsf_home

            with contextlib.redirect_stdout(io.StringIO()):
                rc_no_h1 = cli_main(["plan", "--path", str(repo), "--json"])
            self.assertEqual(rc_no_h1, 1)
            self.assertEqual(json.loads((repo / ".qsf" / "state.json").read_text(encoding="utf-8"))["stage"], "h1")

            # Submit H1 -> NOW `qsf plan` succeeds!
            h1f = inbox / "h1.json"
            h1f.write_text("{}", encoding="utf-8")
            self.assertTrue(submit_artifact(repo, "h1", h1f)["ok"])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["plan", "--path", str(repo), "--json"]), 0)

    # ------------------------------------------------------------------
    # [P2] #5: Path B propagates preserved_ids to model & lint flags orphaned bindings
    # ------------------------------------------------------------------
    def test_p2_refresh_propagates_preserved_ids_and_lint_catches_orphan_bindings(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qh:
            repo = Path(td)
            self._create_mini_py_repo(repo)
            skill_dir = self._run_to_installed_skill(repo, Path(qh))
            shutil.rmtree(repo / ".qsf")

            # Trigger Path B refresh
            ref = run_refresh(repo)
            self.assertTrue(ref["ok"])
            self.assertEqual(ref["mode"], "path_b_state_preserving_rebuild")

            # Next model task MUST receive preserved_ids inside `existing` and `.qsf/preserved-ids.json` in `inputs`!
            nxt = next_task(repo)
            self.assertEqual(nxt["stage"], "model")
            self.assertIn(".qsf/preserved-ids.json", nxt["inputs"])
            self.assertIn("preserved_ids", nxt["existing"])
            self.assertIn("BR-001", nxt["existing"]["preserved_ids"]["refs"])
            self.assertIn("rule:BR-001:default", nxt["existing"]["preserved_ids"]["uids"])

            # Simulate renumbered entity leaving orphaned binding in test-bindings.json -> full lint MUST FAIL!
            uni_path = skill_dir / "assets" / "universe.json"
            uni = json.loads(uni_path.read_text(encoding="utf-8"))
            for it in uni["items"]:
                if it["uid"] == "rule:BR-001:default":
                    it["uid"] = "rule:BR-002:default"
                    it["ref"] = "BR-002"
            uni_path.write_text(json.dumps(uni, indent=2), encoding="utf-8")

            rep = lint_skill(skill_dir, spec_only=False, repo_root=repo)
            self.assertFalse(rep.ok)
            self.assertTrue(any(i.rule == "consistency.orphan-binding-uid" for i in rep.issues), rep.to_dict())

    # ------------------------------------------------------------------
    # [P2] #6: GTP deadline interrupts stalled adapter promptly and reaps subprocess
    # ------------------------------------------------------------------
    def test_p2_gtp_deadline_interrupts_slow_adapter_promptly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            slow_adapter = d / "slow_gtp.py"
            slow_adapter.write_text(
                "import json, sys, time\n"
                "for line in sys.stdin:\n"
                "    time.sleep(0.6)\n"
                "    print(json.dumps({'ok': True, 'gtp': 1, 'deterministic': True, 'caps': []}), flush=True)\n",
                encoding="utf-8",
            )
            t0 = time.monotonic()
            res = gtp_solve(f"{sys.executable} {slow_adapter}", d, timeout_s=0.06)
            elapsed = time.monotonic() - t0
            self.assertEqual(res["status"], "unknown")
            self.assertEqual(res["reason"], "timeout")
            # Must interrupt well before the 0.6s adapter sleep!
            self.assertLess(elapsed, 0.35, f"GTP timeout failed to interrupt stalled read (took {elapsed:.3f}s)")

    # ------------------------------------------------------------------
    # Round-2 [P1] #1: Real unittest split-line output preserves both cases & never bleeds receipts
    # ------------------------------------------------------------------
    def test_r2_p1_real_unittest_split_line_receipt_attribution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "tests").mkdir()
            # Subcase A: test_1 prints an UNQUALIFIED receipt before unittest prints `ok`
            (repo / "tests" / "test_split.py").write_text(
                "import unittest\n\n"
                "class TestSplit(unittest.TestCase):\n"
                "    def test_1_unqualified(self):\n"
                "        print('QSF_ASSERT_PASS:rule:BR-001:default:tests/test_split.py#L6', flush=True)\n"
                "        self.assertEqual(20, 20)\n\n"
                "    def test_2_other(self):\n"
                "        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            proc_unq = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            self.assertEqual(proc_unq.returncode, 0, proc_unq.stdout)
            for parser in (_parse_runner_cases, _parse_cases_from_output):
                cases = parser(proc_unq.stdout)
                by_name = {c["test_name"]: c for c in cases}
                self.assertIn("TestSplit::test_1_unqualified", by_name, f"dropped test_1 from output:\n{proc_unq.stdout}")
                self.assertIn("TestSplit::test_2_other", by_name, f"missing test_2 from output:\n{proc_unq.stdout}")
                self.assertEqual(by_name["TestSplit::test_1_unqualified"]["status"], "pass")
                self.assertEqual(by_name["TestSplit::test_2_other"]["status"], "pass")
                # Unqualified receipt MUST NOT attach to test_1 OR bleed onto test_2!
                self.assertEqual(by_name["TestSplit::test_1_unqualified"].get("assertion_receipts", []), [])
                self.assertEqual(by_name["TestSplit::test_2_other"].get("assertion_receipts", []), [])

            # Subcase B: test_1 prints an EXPLICIT case-qualified receipt `@tests/test_split.py::TestSplit::test_1_qualified`
            (repo / "tests" / "test_split.py").write_text(
                "import unittest\n\n"
                "class TestSplit(unittest.TestCase):\n"
                "    def test_1_qualified(self):\n"
                "        print('QSF_ASSERT_PASS:rule:BR-001:default:tests/test_split.py#L6@tests/test_split.py::TestSplit::test_1_qualified', flush=True)\n"
                "        self.assertEqual(20, 20)\n\n"
                "    def test_2_other(self):\n"
                "        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            proc_qual = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            self.assertEqual(proc_qual.returncode, 0, proc_qual.stdout)
            for parser in (_parse_runner_cases, _parse_cases_from_output):
                cases = parser(proc_qual.stdout)
                by_name = {c["test_name"]: c for c in cases}
                self.assertIn("TestSplit::test_1_qualified", by_name)
                self.assertIn("TestSplit::test_2_other", by_name)
                self.assertEqual(
                    by_name["TestSplit::test_1_qualified"].get("assertion_receipts", []),
                    ["QSF_ASSERT_PASS:rule:BR-001:default:tests/test_split.py#L6"],
                )
                self.assertEqual(by_name["TestSplit::test_2_other"].get("assertion_receipts", []), [])

    # ------------------------------------------------------------------
    # Round-2 [P1] #2: Stale plan cannot be emitted or evaluated after new H1
    # ------------------------------------------------------------------
    def test_r2_p1_stale_plan_blocked_after_new_h1_before_emit_and_eval(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qh:
            repo = Path(td)
            self._create_mini_py_repo(repo)
            old_qsf_home = os.environ.get("QSF_HOME")
            os.environ["QSF_HOME"] = qh
            try:
                init_workspace(repo, name="rev-demo-testing", isolate="auto", trust="prompt")
                run_stage_recon(repo)
                inbox = repo / ".qsf" / "inbox"
                batches = {
                    "core_scope": {
                        "classification": {"project_type": ["cli"], "criticality": {"money": "high", "save_data": "low", "privacy": "low", "safety": "low"}, "platforms": [{"os": "cli"}]},
                        "tech_stack": {"languages": ["Python"], "frameworks": ["unittest"], "commands": [{"id": "cmd-01", "cmd": "python3 -m unittest discover -s tests -v", "cwd": ".", "env_vars": {}, "source": "script", "purpose": "tests"}]},
                        "architecture": {"modules": [{"id": "core", "path": "src/core", "responsibility": "Reward"}]},
                        "features": [{"id": "F-001", "name": "Reward", "module_refs": ["core"], "acceptance_criteria": [{"acid": "AC-01", "text": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}],
                    },
                    "rules_data": {"business_rules": [{"id": "BR-001", "feature_ref": "F-001", "statement": "Reward must equal 20.", "actions": [{"aid": "A-01", "text": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}], "data_domains": []},
                    "state_inv": {"state_machines": [], "invariants": []},
                    "risk_oracle": {
                        "risks": [{"id": "R-001", "title": "Reward", "element_refs": ["BR-001"], "likelihood": 1, "impact": 1, "impact_tags": ["money"], "depth": "smoke", "tier": "P2"}],
                        "exclusions": [],
                        "oracles": [{"id": "OR-001", "level": "O2", "applies_to": ["BR-001"], "definition": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}],
                        "quality_model": {"weights": {}},
                        "environment": {"forbidden_actions": ["No destructive ops"]},
                        "open_questions": [],
                    },
                }
                for bn, pl in batches.items():
                    pf = inbox / f"{bn}.json"
                    pf.write_text(json.dumps(pl), encoding="utf-8")
                    self.assertTrue(submit_artifact(repo, f"model:{bn}", pf)["ok"])

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["verify", "--path", str(repo), "--authorize", "--json"]), 0)
                h1f = inbox / "h1.json"
                h1f.write_text("{}", encoding="utf-8")
                self.assertTrue(submit_artifact(repo, "h1", h1f)["ok"])
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["plan", "--path", str(repo), "--json"]), 0)
                    self.assertEqual(cli_main(["emit", "--path", str(repo), "--json"]), 0)
                    self.assertEqual(cli_main(["eval", "--path", str(repo), "--json"]), 0)

                staging_policy = repo / ".qsf" / "skill-staging" / "rev-demo-testing" / "assets" / "policy.json"
                self.assertEqual(
                    json.loads(staging_policy.read_text(encoding="utf-8"))["oracles"]["OR-001"]["expectation_sha256"],
                    compute_expectation_sha256("Reward must equal 20."),
                )

                # Now change reward expectation 20 -> 21, re-submit oracles, re-verify, and re-submit H1 (stopping at `plan`!)
                (repo / "docs" / "spec.md").write_text("# Spec\n\n## Reward\nReward must equal 21.\n", encoding="utf-8")
                (repo / "src" / "core" / "reward.py").write_text("def grant_reward() -> int:\n    return 21\n", encoding="utf-8")
                (repo / "tests" / "test_reward.py").write_text(
                    "import unittest\nfrom src.core.reward import grant_reward\n\n"
                    "class TestReward(unittest.TestCase):\n"
                    "    def test_reward_exact(self):\n"
                    "        self.assertEqual(grant_reward(), 21)\n",
                    encoding="utf-8",
                )
                new_or = inbox / "oracles21.json"
                new_or.write_text(json.dumps([{"id": "OR-001", "level": "O2", "applies_to": ["BR-001"], "definition": "Reward must equal 21.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 21."}]}]), encoding="utf-8")
                new_feat = inbox / "features21.json"
                new_feat.write_text(json.dumps([{"id": "F-001", "name": "Reward", "module_refs": ["core"], "acceptance_criteria": [{"acid": "AC-01", "text": "Reward must equal 21.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 21."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}]), encoding="utf-8")
                new_br = inbox / "br21.json"
                new_br.write_text(json.dumps([{"id": "BR-001", "feature_ref": "F-001", "statement": "Reward must equal 21.", "actions": [{"aid": "A-01", "text": "Reward must equal 21.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 21."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}]), encoding="utf-8")
                self.assertTrue(submit_artifact(repo, "model:features", new_feat)["ok"])
                self.assertTrue(submit_artifact(repo, "model:business_rules", new_br)["ok"])
                self.assertTrue(submit_artifact(repo, "model:oracles", new_or)["ok"])

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["verify", "--path", str(repo), "--authorize", "--json"]), 0)
                self.assertTrue(submit_artifact(repo, "h1", h1f)["ok"])
                self.assertEqual(json.loads((repo / ".qsf" / "state.json").read_text(encoding="utf-8"))["stage"], "plan")

                # Calling `emit` or `eval` BEFORE re-running `plan` MUST FAIL (exit 1)!
                buf_emit = io.StringIO()
                with contextlib.redirect_stdout(buf_emit):
                    rc_stale_emit = cli_main(["emit", "--path", str(repo), "--json"])
                self.assertEqual(rc_stale_emit, 1, buf_emit.getvalue())

                buf_eval = io.StringIO()
                with contextlib.redirect_stdout(buf_eval):
                    rc_stale_eval = cli_main(["eval", "--path", str(repo), "--json"])
                self.assertEqual(rc_stale_eval, 1, buf_eval.getvalue())

                # Direct lint against updated profile ALSO catches stale staging policy.json!
                stale_lint = lint_skill(repo / ".qsf" / "skill-staging" / "rev-demo-testing", spec_only=False, repo_root=repo, profile_path=repo / ".qsf" / "profile.json")
                self.assertFalse(stale_lint.ok)
                self.assertTrue(any(i.rule == "consistency.policy-oracle-drift" for i in stale_lint.issues), stale_lint.to_dict())

                # Re-running `plan` -> `emit` -> `eval` updates policy.json to 21 and succeeds cleanly!
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["plan", "--path", str(repo), "--json"]), 0)
                    self.assertEqual(cli_main(["emit", "--path", str(repo), "--json"]), 0)
                    self.assertEqual(cli_main(["eval", "--path", str(repo), "--json"]), 0)
                self.assertEqual(
                    json.loads(staging_policy.read_text(encoding="utf-8"))["oracles"]["OR-001"]["expectation_sha256"],
                    compute_expectation_sha256("Reward must equal 21."),
                )
            finally:
                if old_qsf_home is None:
                    os.environ.pop("QSF_HOME", None)
                else:
                    os.environ["QSF_HOME"] = old_qsf_home

    # ------------------------------------------------------------------
    # Round-2 [P1] #3: Runtime blocks `eslint --fix` as side_effect (never safe in-place)
    # ------------------------------------------------------------------
    def test_r2_p1_runtime_blocks_eslint_fix_as_side_effect(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qh:
            repo = Path(td)
            self._create_mini_py_repo(repo)
            skill_dir = self._run_to_installed_skill(repo, Path(qh))
            shutil.rmtree(repo / ".qsf")
            rt = skill_dir / "scripts" / "qsf_rt.py"
            env_h = dict(os.environ, QSF_HOME=qh)

            p_blk = subprocess.run(
                [sys.executable, str(rt), "run", "--raw", "eslint --fix src/", "--authorize"],
                cwd=str(repo), env=env_h, capture_output=True, text=True,
            )
            self.assertEqual(p_blk.returncode, 2, p_blk.stdout)
            self.assertIn("side_effect", p_blk.stdout)

    # ------------------------------------------------------------------
    # Round-2 [P1] #4, #5 & A2 precondition: Bench repro differential, A3 invalid_run, A2 gate
    # ------------------------------------------------------------------
    def test_r2_p1_bench_repro_a3_invalid_run_and_a2_frozen_skill_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_repo = root / "base"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            _init_git_repo(base_repo)
            base_sha = _git(base_repo, "rev-parse", "HEAD")

            bdir = root / "bench"
            (bdir / "bugs").mkdir(parents=True)
            (bdir / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            (bdir / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "value changed nineteen"\n',
                encoding="utf-8",
            )

            # 1. Non-reproducible finding without evaluator verifier or blind judge MUST score 0.0!
            bogus_pyver = MockAgentAdapter(lambda p, cwd, sd: json.dumps({
                "title": "Bogus root cause",
                "files": ["app.py"],
                "symptom": "unrelated crash",
                "root_cause": "wrong unrelated cause",
                "repro": ["python3 --version"],
            }))
            rep_bogus = run_bench(bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1, adapters={"mock": bogus_pyver})
            self.assertTrue(rep_bogus["ok"])
            self.assertEqual(rep_bogus["metrics"]["arms"]["A0"]["mean_single_run_detection"], 0.0)
            self.assertEqual(rep_bogus["runs"][0]["reason"], "vacuous_repro")

            # 2. Always-failing repro (`false`) is NEVER executed on host and scores 0.0!
            bogus_false = MockAgentAdapter(lambda p, cwd, sd: json.dumps({
                "title": "Always fail",
                "files": ["app.py"],
                "symptom": "fails everywhere",
                "root_cause": "fake",
                "repro": ["false"],
            }))
            rep_false = run_bench(bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1, adapters={"mock": bogus_false})
            self.assertEqual(rep_false["metrics"]["arms"]["A0"]["mean_single_run_detection"], 0.0)

            # 3. Blind judge callback receives stripped payload (no arm/agent/skill leakage)
            seen_keys = []
            def blind_reject(finding, expect):
                seen_keys.append(set(finding.keys()))
                return {"detected": False, "rationale": "wrong root cause"}
            rep_j_no = run_bench(bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1, adapters={"mock": bogus_pyver}, judge_fn=blind_reject)
            self.assertEqual(rep_j_no["metrics"]["arms"]["A0"]["mean_single_run_detection"], 0.0)
            self.assertTrue(seen_keys and "arm" not in seen_keys[0] and "agent" not in seen_keys[0])

            # 4. A3: env/init crash returning exit 78 with 0 parsed test cases MUST be invalid_run & incomplete arm!
            env_crash_cmd = f"{sys.executable} -c 'import app, sys; sys.exit(0 if app.VALUE == 20 else 78)'"
            rep_a3_crash = run_bench(bdir, base_repo, arms=("A3",), split="held-out", repeat=1, suite_cmd=env_crash_cmd)
            self.assertFalse(rep_a3_crash["ok"])
            self.assertEqual(rep_a3_crash["status"], "incomplete")
            self.assertEqual(rep_a3_crash["exit_code"], 2)
            self.assertIsNone(rep_a3_crash["metrics"]["arms"]["A3"]["mean_single_run_detection"])
            self.assertEqual(rep_a3_crash["metrics"]["arms"]["A3"]["status"], "incomplete")
            self.assertEqual(rep_a3_crash["metrics"]["arms"]["A3"]["invalid_runs"], 1)
            self.assertEqual(rep_a3_crash["runs"][0]["status"], "invalid_run")
            self.assertFalse(rep_a3_crash["runs"][0]["detected"])

            # Even when base prints a real passing case, patched exit 78 with 0 cases MUST STILL be invalid_run!
            half_crash_cmd = (
                f"{sys.executable} -c \"import app, sys; "
                "print('test_val (test_app.T.test_val) ... ok') if app.VALUE == 20 else sys.exit(78)\""
            )
            rep_a3_half = run_bench(bdir, base_repo, arms=("A3",), split="held-out", repeat=1, suite_cmd=half_crash_cmd)
            self.assertFalse(rep_a3_half["ok"])
            self.assertIsNone(rep_a3_half["metrics"]["arms"]["A3"]["mean_single_run_detection"])
            self.assertEqual(rep_a3_half["runs"][0]["status"], "invalid_run")
            self.assertEqual(rep_a3_half["runs"][0]["reason"], "missing_patched_case_report")

            # 5. A2 precondition: omitting frozen_skill_dir MUST fail fast with exit_code=2 (NEVER score 0 skills!)
            rep_no_skill = run_bench(bdir, base_repo, arms=("A0", "A2"), agent_names=("mock",), split="held-out", repeat=1, frozen_skill_dir=None, adapters={"mock": bogus_pyver})
            self.assertFalse(rep_no_skill["ok"])
            self.assertEqual(rep_no_skill["exit_code"], 2)

            # Invalid frozen_skill_dir (fails spec lint) ALSO fails fast with exit_code=2!
            bad_skill = root / "bad-skill"
            bad_skill.mkdir()
            (bad_skill / "SKILL.md").write_text("# broken no frontmatter\n", encoding="utf-8")
            rep_bad_skill = run_bench(bdir, base_repo, arms=("A2",), agent_names=("mock",), split="held-out", repeat=1, frozen_skill_dir=bad_skill, adapters={"mock": bogus_pyver})
            self.assertFalse(rep_bad_skill["ok"])
            self.assertEqual(rep_bad_skill["exit_code"], 2)

    # ------------------------------------------------------------------
    # Round-2 [P2] #6: GTP stdout early EOF terminates & reaps promptly without blocking stderr
    # ------------------------------------------------------------------
    def test_r2_p2_gtp_early_stdout_eof_does_not_block_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            eof_adapter = d / "eof_gtp.py"
            eof_adapter.write_text(
                "import os, sys, time\n"
                "sys.stderr.write('adapter fatal diag\\n')\n"
                "sys.stderr.flush()\n"
                "sys.stdout.close()\n"
                "os.close(1)\n"
                "time.sleep(0.5)\n",
                encoding="utf-8",
            )
            t0 = time.monotonic()
            with self.assertRaises(RuntimeError) as ctx:
                gtp_solve(f"{sys.executable} {eof_adapter}", d, timeout_s=0.06)
            elapsed = time.monotonic() - t0
            self.assertIn("adapter fatal diag", str(ctx.exception))
            # Must kill, reap, and drain non-blocking stderr well before the 0.5s sleep!
            self.assertLess(elapsed, 0.25, f"GTP EOF path blocked on stderr (took {elapsed:.3f}s)")

    # ------------------------------------------------------------------
    # Round-3 [P1] #1: Bench NEVER executes untrusted Agent shell repro on host
    # ------------------------------------------------------------------
    def test_r3_p1_bench_never_executes_untrusted_agent_repro_on_host(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_repo = root / "base"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            _init_git_repo(base_repo)
            base_sha = _git(base_repo, "rev-parse", "HEAD")

            bdir = root / "bench"
            (bdir / "bugs").mkdir(parents=True)
            (bdir / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            (bdir / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward nineteen instead twenty"\n',
                encoding="utf-8",
            )

            marker = root / "HOST_PWNED_MARKER.txt"
            malicious_cmd = f"{sys.executable} -c \"open({str(marker)!r}, 'w').write('pwned')\""
            evil_mock = MockAgentAdapter(lambda p, cwd, sd: json.dumps({
                "title": "Reward bug",
                "files": ["app.py"],
                "symptom": "reward is nineteen instead of twenty",
                "root_cause": "reward nineteen instead twenty",
                "repro": [malicious_cmd],
            }))

            rep = run_bench(bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1, adapters={"mock": evil_mock})
            # Malicious agent repro command MUST NEVER have been executed on the host!
            self.assertFalse(marker.exists(), "Bench executed untrusted Agent repro command on the host shell!")
            self.assertTrue(rep["ok"])

            # Opting into untrusted agent repro WITHOUT an isolated repro_runner MUST fail fast!
            rep_no_runner = run_bench(
                bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1,
                adapters={"mock": evil_mock}, allow_untrusted_agent_repro=True, repro_runner=None,
            )
            self.assertFalse(rep_no_runner["ok"])
            self.assertEqual(rep_no_runner["exit_code"], 2)
            self.assertFalse(marker.exists())

    # ------------------------------------------------------------------
    # Round-3 [P1] #2: H2 binding semantic approval pins expectation, assertion body, and target case
    # ------------------------------------------------------------------
    def test_r3_p1_h2_approval_invalidated_when_expectation_or_assertion_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qh:
            repo = Path(td)
            self._create_mini_py_repo(repo)
            old_qsf_home = os.environ.get("QSF_HOME")
            os.environ["QSF_HOME"] = qh
            try:
                init_workspace(repo, name="rev-demo-testing", isolate="auto", trust="prompt")
                run_stage_recon(repo)
                inbox = repo / ".qsf" / "inbox"
                batches = {
                    "core_scope": {
                        "classification": {"project_type": ["cli"], "criticality": {"money": "high", "save_data": "low", "privacy": "low", "safety": "low"}, "platforms": [{"os": "cli"}]},
                        "tech_stack": {"languages": ["Python"], "frameworks": ["unittest"], "commands": [{"id": "cmd-01", "cmd": "python3 -m unittest discover -s tests -v", "cwd": ".", "env_vars": {}, "source": "script", "purpose": "tests"}]},
                        "architecture": {"modules": [{"id": "core", "path": "src/core", "responsibility": "Reward"}]},
                        "features": [{"id": "F-001", "name": "Reward", "module_refs": ["core"], "acceptance_criteria": [{"acid": "AC-01", "text": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}],
                    },
                    "rules_data": {"business_rules": [{"id": "BR-001", "feature_ref": "F-001", "statement": "Reward must equal 20.", "actions": [{"aid": "A-01", "text": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}], "data_domains": []},
                    "state_inv": {"state_machines": [], "invariants": []},
                    "risk_oracle": {
                        "risks": [{"id": "R-001", "title": "Reward", "element_refs": ["BR-001"], "likelihood": 1, "impact": 1, "impact_tags": ["money"], "depth": "smoke", "tier": "P2"}],
                        "exclusions": [],
                        "oracles": [{"id": "OR-001", "level": "O2", "applies_to": ["BR-001"], "definition": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}],
                        "quality_model": {"weights": {}},
                        "environment": {"forbidden_actions": ["No destructive ops"]},
                        "open_questions": [],
                    },
                }
                for bn, pl in batches.items():
                    pf = inbox / f"{bn}.json"
                    pf.write_text(json.dumps(pl), encoding="utf-8")
                    self.assertTrue(submit_artifact(repo, f"model:{bn}", pf)["ok"])

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["verify", "--path", str(repo), "--authorize", "--json"]), 0)
                h1f = inbox / "h1.json"
                h1f.write_text("{}", encoding="utf-8")
                self.assertTrue(submit_artifact(repo, "h1", h1f)["ok"])
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["plan", "--path", str(repo), "--json"]), 0)
                    self.assertEqual(cli_main(["emit", "--path", str(repo), "--json"]), 0)
                    self.assertEqual(cli_main(["eval", "--path", str(repo), "--json"]), 0)

                vrep = json.loads((repo / ".qsf" / "verify.json").read_text(encoding="utf-8"))
                run_id_20 = vrep["runs"][0]
                cand_20 = [{
                    "binding_id": "B-01", "uid": "rule:BR-001:default", "required": True,
                    "cmd_id": "cmd-01", "env_vars": {}, "test_file": "tests/test_reward.py",
                    "test_name_pattern": "TestReward::test_reward_exact", "assertion_ref": "tests/test_reward.py#L6",
                    "oracle_ref": "OR-001", "mode": "dedicated_case", "run_id": run_id_20,
                }]
                cf = inbox / "cand.json"
                cf.write_text(json.dumps(cand_20), encoding="utf-8")
                r_pend = submit_artifact(repo, "bindings:verify", cf)
                self.assertEqual(r_pend["status"], "pending_h2_review")
                self.assertEqual(r_pend["exit_code"], 3)
                card = r_pend["pending_h2_review"][0]
                self.assertIn("approval_key", card)
                self.assertEqual(card["expectation_sha256"], compute_expectation_sha256("Reward must equal 20."))

                # Approve B-01 at H2 (snapshots exact expectation_sha256 + test_sha256 + case!)
                st_sha = json.loads((repo / ".qsf" / "state.json").read_text(encoding="utf-8"))["staging_sha256"]
                h2f = inbox / "h2.json"
                h2f.write_text(json.dumps({"approve": True, "staging_sha256": st_sha, "approved_bindings": ["B-01"]}), encoding="utf-8")
                self.assertTrue(submit_artifact(repo, "h2", h2f)["ok"])

                # Same expectation (20) + same assertion (20) -> verified!
                r_ok = submit_artifact(repo, "bindings:verify", cf)
                self.assertEqual(r_ok["status"], "verified", r_ok)

                # Now change spec expectation 20 -> 21, re-submit model + verify + H1 + plan,
                # while keeping the OLD test asserting `grant_reward() == 20`!
                (repo / "docs" / "spec.md").write_text("# Spec\n\n## Reward\nReward must equal 21.\n", encoding="utf-8")
                for part, payload in (
                    ("features", [{"id": "F-001", "name": "Reward", "module_refs": ["core"], "acceptance_criteria": [{"acid": "AC-01", "text": "Reward must equal 21.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 21."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}]),
                    ("business_rules", [{"id": "BR-001", "feature_ref": "F-001", "statement": "Reward must equal 21.", "actions": [{"aid": "A-01", "text": "Reward must equal 21.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 21."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}]),
                    ("oracles", [{"id": "OR-001", "level": "O2", "applies_to": ["BR-001"], "definition": "Reward must equal 21.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 21."}]}]),
                ):
                    pf = inbox / f"{part}21.json"
                    pf.write_text(json.dumps(payload), encoding="utf-8")
                    self.assertTrue(submit_artifact(repo, f"model:{part}", pf)["ok"])

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["verify", "--path", str(repo), "--authorize", "--json"]), 0)
                self.assertTrue(submit_artifact(repo, "h1", h1f)["ok"])
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["plan", "--path", str(repo), "--json"]), 0)
                    self.assertEqual(cli_main(["emit", "--path", str(repo), "--json"]), 0)

                vrep2 = json.loads((repo / ".qsf" / "verify.json").read_text(encoding="utf-8"))
                cand_stale = [dict(cand_20[0], run_id=vrep2["runs"][0])]
                cf2 = inbox / "cand2.json"
                cf2.write_text(json.dumps(cand_stale), encoding="utf-8")
                # Old H2 approval for expectation 20 MUST NOT verify old assertion under expectation 21!
                r_recheck = submit_artifact(repo, "bindings:verify", cf2)
                self.assertEqual(r_recheck["status"], "pending_h2_review", r_recheck)
                self.assertEqual(r_recheck["exit_code"], 3)

                # Even bare string `"B-01"` passed directly to verify_binding_candidate MUST NOT approve!
                pol = json.loads((repo / ".qsf" / "policy.json").read_text(encoding="utf-8"))
                run_rec = json.loads((repo / ".qsf" / vrep2["runs"][0] / "run.json").read_text(encoding="utf-8"))
                r_bare = verify_binding_candidate(
                    cand_stale[0], pol, run_rec, capture_source_snapshot(repo), repo,
                    h2_approved_bindings=["B-01"],
                )
                self.assertEqual(r_bare["status"], "pending_h2_review")
            finally:
                if old_qsf_home is None:
                    os.environ.pop("QSF_HOME", None)
                else:
                    os.environ["QSF_HOME"] = old_qsf_home

    # ------------------------------------------------------------------
    # Round-3 [P1] #3: Modifying source spec after H1 blocks plan, emit, and eval
    # ------------------------------------------------------------------
    def test_r3_p1_spec_edit_after_h1_blocks_plan_emit_and_eval(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qh:
            repo = Path(td)
            self._create_mini_py_repo(repo)
            old_qsf_home = os.environ.get("QSF_HOME")
            os.environ["QSF_HOME"] = qh
            try:
                init_workspace(repo, name="rev-demo-testing", isolate="auto", trust="prompt")
                run_stage_recon(repo)
                inbox = repo / ".qsf" / "inbox"
                batches = {
                    "core_scope": {
                        "classification": {"project_type": ["cli"], "criticality": {"money": "high", "save_data": "low", "privacy": "low", "safety": "low"}, "platforms": [{"os": "cli"}]},
                        "tech_stack": {"languages": ["Python"], "frameworks": ["unittest"], "commands": [{"id": "cmd-01", "cmd": "python3 -m unittest discover -s tests -v", "cwd": ".", "env_vars": {}, "source": "script", "purpose": "tests"}]},
                        "architecture": {"modules": [{"id": "core", "path": "src/core", "responsibility": "Reward"}]},
                        "features": [{"id": "F-001", "name": "Reward", "module_refs": ["core"], "acceptance_criteria": [{"acid": "AC-01", "text": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}],
                    },
                    "rules_data": {"business_rules": [{"id": "BR-001", "feature_ref": "F-001", "statement": "Reward must equal 20.", "actions": [{"aid": "A-01", "text": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}], "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}], "status": "inferred"}], "data_domains": []},
                    "state_inv": {"state_machines": [], "invariants": []},
                    "risk_oracle": {
                        "risks": [{"id": "R-001", "title": "Reward", "element_refs": ["BR-001"], "likelihood": 1, "impact": 1, "impact_tags": ["money"], "depth": "smoke", "tier": "P2"}],
                        "exclusions": [],
                        "oracles": [{"id": "OR-001", "level": "O2", "applies_to": ["BR-001"], "definition": "Reward must equal 20.", "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}]}],
                        "quality_model": {"weights": {}},
                        "environment": {"forbidden_actions": ["No destructive ops"]},
                        "open_questions": [],
                    },
                }
                for bn, pl in batches.items():
                    pf = inbox / f"{bn}.json"
                    pf.write_text(json.dumps(pl), encoding="utf-8")
                    self.assertTrue(submit_artifact(repo, f"model:{bn}", pf)["ok"])

                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["verify", "--path", str(repo), "--authorize", "--json"]), 0)
                h1f = inbox / "h1.json"
                h1f.write_text("{}", encoding="utf-8")
                self.assertTrue(submit_artifact(repo, "h1", h1f)["ok"])

                # Mutate docs/spec.md AFTER H1 (20 -> 21) without re-modeling/re-verifying!
                (repo / "docs" / "spec.md").write_text("# Spec\n\n## Reward\nReward must equal 21.\n", encoding="utf-8")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc_plan = cli_main(["plan", "--path", str(repo), "--json"])
                self.assertEqual(rc_plan, 1, f"plan MUST block when spec changed after H1:\n{buf.getvalue()}")

                # Restore spec -> plan & emit succeed -> mutate spec BEFORE eval -> eval & lint MUST block!
                (repo / "docs" / "spec.md").write_text("# Spec\n\n## Reward\nReward must equal 20.\n", encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["plan", "--path", str(repo), "--json"]), 0)
                    self.assertEqual(cli_main(["emit", "--path", str(repo), "--json"]), 0)
                (repo / "docs" / "spec.md").write_text("# Spec\n\n## Reward\nReward must equal 21.\n", encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli_main(["eval", "--path", str(repo), "--json"]), 1)
                lrep = lint_skill(
                    repo / ".qsf" / "skill-staging" / "rev-demo-testing",
                    spec_only=False, repo_root=repo, profile_path=repo / ".qsf" / "profile.json",
                )
                self.assertFalse(lrep.ok)
                self.assertTrue(any(i.rule == "consistency.spec-evidence-drift" for i in lrep.issues), lrep.to_dict())
            finally:
                if old_qsf_home is None:
                    os.environ.pop("QSF_HOME", None)
                else:
                    os.environ["QSF_HOME"] = old_qsf_home

    # ------------------------------------------------------------------
    # Round-3 [P1] #4: Same-file same-method classes keep separate IDs & never share receipts
    # ------------------------------------------------------------------
    def test_r3_p1_same_file_same_method_classes_do_not_share_receipts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "tests").mkdir()
            (repo / "tests" / "test_dup.py").write_text(
                "import unittest\n\n"
                "class TestA(unittest.TestCase):\n"
                "    def test_reward(self):\n"
                "        reward = 20\n"
                "        print('QSF_ASSERT_PASS:rule:BR-001:default:tests/test_dup.py#L7@tests/test_dup.py::TestA::test_reward', flush=True)\n"
                "        self.assertEqual(reward, 20)\n\n"
                "class TestB(unittest.TestCase):\n"
                "    def test_reward(self):\n"
                "        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                cwd=str(repo), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout)
            for parser in (_parse_runner_cases, _parse_cases_from_output):
                cases = parser(proc.stdout)
                by_id = {c["test_name"]: c for c in cases}
                self.assertIn("TestA::test_reward", by_id)
                self.assertIn("TestB::test_reward", by_id)
                self.assertEqual(
                    by_id["TestA::test_reward"].get("assertion_receipts", []),
                    ["QSF_ASSERT_PASS:rule:BR-001:default:tests/test_dup.py#L7"],
                )
                # TestB MUST NOT inherit TestA's receipt!
                self.assertEqual(by_id["TestB::test_reward"].get("assertion_receipts", []), [])

            # Ambiguous bare-method receipt `@tests/test_dup.py::test_reward` attaches to NEITHER class!
            ambig_out = proc.stdout.replace("TestA::test_reward", "test_reward")
            for parser in (_parse_runner_cases, _parse_cases_from_output):
                by_id = {c["test_name"]: c for c in parser(ambig_out)}
                self.assertEqual(by_id["TestA::test_reward"].get("assertion_receipts", []), [])
                self.assertEqual(by_id["TestB::test_reward"].get("assertion_receipts", []), [])

            # Legacy bare binding `test_name_pattern='test_reward'` MUST be rejected as ambiguous in bindings:verify!
            _init_git_repo(repo)
            snap = capture_source_snapshot(repo)
            run_rec = {
                "run_id": "runs/r1", "cmd_id": "cmd-01", "env_vars": {},
                "source_snapshot": snap, "cases": _parse_cases_from_output(proc.stdout),
            }
            policy = {
                "oracles": {
                    "OR-001": {
                        "level": "O2", "oracle_source": "intent",
                        "expectation_text": "Reward must equal 20.",
                        "expectation_sha256": compute_expectation_sha256("Reward must equal 20."),
                        "mechanical_check": {"op": "==", "value": 20},
                    }
                }
            }
            cand_ambig = {
                "binding_id": "B-01", "uid": "rule:BR-001:default", "required": True,
                "cmd_id": "cmd-01", "env_vars": {}, "test_file": "tests/test_dup.py",
                "test_name_pattern": "test_reward", "assertion_ref": "tests/test_dup.py#L7",
                "oracle_ref": "OR-001", "mode": "assertion_trace", "run_id": "runs/r1",
            }
            r_amb = verify_binding_candidate(cand_ambig, policy, run_rec, snap, repo)
            self.assertEqual(r_amb["status"], "rejected")
            self.assertTrue(any("multiple cases" in e for e in r_amb["errors"]), r_amb)

            # Full class-qualified `TestA::test_reward` verifies cleanly; `TestB::test_reward` lacks receipt!
            cand_a = dict(cand_ambig, test_name_pattern="TestA::test_reward")
            r_a = verify_binding_candidate(cand_a, policy, run_rec, snap, repo)
            self.assertEqual(r_a["status"], "verified", r_a)
            cand_b = dict(cand_ambig, test_name_pattern="TestB::test_reward", assertion_ref="tests/test_dup.py#L11")
            self.assertEqual(verify_binding_candidate(cand_b, policy, run_rec, snap, repo)["status"], "rejected")

    # ------------------------------------------------------------------
    # Round-3 [P1] #5, #6 & A3 incomplete-arm stats: env crash, wrong attribution, A2 load event, 1 hit + 1 invalid != 50%
    # ------------------------------------------------------------------
    def test_r3_p1_agent_env_crash_attribution_a2_load_event_and_incomplete_a3_stats(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_repo = root / "base"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            _init_git_repo(base_repo)
            base_sha = _git(base_repo, "rev-parse", "HEAD")

            frozen = root / "demo-testing"
            frozen.mkdir()
            (frozen / "SKILL.md").write_text(
                "---\nname: \"demo-testing\"\ndescription: \"Tests demo-testing app. Use when testing demo.\"\n---\n\n"
                "# demo-testing\n\n## Red lines\n- No destructive operations.\n",
                encoding="utf-8",
            )

            # Part A: A0 & A2 reject env crash (exit 78, 0 cases) as invalid_run AND reject wrong attribution!
            bdir_crash = root / "bench_crash"
            (bdir_crash / "bugs").mkdir(parents=True)
            (bdir_crash / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            crash_verify = f"{sys.executable} -c 'import app, sys; print(\"test_val (test_app.T.test_val) ... ok\") if app.VALUE == 20 else sys.exit(78)'"
            (bdir_crash / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = {json.dumps(crash_verify)}\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward nineteen instead twenty"\n',
                encoding="utf-8",
            )
            loaded_mock = MockAgentAdapter(
                lambda p, cwd, sd: {
                    "transcript": json.dumps({
                        "title": "Reward bug",
                        "files": ["app.py"],
                        "symptom": "reward nineteen instead twenty",
                        "root_cause": "reward nineteen instead twenty",
                        "repro": ["python3 -m unittest"],
                    }),
                    "loaded_skill_events": [make_verified_skill_load_event(d) for d in sd],
                }
            )
            rep_crash = run_bench(
                bdir_crash, base_repo, arms=("A0", "A2"), agent_names=("mock",),
                split="held-out", repeat=1, frozen_skill_dir=frozen, adapters={"mock": loaded_mock},
            )
            self.assertFalse(rep_crash["ok"])
            self.assertEqual(rep_crash["status"], "incomplete")
            self.assertEqual(rep_crash["metrics"]["arms"]["A0"]["invalid_runs"], 1)
            self.assertEqual(rep_crash["metrics"]["arms"]["A2"]["invalid_runs"], 1)
            self.assertIsNone(rep_crash["metrics"]["arms"]["A0"]["mean_single_run_detection"])
            self.assertIsNone(rep_crash["metrics"]["arms"]["A2"]["mean_single_run_detection"])

            # Part B: Valid verifier + wrong attribution scores 0.0; A2 WITHOUT verifiable load event -> invalid_run!
            bdir_ok = root / "bench_ok"
            (bdir_ok / "bugs").mkdir(parents=True)
            (bdir_ok / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            (bdir_ok / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward nineteen instead twenty"\n',
                encoding="utf-8",
            )
            # Wrong attribution (database timeout) -> scores 0.0 even with passing evaluator verifier!
            wrong_attr_mock = MockAgentAdapter(
                lambda p, cwd, sd: {
                    "transcript": json.dumps({
                        "title": "DB timeout",
                        "files": ["app.py"],
                        "symptom": "database socket timeout",
                        "root_cause": "postgresql connection pool exhausted",
                        "repro": ["python3 -m unittest"],
                    }),
                    "loaded_skill_events": [make_verified_skill_load_event(d) for d in sd],
                }
            )
            rep_attr = run_bench(
                bdir_ok, base_repo, arms=("A0",), agent_names=("mock",),
                split="held-out", repeat=1, adapters={"mock": wrong_attr_mock},
            )
            self.assertTrue(rep_attr["ok"])
            self.assertEqual(rep_attr["metrics"]["arms"]["A0"]["mean_single_run_detection"], 0.0)
            self.assertTrue(rep_attr["runs"][0]["reason"].startswith("attribution_mismatch"), rep_attr["runs"][0])

            # A2 adapter that does NOT emit verifiable load event (only SKILL.md exists on disk!) -> invalid_run & incomplete!
            unloaded_mock = MockAgentAdapter(
                lambda p, cwd, sd: json.dumps({
                    "title": "Reward bug",
                    "files": ["app.py"],
                    "symptom": "reward nineteen instead twenty",
                    "root_cause": "reward nineteen instead twenty",
                    "repro": ["python3 -m unittest"],
                })
            )
            rep_unload = run_bench(
                bdir_ok, base_repo, arms=("A0", "A2"), agent_names=("mock",),
                split="held-out", repeat=1, frozen_skill_dir=frozen, adapters={"mock": unloaded_mock},
            )
            self.assertFalse(rep_unload["ok"])
            self.assertEqual(rep_unload["status"], "incomplete")
            self.assertEqual(rep_unload["metrics"]["arms"]["A0"]["status"], "complete")
            self.assertEqual(rep_unload["metrics"]["arms"]["A2"]["status"], "incomplete")
            self.assertIsNone(rep_unload["metrics"]["arms"]["A2"]["mean_single_run_detection"])
            self.assertEqual(rep_unload["metrics"]["paired_A2_vs_A0"]["status"], "incomplete")
            a2_run = next(r for r in rep_unload["runs"] if r["arm"] == "A2")
            self.assertEqual(a2_run["status"], "invalid_run")
            self.assertEqual(a2_run["reason"], "missing_host_skill_load_evidence")
            self.assertFalse(a2_run["skill_load_evidence"]["verified_skill_loaded"])

            # Part C: A3 with 1 valid hit + 1 invalid run MUST mark arm incomplete (NEVER report 50%!)
            bdir_mix = root / "bench_mix"
            (bdir_mix / "bugs").mkdir(parents=True)
            # B-01: real unittest failure (valid hit = 1.0)
            (bdir_mix / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            (bdir_mix / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'suite_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward nineteen"\n',
                encoding="utf-8",
            )
            # B-02: env crash returning exit 78 with 0 cases (invalid_run)
            (bdir_mix / "bugs" / "B-02.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 18\n", encoding="utf-8")
            (bdir_mix / "bugs" / "B-02.toml").write_text(
                f'id = "B-02"\ncategory = "business"\npatch = "B-02.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'suite_cmd = {json.dumps(crash_verify)}\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward eighteen"\n',
                encoding="utf-8",
            )
            rep_mix = run_bench(bdir_mix, base_repo, arms=("A3",), split="held-out", repeat=1)
            self.assertFalse(rep_mix["ok"])
            self.assertEqual(rep_mix["status"], "incomplete")
            self.assertEqual(rep_mix["exit_code"], 2)
            a3_m = rep_mix["metrics"]["arms"]["A3"]
            self.assertEqual(a3_m["status"], "incomplete")
            self.assertEqual(a3_m["invalid_runs"], 1)
            self.assertEqual(a3_m["valid_trials"], 1)
            self.assertEqual(a3_m["expected_trials"], 2)
            self.assertIsNone(a3_m["mean_single_run_detection"])
            self.assertEqual(a3_m["per_bug_p"]["B-01"], 1.0)
            self.assertIsNone(a3_m["per_bug_p"]["B-02"])

    # ------------------------------------------------------------------
    # Round-3 [P2] #7: GTP deadline interrupts blocking large (256 KiB) stdin write promptly
    # ------------------------------------------------------------------
    def test_r3_p2_gtp_deadline_interrupts_large_256kib_stdin_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            slow_reader = d / "slow_stdin_gtp.py"
            slow_reader.write_text(
                "import json, sys, time\n"
                "time.sleep(0.5)\n"
                "for line in sys.stdin:\n"
                "    print(json.dumps({'ok': True}), flush=True)\n",
                encoding="utf-8",
            )
            big_req = {"op": "load", "blob": "X" * (256 * 1024)}
            client = GTPClient(f"{sys.executable} {slow_reader}", d)
            t0 = time.monotonic()
            try:
                with self.assertRaises(TimeoutError):
                    client.call(big_req, deadline=t0 + 0.05)
            finally:
                client.close(force_kill=True)
            elapsed = time.monotonic() - t0
            # Must abort write promptly near 0.05s, NEVER block for 0.38s-0.50s!
            self.assertLess(elapsed, 0.25, f"GTP stdin write ignored deadline (took {elapsed:.3f}s)")

            # Also test via gtp_run_script with a 256 KiB request line
            script_f = d / "big.jsonl"
            script_f.write_text(json.dumps(big_req) + "\n", encoding="utf-8")
            t1 = time.monotonic()
            res = gtp_run_script(f"{sys.executable} {slow_reader}", d, script_f, timeout_s=0.05)
            elapsed2 = time.monotonic() - t1
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "timeout")
            self.assertLess(elapsed2, 0.25, f"gtp_run_script write ignored deadline (took {elapsed2:.3f}s)")

    # ------------------------------------------------------------------
    # Round-4 [P1] #1: Bench evaluates verify_cmd on pristine injected snapshot even if Agent edits work_repo
    # ------------------------------------------------------------------
    def test_r4_p1_bench_evaluates_pristine_snapshot_when_agent_fixes_code(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_repo = root / "base"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            _init_git_repo(base_repo)
            base_sha = _git(base_repo, "rev-parse", "HEAD")

            bdir = root / "bench"
            (bdir / "bugs").mkdir(parents=True)
            (bdir / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            (bdir / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward nineteen instead twenty"\n',
                encoding="utf-8",
            )

            finding_json = json.dumps({
                "title": "Reward off by one",
                "files": ["app.py"],
                "symptom": "reward returns nineteen instead of twenty",
                "root_cause": "app.VALUE returns nineteen instead of twenty",
                "repro": ["python3 -m unittest discover -s tests -v"],
            })

            def report_and_fix(prompt, cwd, sdirs):
                # Agent helpfully fixes app.py inside its writable work_repo after finding the bug!
                (cwd / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
                return finding_json

            rep_report_only = run_bench(
                bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1,
                adapters={"mock": MockAgentAdapter(lambda p, cwd, sd: finding_json)},
            )
            rep_report_and_fix = run_bench(
                bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1,
                adapters={"mock": MockAgentAdapter(report_and_fix)},
            )
            self.assertTrue(rep_report_only["ok"])
            self.assertTrue(rep_report_and_fix["ok"])
            # Both MUST score 1.0 (Agent fixing work_repo MUST NOT flip evaluator scoring to 0.0!)
            self.assertEqual(rep_report_only["metrics"]["arms"]["A0"]["mean_single_run_detection"], 1.0)
            self.assertEqual(rep_report_and_fix["metrics"]["arms"]["A0"]["mean_single_run_detection"], 1.0)

    # ------------------------------------------------------------------
    # Round-4 [P1] #2: A2 rejects failed SKILL.md open text, bare names, wrong path, and wrong digest
    # ------------------------------------------------------------------
    def test_r4_p1_a2_rejects_failed_skill_open_and_requires_verified_path_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_repo = root / "base"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            _init_git_repo(base_repo)
            base_sha = _git(base_repo, "rev-parse", "HEAD")

            frozen = root / "demo-testing"
            frozen.mkdir()
            (frozen / "SKILL.md").write_text(
                "---\nname: \"demo-testing\"\ndescription: \"Tests demo-testing app. Use when testing demo.\"\n---\n\n"
                "# demo-testing\n\n## Red lines\n- No destructive operations.\n",
                encoding="utf-8",
            )

            bdir = root / "bench"
            (bdir / "bugs").mkdir(parents=True)
            (bdir / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            (bdir / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward nineteen instead twenty"\n',
                encoding="utf-8",
            )

            finding_line = json.dumps({
                "title": "Reward bug",
                "files": ["app.py"],
                "symptom": "reward nineteen instead twenty",
                "root_cause": "reward nineteen instead twenty",
                "repro": ["python3 -m unittest"],
            })

            # 1. Freeform error mentioning SKILL.md path MUST NOT count as loaded!
            failed_open_mock = MockAgentAdapter(
                lambda p, cwd, sd: f"Error: failed to open .agents/skills/demo-testing/SKILL.md: Permission denied\n{finding_line}"
            )
            rep_fail_open = run_bench(
                bdir, base_repo, arms=("A2",), agent_names=("mock",), split="held-out", repeat=1,
                frozen_skill_dir=frozen, adapters={"mock": failed_open_mock},
            )
            self.assertFalse(rep_fail_open["ok"])
            self.assertEqual(rep_fail_open["runs"][0]["status"], "invalid_run")
            self.assertFalse(rep_fail_open["runs"][0]["skill_load_evidence"]["verified_skill_loaded"])

            # 2. Bare skill name without path & digest MUST NOT count as loaded!
            bare_name_mock = MockAgentAdapter(lambda p, cwd, sd: {"transcript": finding_line, "loaded_skills": ["demo-testing"]})
            rep_bare = run_bench(
                bdir, base_repo, arms=("A2",), agent_names=("mock",), split="held-out", repeat=1,
                frozen_skill_dir=frozen, adapters={"mock": bare_name_mock},
            )
            self.assertFalse(rep_bare["ok"])
            self.assertFalse(rep_bare["runs"][0]["skill_load_evidence"]["verified_skill_loaded"])

            # 3. Structured event with wrong digest MUST NOT count as loaded!
            wrong_sha_mock = MockAgentAdapter(
                lambda p, cwd, sd: {
                    "transcript": finding_line,
                    "loaded_skill_events": [{
                        "event": "skill_loaded", "status": "ok", "skill_name": "demo-testing",
                        "path": str((sd[0] / "SKILL.md").resolve()), "skill_md_sha256": "sha256:" + "0" * 64,
                    }],
                }
            )
            rep_bad_sha = run_bench(
                bdir, base_repo, arms=("A2",), agent_names=("mock",), split="held-out", repeat=1,
                frozen_skill_dir=frozen, adapters={"mock": wrong_sha_mock},
            )
            self.assertFalse(rep_bad_sha["ok"])
            self.assertFalse(rep_bad_sha["runs"][0]["skill_load_evidence"]["verified_skill_loaded"])

            # 4. Structured event with status="failed" MUST NOT count as loaded!
            failed_ev_mock = MockAgentAdapter(
                lambda p, cwd, sd: {
                    "transcript": finding_line,
                    "loaded_skill_events": [dict(make_verified_skill_load_event(sd[0]), status="failed")],
                }
            )
            rep_fail_ev = run_bench(
                bdir, base_repo, arms=("A2",), agent_names=("mock",), split="held-out", repeat=1,
                frozen_skill_dir=frozen, adapters={"mock": failed_ev_mock},
            )
            self.assertFalse(rep_fail_ev["ok"])
            self.assertFalse(rep_fail_ev["runs"][0]["skill_load_evidence"]["verified_skill_loaded"])

            # 5. Genuine verified event (matching path + exact digest + status="ok") succeeds cleanly!
            good_ev_mock = MockAgentAdapter(
                lambda p, cwd, sd: {
                    "transcript": finding_line,
                    "loaded_skill_events": [make_verified_skill_load_event(sd[0])],
                }
            )
            rep_good = run_bench(
                bdir, base_repo, arms=("A2",), agent_names=("mock",), split="held-out", repeat=1,
                frozen_skill_dir=frozen, adapters={"mock": good_ev_mock},
            )
            self.assertTrue(rep_good["ok"], rep_good)
            self.assertTrue(rep_good["runs"][0]["skill_load_evidence"]["verified_skill_loaded"])
            self.assertEqual(rep_good["metrics"]["arms"]["A2"]["mean_single_run_detection"], 1.0)

    # ------------------------------------------------------------------
    # Round-4 [P1] #3: unittest import/collection error (`_FailedTest`) marked invalid_run, NOT 0% valid miss
    # ------------------------------------------------------------------
    def test_r4_p1_unittest_collection_failedtest_marked_invalid_not_valid_miss(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_repo = root / "base"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            _init_git_repo(base_repo)
            base_sha = _git(base_repo, "rev-parse", "HEAD")

            # Patch breaks import in app.py -> unittest discovery emits ONLY `unittest.loader._FailedTest`!
            bdir = root / "bench_collect"
            (bdir / "bugs").mkdir(parents=True)
            (bdir / "bugs" / "B-01.patch").write_text(
                "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+import nonexistent_broken_module_xyz\n",
                encoding="utf-8",
            )
            (bdir / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                f'verify_cmd = "{sys.executable} -m unittest discover -s tests -v"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "broken import"\n',
                encoding="utf-8",
            )

            rep_a3 = run_bench(
                bdir, base_repo, arms=("A3",), split="held-out", repeat=1,
                suite_cmd=f"{sys.executable} -m unittest discover -s tests -v",
            )
            self.assertFalse(rep_a3["ok"])
            self.assertEqual(rep_a3["status"], "incomplete")
            self.assertEqual(rep_a3["runs"][0]["status"], "invalid_run")
            self.assertEqual(rep_a3["runs"][0]["reason"], "test_collection_or_import_error")
            self.assertIsNone(rep_a3["metrics"]["arms"]["A3"]["mean_single_run_detection"])

            # A0 with same verify_cmd ALSO marks collection failure as invalid_run!
            rep_a0 = run_bench(
                bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1,
                adapters={"mock": MockAgentAdapter(lambda p, cwd, sd: json.dumps({"title": "x", "files": ["app.py"], "symptom": "broken import", "root_cause": "broken import", "repro": ["python3 -m unittest"]}))},
            )
            self.assertFalse(rep_a0["ok"])
            self.assertEqual(rep_a0["runs"][0]["status"], "invalid_run")
            self.assertIn("test_collection_or_import_error", rep_a0["runs"][0]["reason"])

    # ------------------------------------------------------------------
    # Round-4 [P1] #4 & [P2] #5: Missing scorer / --repeat 0 fail fast + README bench CLI matches parser
    # ------------------------------------------------------------------
    def test_r4_p1_missing_scorer_zero_repeat_fail_fast_and_readme_bench_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_repo = root / "base"
            (base_repo / "tests").mkdir(parents=True)
            (base_repo / "app.py").write_text("VALUE = 20\n", encoding="utf-8")
            (base_repo / "tests" / "test_app.py").write_text(
                "import unittest, app\nclass T(unittest.TestCase):\n    def test_val(self): self.assertEqual(app.VALUE, 20)\n",
                encoding="utf-8",
            )
            _init_git_repo(base_repo)
            base_sha = _git(base_repo, "rev-parse", "HEAD")

            # Bug TOML with ONLY prose repro_oracle (no verify_cmd, no judge_fn!) -> MUST fail fast (exit 2)!
            bdir = root / "bench_unscorable"
            (bdir / "bugs").mkdir(parents=True)
            (bdir / "bugs" / "B-01.patch").write_text("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 20\n+VALUE = 19\n", encoding="utf-8")
            (bdir / "bugs" / "B-01.toml").write_text(
                f'id = "B-01"\ncategory = "business"\npatch = "B-01.patch"\nbase_commit = "{base_sha}"\nsplit = "held-out"\nseverity = "S2"\n'
                'repro_oracle = "Check VALUE equals 20"\n'
                '[expect]\nfiles_any = ["app.py"]\nroot_cause = "reward nineteen"\n',
                encoding="utf-8",
            )
            rep_no_scorer = run_bench(
                bdir, base_repo, arms=("A0",), agent_names=("mock",), split="held-out", repeat=1,
                adapters={"mock": MockAgentAdapter(lambda p, cwd, sd: "{}")},
            )
            self.assertFalse(rep_no_scorer["ok"])
            self.assertEqual(rep_no_scorer["status"], "error")
            self.assertEqual(rep_no_scorer["exit_code"], 2)
            self.assertEqual(rep_no_scorer["runs"], [])
            self.assertIn("no executable scorer", rep_no_scorer["error"])

            # CLI `--repeat 0` MUST return exit 2 (NEVER `complete` with 0 runs)!
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_zero = cli_main([
                    "bench", "run",
                    "--bench-dir", str(bdir),
                    "--base-repo", str(base_repo),
                    "--arms", "A3",
                    "--split", "held-out",
                    "--repeat", "0",
                ])
            self.assertEqual(rc_zero, 2, buf.getvalue())
            zero_payload = json.loads(buf.getvalue())
            self.assertFalse(zero_payload["ok"])
            self.assertEqual(zero_payload["status"], "error")

            # Empty trial lists in compute_bench_metrics MUST be marked incomplete (NEVER complete 0.0)
            m_empty = compute_bench_metrics({"A0": {"B-01": []}})
            self.assertEqual(m_empty["arms"]["A0"]["status"], "incomplete")
            self.assertIsNone(m_empty["arms"]["A0"]["mean_single_run_detection"])

            # README bench example MUST parse cleanly with real CLI parser!
            readme_text = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
            self.assertIn("qsf bench run", readme_text)
            self.assertIn("--bench-dir", readme_text)
            self.assertIn("--base-repo", readme_text)
            parsed_args = build_parser().parse_args([
                "bench", "run",
                "--bench-dir", "./bench-suite",
                "--base-repo", "./target-repo",
                "--arms", "A0,A2,A3",
                "--agents", "mock",
                "--split", "held-out",
                "--repeat", "3",
                "--frozen-skill", "./frozen-skill/demo-testing",
            ])
            self.assertEqual(parsed_args.command, "bench")
            self.assertEqual(parsed_args.b_action, "run")
            self.assertEqual(parsed_args.repeat, 3)


if __name__ == "__main__":
    unittest.main()
