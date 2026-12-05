"""Positive and negative tests for every QSF JSON Schema and KB TOML file."""

from __future__ import annotations

import copy
import tomllib
import unittest
from pathlib import Path

from qsf.schema import load_schema, validate

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas"
KB = ROOT / "kb"
HEX64 = "sha256:" + ("a" * 64)
SNAP = {"commit": "d3eff11", "dirty": False, "tree_sha": "7a1f2b3"}


class TestSchemasAndKB(unittest.TestCase):
    def test_all_kb_tomls_parse(self) -> None:
        tomls = sorted(KB.rglob("*.toml"))
        self.assertGreaterEqual(len(tomls), 6)
        for tf in tomls:
            data = tomllib.loads(tf.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)

    def test_recon_schema(self) -> None:
        schema = load_schema(SCHEMAS / "recon.schema.json")
        good = {
            "schema": "qsf/recon@1",
            "target": {"path": "/tmp/demo", "source_snapshot": SNAP},
            "languages": [{"name": "TypeScript", "files": 10, "loc": 500}],
            "ecosystems": [{"kind": "node", "manifest": "package.json"}],
            "platforms": ["web"],
            "tests": {"dirs": ["tests"], "files": 3, "frameworks": ["vitest"]},
            "modules": [
                {
                    "id": "core",
                    "path": "src/core",
                    "loc": 400,
                    "files": 8,
                    "has_tests": True,
                    "complexity": 40,
                    "new_code_ratio": 0.2,
                    "external_dep": False,
                    "likelihood": 3,
                }
            ],
        }
        self.assertEqual(validate(good, schema), [])
        bad = copy.deepcopy(good)
        bad["modules"][0]["likelihood"] = 9
        self.assertTrue(validate(bad, schema))

    def test_profile_schema(self) -> None:
        schema = load_schema(SCHEMAS / "profile.schema.json")
        ev = {"kind": "doc", "ref": "README.md#L1-L5", "quote": "reward is 20"}
        good = {
            "schema": "qsf/profile@1",
            "meta": {"project": "demo", "commit": "d3eff11", "qsf_version": "0.1.0"},
            "classification": {
                "project_type": ["game"],
                "criticality": {"money": "med", "save_data": "high", "privacy": "low", "safety": "low"},
                "platforms": [{"os": "web"}],
            },
            "tech_stack": {
                "languages": ["TypeScript"],
                "frameworks": ["vitest"],
                "commands": [{"id": "cmd-01", "cmd": "npm run test", "cwd": ".", "source": "script", "purpose": "unit"}],
            },
            "architecture": {"modules": [{"id": "core", "path": "src/core"}]},
            "features": [
                {
                    "id": "F-001",
                    "name": "Reward",
                    "module_refs": ["core"],
                    "acceptance_criteria": [{"acid": "AC-01", "text": "grants 20", "expectation_evidence": [ev]}],
                    "evidence": [ev],
                    "status": "confirmed",
                }
            ],
            "business_rules": [
                {
                    "id": "BR-001",
                    "feature_ref": "F-001",
                    "statement": "Grant 20 coins",
                    "actions": [{"aid": "A-01", "text": "coins += 20", "expectation_evidence": [ev]}],
                    "evidence": [ev],
                    "status": "confirmed",
                }
            ],
            "data_domains": [],
            "state_machines": [
                {
                    "id": "SM-001",
                    "states": ["play", "pause"],
                    "initial": "play",
                    "transitions": [{"tid": "T-01", "from": "play", "event": "click_pause", "to": "pause"}],
                    "illegal_events": [{"eid": "I-01", "state": "pause", "event": "click_pause", "expected": "ignore"}],
                    "illegal_policy": "ignore",
                    "evidence": [ev],
                    "status": "inferred",
                }
            ],
            "invariants": [],
            "risks": [
                {
                    "id": "R-001",
                    "title": "Double reward",
                    "element_refs": ["BR-001"],
                    "likelihood": 4,
                    "impact": 5,
                    "depth": "deep",
                    "tier": "P0",
                }
            ],
            "exclusions": [
                {"id": "EX-001", "scope": "static docs", "reason": "no runtime impact", "evidence": [ev], "status": "confirmed"}
            ],
            "oracles": [
                {"id": "OR-001", "level": "O2", "applies_to": ["BR-001"], "definition": "reward == 20", "expectation_evidence": [ev]}
            ],
            "environment": {"forbidden_actions": ["No real payment"]},
            "open_questions": [],
        }
        self.assertEqual(validate(good, schema), [])
        # Negative: bad local action ID + empty forbidden_actions
        bad = copy.deepcopy(good)
        bad["business_rules"][0]["actions"][0]["aid"] = "act-1"
        bad["environment"]["forbidden_actions"] = []
        self.assertGreaterEqual(len(validate(bad, schema)), 2)

    def test_plan_and_finding_schemas(self) -> None:
        plan_schema = load_schema(SCHEMAS / "plan.schema.json")
        good_plan = {
            "schema": "qsf/plan@1",
            "layers": {"unit": ["cmd-01"]},
            "technique_assignments": [
                {
                    "id": "TA-001",
                    "rule": "T-DT-001",
                    "technique": "decision_table",
                    "targets": ["BR-001"],
                    "depth": "deep",
                    "oracle": "OR-001",
                    "rationale": "P0 rule",
                }
            ],
            "universe": {"dimensions": ["rule"]},
            "charters": [
                {"id": "CH-001", "mission": "Explore rewards", "risk_refs": ["R-001"], "timebox_min": 20, "persona": "breaker"}
            ],
            "gates": {
                "quick": {"commands": ["cmd-01"], "fallback_commands": ["cmd-01"], "non_test_globs": ["LICENSE"], "min_cov": {"rule": 0.6}},
                "release": {"commands": ["cmd-01"], "require_all_p0_verified": True, "min_cov": {"rule": 0.8}, "max_residual_risk": 60},
            },
            "testability_gaps": [],
        }
        self.assertEqual(validate(good_plan, plan_schema), [])
        bad_plan = copy.deepcopy(good_plan)
        bad_plan["technique_assignments"][0]["oracle"] = "O-001"
        self.assertTrue(validate(bad_plan, plan_schema))
        bad_plan_p0 = copy.deepcopy(good_plan)
        bad_plan_p0["gates"]["release"]["require_all_p0_verified"] = False
        self.assertTrue(validate(bad_plan_p0, plan_schema))

        finding_schema = load_schema(SCHEMAS / "finding.schema.json")
        good_fd = {
            "id": "FD-20261205-001",
            "title": "Double reward",
            "category": "business",
            "severity": "S2",
            "confidence": 0.9,
            "oracle": {"level": "O2", "ref": "OR-001", "oracle_source": "intent", "expected": "20", "actual": "40"},
            "files": ["src/core/reward.ts"],
            "symptom": "Coins increased by 40",
            "repro": ["npm run test"],
            "evidence": [{"kind": "run", "ref": "runs/r1"}],
            "status": "new",
        }
        self.assertEqual(validate(good_fd, finding_schema), [])
        bad_fd = copy.deepcopy(good_fd)
        bad_fd["id"] = "F-20261205-001"
        self.assertTrue(validate(bad_fd, finding_schema))

    def test_manifest_forbids_staging_sha256(self) -> None:
        schema = load_schema(SCHEMAS / "manifest.schema.json")
        good = {
            "generator": "qsf/0.1.0",
            "spec": "agentskills@1",
            "source_snapshot": SNAP,
            "generated_at": "2026-12-05T13:00:00+08:00",
            "fingerprints": {"core": {"files": ["src/core/**"], "sha256": HEX64}},
            "deps": {"assets/policy.json": ["core"]},
            "commands": [
                {
                    "id": "cmd-01",
                    "cmd": "npm run test",
                    "cwd": ".",
                    "env_vars": {},
                    "cmd_deps": ["core"],
                    "cmd_deps_sha": HEX64,
                    "verified_snapshot": SNAP,
                    "result": "pass",
                    "exit": 0,
                    "duration_s": 1.2,
                    "verified_at": "2026-12-05T13:00:00+08:00",
                    "output_sha": HEX64,
                }
            ],
            "profile_sha": HEX64,
            "human_blocks": ["SKILL.md#red-lines"],
        }
        self.assertEqual(validate(good, schema), [])
        bad = copy.deepcopy(good)
        bad["staging_sha256"] = HEX64
        self.assertTrue(validate(bad, schema))

    def test_runtime_schemas_positive_and_negative(self) -> None:
        uni_s = load_schema(SCHEMAS / "universe.schema.json")
        pol_s = load_schema(SCHEMAS / "policy.schema.json")
        bnd_s = load_schema(SCHEMAS / "test-bindings.schema.json")
        run_s = load_schema(SCHEMAS / "run.schema.json")
        led_s = load_schema(SCHEMAS / "ledger.schema.json")

        good_uni = {
            "schema": "qsf/universe@1",
            "items": [
                {
                    "uid": "rule:BR-001:default",
                    "dim": "rule",
                    "ref": "BR-001",
                    "label": "Reward == 20",
                    "weight": 1.0,
                    "risk_refs": ["R-001"],
                    "required_c": 1.0,
                    "deps_hash": HEX64,
                }
            ],
        }
        self.assertEqual(validate(good_uni, uni_s), [])
        bad_uni = copy.deepcopy(good_uni)
        bad_uni["items"][0]["deps_hash"] = "not-a-hash"
        self.assertTrue(validate(bad_uni, uni_s))

        good_pol = {
            "schema": "qsf/policy@1",
            "oracles": {
                "OR-001": {
                    "level": "O2",
                    "oracle_source": "intent",
                    "expectation_text": "reward == 20",
                    "expectation_sha256": HEX64,
                    "expectation_deps": ["docs/spec.md"],
                    "expectation_deps_sha": HEX64,
                }
            },
            "risks": {"R-001": {"L": 4, "I": 5, "tier": "P0", "depth": "deep"}},
            "gates": {
                "quick": {"commands": ["cmd-01"], "fallback_commands": ["cmd-01"], "min_cov": {"rule": 0.6}},
                "release": {"commands": ["cmd-01"], "require_all_p0_verified": True, "min_cov": {"rule": 0.8}, "max_residual_risk": 60},
            },
            "exclusions": {},
        }
        self.assertEqual(validate(good_pol, pol_s), [])
        bad_pol = copy.deepcopy(good_pol)
        del bad_pol["oracles"]["OR-001"]["expectation_deps"]
        self.assertTrue(validate(bad_pol, pol_s))
        bad_pol_p0 = copy.deepcopy(good_pol)
        bad_pol_p0["gates"]["release"]["require_all_p0_verified"] = False
        self.assertTrue(validate(bad_pol_p0, pol_s))

        good_bnd = {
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
                        "test_name_pattern": "test_reward_exact_20",
                        "assertion_ref": "tests/test_reward.py#L6",
                        "oracle_ref": "OR-001",
                        "verified_expectation_sha256": HEX64,
                        "verified_test_sha256": HEX64,
                        "mode": "dedicated_case",
                    }
                ]
            },
        }
        self.assertEqual(validate(good_bnd, bnd_s), [])
        bad_bnd = copy.deepcopy(good_bnd)
        del bad_bnd["bindings"]["rule:BR-001:default"][0]["verified_test_sha256"]
        self.assertTrue(validate(bad_bnd, bnd_s))

        good_run = {
            "schema": "qsf/run@1",
            "run_id": "runs/r-01",
            "cmd_id": "cmd-01",
            "cmd": "python3 -m unittest",
            "cwd": ".",
            "env_vars": {},
            "source_snapshot": SNAP,
            "exit": 0,
            "duration_s": 0.2,
            "started_at": "2026-12-05T13:00:00+08:00",
            "output_sha": HEX64,
            "cases": [{"test_file": "tests/test_reward.py", "test_name": "test_reward_exact_20", "status": "pass"}],
        }
        self.assertEqual(validate(good_run, run_s), [])
        bad_run = copy.deepcopy(good_run)
        bad_run["cases"][0]["status"] = "passed"
        self.assertTrue(validate(bad_run, run_s))

        good_led = {
            "schema": "qsf/ledger@1",
            "skill_version": "0.1.0+d3eff11",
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
                            "test_case": "tests/test_reward.py::test_reward_exact_20",
                            "assertion_ref": "tests/test_reward.py#L6",
                            "run_status": "pass",
                            "c": 1.0,
                            "binding_stale": False,
                            "stale_reason": None,
                            "run_id": "runs/r-01",
                            "env_vars": {},
                            "source_snapshot": SNAP,
                            "evidence": ["runs/r-01#c1"],
                        }
                    },
                }
            },
        }
        self.assertEqual(validate(good_led, led_s), [])
        bad_led = copy.deepcopy(good_led)
        del bad_led["items"]["rule:BR-001:default"]["binding_results"]["B-01"]["source_snapshot"]
        self.assertTrue(validate(bad_led, led_s))


if __name__ == "__main__":
    unittest.main()
