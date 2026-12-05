"""End-to-end test: S0 init -> S7 install, clean-clone qsf_rt.py runtime, and Path A/B refresh."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qsf.conductor import init_workspace, next_task, run_stage_recon, submit_artifact
from qsf.emit import emit_skill_staging, install_skill
from qsf.evals import run_stage_eval
from qsf.plan import build_plan_bundle
from qsf.refresh import check_freshness, run_refresh
from qsf.runtime_eval import compute_expectation_sha256, compute_staging_sha256
from qsf.verify import run_verify


def _git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=str(cwd), text=True).strip()


class TestPipelineE2E(unittest.TestCase):
    def _build_sample_repo(self, root: Path) -> None:
        (root / "src" / "core").mkdir(parents=True)
        (root / "tests").mkdir()
        (root / "docs").mkdir()
        (root / "pyproject.toml").write_text('[project]\nname = "demo-app"\nversion = "0.1.0"\n', encoding="utf-8")
        (root / "docs" / "spec.md").write_text("# Spec\n\n## Reward\nReward must equal 20.\n", encoding="utf-8")
        (root / "src" / "core" / "reward.py").write_text("def grant_reward() -> int:\n    return 20\n", encoding="utf-8")
        (root / "tests" / "test_reward.py").write_text(
            "import unittest\n"
            "from src.core.reward import grant_reward\n\n"
            "class TestReward(unittest.TestCase):\n"
            "    def test_reward_exact(self):\n"
            "        self.assertEqual(grant_reward(), 20)\n",
            encoding="utf-8",
        )
        (root / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
        _git(root, "init", "-q")
        _git(root, "config", "user.email", "test@qsf.local")
        _git(root, "config", "user.name", "QSF Test")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "initial")

    def test_full_s0_to_s7_clean_clone_runtime_and_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qhome:
            repo = Path(td)
            trust_dir = Path(qhome)
            self._build_sample_repo(repo)

            # S0: init
            init_res = init_workspace(repo, name="demo-app-testing", isolate="auto", trust="prompt")
            self.assertTrue(init_res["ok"])
            self.assertEqual((repo / ".qsf" / ".gitignore").read_text(encoding="utf-8").strip(), "*")
            self.assertEqual(next_task(repo)["stage"], "recon")

            # S1: recon
            rec_res = run_stage_recon(repo)
            self.assertTrue(rec_res["ok"])
            self.assertEqual(next_task(repo)["stage"], "model")
            self.assertEqual(next_task(repo)["part"], "core_scope")

            # S2: submit 5 cohesive batches (ux_game auto-skipped for CLI repo!)
            inbox = repo / ".qsf" / "inbox"
            batches = {
                "core_scope": {
                    "classification": {
                        "project_type": ["cli"],
                        "criticality": {"money": "high", "save_data": "med", "privacy": "low", "safety": "low"},
                        "platforms": [{"os": "cli"}],
                    },
                    "tech_stack": {
                        "languages": ["Python"],
                        "frameworks": ["unittest"],
                        "commands": [
                            {
                                "id": "cmd-01",
                                "cmd": "python3 -m unittest discover -s tests -v",
                                "cwd": ".",
                                "env_vars": {},
                                "source": "script",
                                "purpose": "Run unit tests",
                            }
                        ],
                    },
                    "architecture": {"modules": [{"id": "core", "path": "src/core", "responsibility": "Reward logic"}]},
                    "features": [
                        {
                            "id": "F-001",
                            "name": "Reward grant",
                            "module_refs": ["core"],
                            "user_value": "high",
                            "acceptance_criteria": [
                                {
                                    "acid": "AC-01",
                                    "text": "Reward must equal 20.",
                                    "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}],
                                }
                            ],
                            "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2", "quote": "return 20"}],
                            "status": "inferred",
                        }
                    ],
                },
                "rules_data": {
                    "business_rules": [
                        {
                            "id": "BR-001",
                            "feature_ref": "F-001",
                            "statement": "Reward must equal 20.",
                            "conditions": [{"name": "a"}, {"name": "b"}, {"name": "c"}],
                            "actions": [
                                {
                                    "aid": "A-01",
                                    "text": "Reward must equal 20.",
                                    "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}],
                                }
                            ],
                            "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}],
                            "status": "inferred",
                        }
                    ],
                    "data_domains": [
                        {
                            "id": "DD-001",
                            "field": "reward",
                            "type": "int",
                            "boundaries": [0, 20],
                            "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}],
                            "status": "inferred",
                        }
                    ],
                },
                "state_inv": {
                    "state_machines": [],
                    "invariants": [
                        {
                            "id": "INV-001",
                            "statement": "Reward is always non-negative",
                            "kind": "bound",
                            "evidence": [{"kind": "code", "ref": "src/core/reward.py#L1-L2"}],
                            "status": "inferred",
                        }
                    ],
                },
                "risk_oracle": {
                    "risks": [
                        {
                            "id": "R-001",
                            "title": "Reward calculation error",
                            "element_refs": ["F-001", "BR-001"],
                            "likelihood": 1,
                            "impact": 1,
                            "impact_tags": ["money"],
                            "depth": "smoke",
                            "tier": "P2",
                        }
                    ],
                    "exclusions": [],
                    "oracles": [
                        {
                            "id": "OR-001",
                            "level": "O2",
                            "applies_to": ["BR-001", "F-001"],
                            "definition": "Reward must equal 20.",
                            "expectation_evidence": [{"kind": "doc", "ref": "docs/spec.md#Reward", "quote": "Reward must equal 20."}],
                        }
                    ],
                    "quality_model": {"weights": {}},
                    "environment": {"forbidden_actions": ["禁止发布或修改生产数据"]},
                    "open_questions": [
                        {
                            "id": "Q-001",
                            "expectation_ref": "OR-001",
                            "question": "Confirm reward is 20?",
                            "blocks": ["BR-001"],
                            "default_assumption": "20",
                        }
                    ],
                },
            }
            for bname, payload in batches.items():
                pfile = inbox / f"{bname}.json"
                pfile.write_text(json.dumps(payload), encoding="utf-8")
                res = submit_artifact(repo, f"model:{bname}", pfile)
                self.assertTrue(res["ok"], res)

            # Verify CLI auto-elevated R-001 impact=5 -> P0 deep!
            prof = json.loads((repo / ".qsf" / "profile.json").read_text(encoding="utf-8"))
            self.assertEqual(prof["risks"][0]["impact"], 5)
            self.assertEqual(prof["risks"][0]["tier"], "P0")
            self.assertEqual(prof["risks"][0]["depth"], "deep")
            self.assertEqual(next_task(repo)["stage"], "verify")

            # S3: verify blocks (exit 3) without host trust authorization!
            recon = json.loads((repo / ".qsf" / "recon.json").read_text(encoding="utf-8"))
            v_block = run_verify(repo, prof, recon, authorize=False, trust_config_dir=trust_dir)
            self.assertEqual(v_block["exit_code"], 3)
            self.assertEqual(len(v_block["untrusted_commands"]), 1)

            # Now authorize in isolated trust_dir -> executes cleanly!
            v_ok = run_verify(repo, prof, recon, authorize=True, trust_config_dir=trust_dir)
            self.assertEqual(v_ok["exit_code"], 0)
            self.assertEqual(v_ok["commands"][0]["result"], "pass")
            self.assertTrue(Path(v_ok["h1_questions"]).is_file())
            h1_tmpl = json.loads(Path(v_ok["h1_answers"]).read_text(encoding="utf-8"))
            self.assertEqual(h1_tmpl["Q-001"]["decision"], "unanswered")

            # H1: wrong expectation_sha256 rejected; matching hash upgrades to confirmed
            bad_h1 = inbox / "h1-bad.json"
            bad_h1.write_text(json.dumps({"Q-001": {"decision": "confirmed", "expectation_ref": "OR-001", "expectation_sha256": "sha256:" + "0" * 64}}), encoding="utf-8")
            self.assertFalse(submit_artifact(repo, "h1", bad_h1)["ok"])

            good_h1 = inbox / "h1-good.json"
            good_h1.write_text(
                json.dumps({
                    "Q-001": {
                        "decision": "confirmed",
                        "expectation_ref": "OR-001",
                        "expectation_sha256": compute_expectation_sha256("Reward must equal 20."),
                        "answer": "Confirmed: 20",
                    }
                }),
                encoding="utf-8",
            )
            self.assertTrue(submit_artifact(repo, "h1", good_h1)["ok"])
            self.assertEqual(next_task(repo)["stage"], "plan")

            # S4: plan
            prof = json.loads((repo / ".qsf" / "profile.json").read_text(encoding="utf-8"))
            bundle = build_plan_bundle(repo, prof, recon=recon, verify_report=v_ok)
            for k in ("plan", "universe", "policy", "index", "profile"):
                (repo / ".qsf" / f"{k}.json").write_text(json.dumps(bundle[k], indent=2), encoding="utf-8")

            # Verify a binding via `bindings:verify` using real verify run_id!
            run_id = v_ok["runs"][0]["run_id"]
            # Add mechanical_check to policy for AST verification
            pol_p = repo / ".qsf" / "policy.json"
            pol = json.loads(pol_p.read_text(encoding="utf-8"))
            pol["oracles"]["OR-001"]["mechanical_check"] = {"op": "==", "value": 20}
            pol_p.write_text(json.dumps(pol, indent=2), encoding="utf-8")

            bc_file = inbox / "bindings.json"
            bc_file.write_text(
                json.dumps([{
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
                    "run_id": run_id,
                }]),
                encoding="utf-8",
            )
            bv = submit_artifact(repo, "bindings:verify", bc_file)
            self.assertTrue(bv["ok"], bv)

            # S5: emit
            em = emit_skill_staging(
                repo, "demo-app-testing", bundle["profile"], bundle["plan"], bundle["universe"], pol, bundle["index"],
                recon=recon, verify_report=v_ok,
            )
            self.assertTrue(em["ok"])
            staging = Path(em["staging_dir"])
            self.assertNotIn("staging_sha256", json.loads((staging / "manifest.json").read_text(encoding="utf-8")))
            self.assertEqual(em["staging_sha256"], compute_staging_sha256(staging))

            # S6: eval (full lint == 0 errors)
            ev = run_stage_eval(repo)
            self.assertTrue(ev["ok"], ev)
            self.assertEqual(ev["lint"]["errors"], 0)
            self.assertEqual(ev["next_stage"], "h2")

            # Install MUST block before H2 approval
            self.assertEqual(install_skill(repo)["exit_code"], 3)

            # H2: approve with exact staging_sha256
            h2_file = inbox / "h2.json"
            h2_file.write_text(json.dumps({"approve": True, "staging_sha256": em["staging_sha256"], "notes": "LGTM"}), encoding="utf-8")
            self.assertTrue(submit_artifact(repo, "h2", h2_file)["ok"])

            # S7: install
            inst = install_skill(repo, mirrors=("claude",))
            self.assertTrue(inst["ok"], inst)
            self.assertTrue((repo / ".agents" / "skills" / "demo-app-testing" / "SKILL.md").is_file())
            self.assertTrue((repo / ".claude" / "skills" / "demo-app-testing").is_symlink())
            self.assertIn("<!-- qsf:pointer start -->", (repo / "AGENTS.md").read_text(encoding="utf-8"))

            # Commit installed SKILL and DELETE `.qsf/` -> TRUE CLEAN CLONE!
            _git(repo, "add", ".agents", ".claude", "AGENTS.md")
            _git(repo, "commit", "-q", "-m", "install generated skill")
            shutil.rmtree(repo / ".qsf")
            self.assertFalse((repo / ".qsf").exists())

            # Run single-file qsf_rt.py in clean clone without `.qsf/`!
            rt = repo / ".agents" / "skills" / "demo-app-testing" / "scripts" / "qsf_rt.py"
            out_env = json.loads(subprocess.check_output([sys.executable, str(rt), "env", "--json"], cwd=str(repo), text=True))
            self.assertIn("source_snapshot", out_env)

            # Freshness fresh (exit 0) and frozen_bench (exit 0)
            p_fr = subprocess.run([sys.executable, str(rt), "freshness", "--json"], cwd=str(repo), capture_output=True, text=True)
            self.assertEqual(p_fr.returncode, 0, p_fr.stdout)
            env_frozen = dict(os.environ, QSF_BENCH_FROZEN="1")
            p_fb = subprocess.run([sys.executable, str(rt), "freshness", "--json"], cwd=str(repo), env=env_frozen, capture_output=True, text=True)
            self.assertEqual(p_fb.returncode, 0)
            self.assertEqual(json.loads(p_fb.stdout)["mode"], "frozen_bench")

            # qsf_rt run blocks destructive raw command
            p_dest = subprocess.run([sys.executable, str(rt), "run", "--raw", "rm -rf /tmp/x"], cwd=str(repo), capture_output=True, text=True)
            self.assertEqual(p_dest.returncode, 2)

            # qsf_rt quick on clean repo -> PASS (no_test_impact)
            p_q0 = subprocess.run([sys.executable, str(rt), "quick", "--diff", "HEAD", "--json"], cwd=str(repo), capture_output=True, text=True)
            self.assertEqual(p_q0.returncode, 0, p_q0.stdout)
            self.assertEqual(json.loads(p_q0.stdout)["reason"], "no_test_impact")

            # qsf_rt finding + judge-log
            p_fn = subprocess.run(
                [sys.executable, str(rt), "finding", "new", "--title", "Sample finding", "--category", "business", "--severity", "S2",
                 "--expected", "20", "--actual", "19", "--files", "src/core/reward.py", "--repro", "run test", "--evidence", "runs/r1"],
                cwd=str(repo), capture_output=True, text=True,
            )
            self.assertEqual(p_fn.returncode, 0, p_fn.stdout)
            p_jl = subprocess.run(
                [sys.executable, str(rt), "judge-log", "--check-id", "UX-1", "--verdict", "no", "--evidence", "shot.png"],
                cwd=str(repo), capture_output=True, text=True,
            )
            self.assertEqual(p_jl.returncode, 0)
            self.assertEqual(json.loads(p_jl.stdout)["record"]["final_verdict"], "pending_second_review")

            # Edit human block in installed SKILL & drift docs/spec.md -> Refresh Path B (no .qsf/profile.json)!
            s_md = repo / ".agents" / "skills" / "demo-app-testing" / "SKILL.md"
            s_md.write_text(
                s_md.read_text(encoding="utf-8").replace("<!-- /qsf:human -->", "- 自定义人工红线保留验证\n<!-- /qsf:human -->", 1),
                encoding="utf-8",
            )
            (repo / "docs" / "spec.md").write_text("# Spec\n\n## Reward\nReward must equal 25.\n", encoding="utf-8")

            fr_check = check_freshness(repo)
            self.assertEqual(fr_check["exit_code"], 20)

            ref_b = run_refresh(repo)
            self.assertTrue(ref_b["ok"])
            self.assertEqual(ref_b["mode"], "path_b_state_preserving_rebuild")
            saved_hb = json.loads((repo / ".qsf" / "preserved-human-blocks.json").read_text(encoding="utf-8"))
            self.assertIn("自定义人工红线保留验证", saved_hb["SKILL.md#red-lines"])


if __name__ == "__main__":
    unittest.main()
