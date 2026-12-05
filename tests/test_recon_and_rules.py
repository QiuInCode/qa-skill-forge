"""Unit tests for recon multi-ecosystem detectors and declarative TOML rule engine."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from qsf.paths import kb_dir, schemas_dir
from qsf.plan.rules import eval_predicate, evaluate_technique_rules, load_rules_toml
from qsf.recon import render_recon_digest, run_recon
from qsf.schema import load_schema, validate


def _git_init_commit(repo: Path) -> None:
    subprocess.check_call(["git", "init", "-q"], cwd=str(repo))
    subprocess.check_call(["git", "config", "user.email", "test@qsf.local"], cwd=str(repo))
    subprocess.check_call(["git", "config", "user.name", "QSF Test"], cwd=str(repo))
    subprocess.check_call(["git", "add", "-A"], cwd=str(repo))
    subprocess.check_call(["git", "commit", "-q", "-m", "init"], cwd=str(repo))


class TestReconAndRules(unittest.TestCase):
    def test_recon_node_game_fixture_and_digest_budget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "src" / "core").mkdir(parents=True)
            (repo / "src" / "sim").mkdir(parents=True)
            (repo / "tests").mkdir()
            (repo / "content" / "i18n").mkdir(parents=True)
            (repo / "scripts").mkdir()

            (repo / "package.json").write_text(
                json.dumps({
                    "name": "mini-game",
                    "scripts": {"test": "vitest run", "apk": "/workspace/android-tools/build.sh"},
                    "dependencies": {"pixi.js": "^8.0.0", "@capacitor/core": "^6.0.0"},
                    "devDependencies": {"vite": "^5.0.0", "vitest": "^2.0.0"},
                }),
                encoding="utf-8",
            )
            (repo / "src" / "core" / "rng.ts").write_text("export function rng(seed: number) { if (seed < 0) return 0; return seed; }\n", encoding="utf-8")
            (repo / "src" / "sim" / "run.ts").write_text("export const VITE_PLAYTEST = true;\n", encoding="utf-8")
            (repo / "content" / "sim-thresholds.json").write_text(json.dumps({"deadEnds": {"op": "==", "value": 0}}), encoding="utf-8")
            (repo / "content" / "i18n" / "zh.json").write_text(json.dumps({"title": "测试", "play": "开始"}), encoding="utf-8")
            (repo / "tests" / "rng.test.ts").write_text("test('ok', () => {});\n", encoding="utf-8")
            (repo / "README.md").write_text("# Mini Game\n\n## Rules\nCoins stay >= 0.\n", encoding="utf-8")
            _git_init_commit(repo)

            rec = run_recon(repo)
            self.assertEqual(validate(rec, load_schema(schemas_dir() / "recon.schema.json")), [])
            self.assertIn("web", rec["platforms"])
            self.assertIn("android", rec["platforms"])
            self.assertIn("ios", rec["platforms"])
            self.assertTrue(any(s["kind"] == "game" for s in rec["app_kind_signals"]))
            self.assertTrue(any(h["kind"] == "seedable_rng" for h in rec["test_hooks"]))
            self.assertTrue(any(h["kind"] == "existing_sim" for h in rec["test_hooks"]))
            self.assertTrue(any("/workspace/android-tools" in w for w in rec["warnings"]))
            self.assertEqual(rec["i18n"]["keys"], 2)

            digest = render_recon_digest(rec)
            self.assertLessEqual(len(digest.splitlines()), 150)
            self.assertIn("数据", digest)

    def test_recon_swift_and_godot_fixtures(self) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            swift_repo = Path(td1)
            (swift_repo / "Sources" / "Core").mkdir(parents=True)
            (swift_repo / "Package.swift").write_text(
                'let package = Package(targets: [.executableTarget(name: "SimCLI"), .testTarget(name: "CoreTests")])\n',
                encoding="utf-8",
            )
            (swift_repo / "Sources" / "Core" / "Deck.swift").write_text("struct Deck { func draw() -> Int { return 1 } }\n", encoding="utf-8")
            _git_init_commit(swift_repo)
            rec_s = run_recon(swift_repo)
            self.assertEqual(validate(rec_s, load_schema(schemas_dir() / "recon.schema.json")), [])
            self.assertEqual(rec_s["ecosystems"][0]["kind"], "swift")

            godot_repo = Path(td2)
            (godot_repo / "scripts").mkdir()
            (godot_repo / "project.godot").write_text('[application]\nconfig/name="City"\n', encoding="utf-8")
            (godot_repo / "main.tscn").write_text("[gd_scene]\n", encoding="utf-8")
            (godot_repo / "scripts" / "main.gd").write_text("func _ready():\n    if '--smoke' in OS.get_cmdline_args(): pass\n", encoding="utf-8")
            _git_init_commit(godot_repo)
            rec_g = run_recon(godot_repo)
            self.assertEqual(validate(rec_g, load_schema(schemas_dir() / "recon.schema.json")), [])
            self.assertIn("godot", rec_g["platforms"])
            self.assertEqual(rec_g["entry_points"]["scenes"], ["main.tscn"])

    def test_rule_engine_all_operators_and_exempt_skip(self) -> None:
        sample = {
            "a": {"b": 10, "tags": ["x", "y"], "items": [{"ok": True}, {"ok": True}], "mixed": [{"ok": False}, {"ok": True}]},
            "empty": [],
        }
        self.assertTrue(eval_predicate(sample, {"path": "a.b", "op": "exists", "value": True}))
        self.assertFalse(eval_predicate(sample, {"path": "empty", "op": "exists", "value": True}))
        self.assertTrue(eval_predicate(sample, {"path": "empty", "op": "exists", "value": False}))
        self.assertTrue(eval_predicate(sample, {"path": "a.b", "op": "eq", "value": 10}))
        self.assertTrue(eval_predicate(sample, {"path": "a.b", "op": "in", "value": [5, 10]}))
        self.assertTrue(eval_predicate(sample, {"path": "a.tags", "op": "len_gte", "value": 2}))
        self.assertTrue(eval_predicate(sample, {"path": "a.b", "op": "gte", "value": 10}))
        self.assertTrue(eval_predicate(sample, {"path": "a.b", "op": "lte", "value": 10}))
        self.assertTrue(eval_predicate(sample, {"path": "a.tags", "op": "contains", "value": "x"}))
        self.assertTrue(eval_predicate(sample, {"path": "a.mixed", "op": "any", "value": {"path": "ok", "op": "eq", "value": True}}))
        self.assertTrue(eval_predicate(sample, {"path": "a.items", "op": "all", "value": {"path": "ok", "op": "eq", "value": True}}))
        self.assertFalse(eval_predicate(sample, {"path": "a.mixed", "op": "all", "value": {"path": "ok", "op": "eq", "value": True}}))

        rules = load_rules_toml(kb_dir() / "rules" / "techniques.toml")
        prof = {
            "data_domains": [{"id": "DD-001", "field": "coins"}],
            "business_rules": [{"id": "BR-001", "conditions": [1, 2, 3]}, {"id": "BR-002", "conditions": [1, 2, 3]}],
            "state_machines": [{"id": "SM-001", "transitions": [{"tid": "T-01"}]}],
            "invariants": [{"id": "INV-001", "kind": "conservation"}],
            "features": [{"id": "F-001", "user_value": "high"}],
            "game_model": {"rules_engine": {"headless": True}},
            "ui_model": {"screens": [{"id": "SC-001"}]},
            "risks": [{"id": "R-001", "tier": "P0"}],
        }
        matches = evaluate_technique_rules(prof, rules, exempt_entity_ids={"BR-002"})
        targets = [m["target"] for m in matches]
        self.assertIn("BR-001", targets)
        self.assertNotIn("BR-002", targets)
        self.assertIn("DD-001", targets)
        self.assertIn("SM-001", targets)
        self.assertIn("INV-001", targets)


if __name__ == "__main__":
    unittest.main()
