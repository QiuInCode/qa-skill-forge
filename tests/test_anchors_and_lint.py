"""Unit tests for evidence anchors and qsf lint."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from qsf.anchors import verify_evidence
from qsf.lint import lint_skill, slugify_skill_name
from qsf.runtime_eval import compute_cmd_deps_sha

ROOT = Path(__file__).resolve().parents[1]
HEX64 = "sha256:" + ("b" * 64)


class TestAnchorsAndLint(unittest.TestCase):
    def test_slugify_pilot_repos(self) -> None:
        self.assertEqual(slugify_skill_name("What-If-Chronicle"), "what-if-chronicle-testing")
        self.assertEqual(slugify_skill_name("QiuInCode.github.io"), "qiuincode-github-io-testing")
        self.assertEqual(slugify_skill_name("cozy-crumbs"), "cozy-crumbs-testing")

    def test_anchor_verification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "a.py").write_text("def reward():\n    return 20\n", encoding="utf-8")
            (root / "README.md").write_text("# Demo\n\n## Rules\nReward is 20 coins.\n", encoding="utf-8")
            (root / "cfg.json").write_text(json.dumps({"reward": {"coins": 20}}), encoding="utf-8")

            self.assertTrue(verify_evidence({"kind": "code", "ref": "src/a.py#L1-L2", "quote": "return 20"}, root).ok)
            self.assertFalse(verify_evidence({"kind": "code", "ref": "src/a.py#L1-L2", "quote": "completely unrelated text xyz"}, root).ok)
            self.assertFalse(verify_evidence({"kind": "code", "ref": "src/a.py#L1-L99"}, root).ok)
            self.assertTrue(verify_evidence({"kind": "doc", "ref": "README.md#Rules", "quote": "Reward is 20"}, root).ok)
            self.assertTrue(verify_evidence({"kind": "config", "ref": "cfg.json#$.reward.coins"}, root).ok)
            self.assertFalse(verify_evidence({"kind": "config", "ref": "cfg.json#$.reward.missing"}, root).ok)
            self.assertTrue(verify_evidence({"kind": "default", "ref": "kb:rules/risk#depth"}, root, kb_root=ROOT / "kb").ok)

    def test_lint_spec_only_and_full_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td) / "demo-testing"
            (sdir / "references").mkdir(parents=True)
            (sdir / "references" / "commands.md").write_text(
                "# Commands\n\n| 用途 | 命令 |\n|---|---|\n| 单测 | `npm run test` |\n",
                encoding="utf-8",
            )
            (sdir / "SKILL.md").write_text(
                '---\n'
                'name: "demo-testing"\n'
                'description: "Tests demo app (Node + TS) - runs checks and audits. Use when testing demo."\n'
                'license: "Apache-2.0"\n'
                'metadata:\n'
                '  generator: "qsf/0.1.0"\n'
                '---\n\n'
                '# demo testing\n\n'
                '## Quick commands\n'
                '| 用途 | 命令 |\n|---|---|\n| 单测 | `npm run test` |\n\n'
                '## Red lines\n'
                '- Never run destructive commands.\n\n'
                '## Reference index\n'
                '- references/commands.md\n',
                encoding="utf-8",
            )
            rep = lint_skill(sdir, spec_only=True)
            self.assertTrue(rep.ok, rep.to_dict())
            self.assertEqual(rep.warn_count, 0)

            # Orphan reference fails
            (sdir / "references" / "orphan.md").write_text("# Orphan\n", encoding="utf-8")
            self.assertFalse(lint_skill(sdir, spec_only=True).ok)
            (sdir / "references" / "orphan.md").unlink()

            # Hidden unicode or secret fails
            (sdir / "references" / "commands.md").write_text("# Bad\nAKIAIOSFODNN7EXAMPLE\n", encoding="utf-8")
            rep_sec = lint_skill(sdir, spec_only=True)
            self.assertFalse(rep_sec.ok)
            self.assertTrue(any(i.rule == "security.secret" for i in rep_sec.issues))

            # Restore clean commands.md and test full mode exact env-var command matching
            (sdir / "references" / "commands.md").write_text(
                "# Commands\n\n| 用途 | 命令 |\n|---|---|\n| 单测 | `npm run test` |\n| 模拟 | `N=40 DAYS=28 npm run sim` |\n",
                encoding="utf-8",
            )
            manifest = {
                "generator": "qsf/0.1.0",
                "spec": "agentskills@1",
                "source_snapshot": {"commit": "d3eff11", "dirty": False, "tree_sha": "7a1f2b3"},
                "generated_at": "2026-12-05T13:00:00+08:00",
                "fingerprints": {},
                "deps": {},
                "commands": [
                    {
                        "id": "cmd-01",
                        "cmd": "npm run test",
                        "cwd": ".",
                        "env_vars": {},
                        "cmd_deps": [],
                        "cmd_deps_sha": HEX64,
                        "verified_snapshot": {"commit": "d3eff11", "dirty": False, "tree_sha": "7a1f2b3"},
                        "result": "pass",
                        "exit": 0,
                        "duration_s": 1.0,
                        "verified_at": "2026-12-05T13:00:00+08:00",
                        "output_sha": HEX64,
                    },
                    {
                        "id": "cmd-02",
                        "cmd": "npm run sim",
                        "cwd": ".",
                        "env_vars": {"N": "1", "DAYS": "1"},
                        "cmd_deps": [],
                        "cmd_deps_sha": HEX64,
                        "verified_snapshot": {"commit": "d3eff11", "dirty": False, "tree_sha": "7a1f2b3"},
                        "result": "pass",
                        "exit": 0,
                        "duration_s": 1.0,
                        "verified_at": "2026-12-05T13:00:00+08:00",
                        "output_sha": HEX64,
                    },
                ],
                "profile_sha": HEX64,
                "human_blocks": ["SKILL.md#red-lines"],
            }
            (sdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            # N=1 DAYS=1 MUST NOT vouch for N=40 DAYS=28!
            rep_full = lint_skill(sdir, spec_only=False)
            self.assertFalse(rep_full.ok)
            self.assertTrue(any(i.rule == "consistency.unverified-cmd" for i in rep_full.issues))

    def test_full_lint_detects_stale_cmd_deps_sha(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            pkg = repo / "package.json"
            pkg.write_text('{"scripts":{"test":"vitest run"}}\n', encoding="utf-8")
            sdir = repo / ".agents" / "skills" / "demo-testing"
            (sdir / "references").mkdir(parents=True)
            (sdir / "references" / "commands.md").write_text(
                "# Commands\n\n| 用途 | 命令 |\n|---|---|\n| 单测 | `npm run test` |\n",
                encoding="utf-8",
            )
            (sdir / "SKILL.md").write_text(
                '---\n'
                'name: "demo-testing"\n'
                'description: "Tests demo app (Node + TS). Use when testing demo."\n'
                'license: "Apache-2.0"\n'
                '---\n\n'
                '# demo testing\n\n'
                '## Quick commands\n'
                '| 用途 | 命令 |\n|---|---|\n| 单测 | `npm run test` |\n\n'
                '## Red lines\n'
                '- Never run destructive commands.\n\n'
                '## Reference index\n'
                '- references/commands.md\n',
                encoding="utf-8",
            )
            fps = {"manifests": {"files": ["package.json"], "sha256": HEX64}}
            live_sha = compute_cmd_deps_sha(repo, fps, ["manifests"])
            manifest = {
                "generator": "qsf/0.1.0",
                "spec": "agentskills@1",
                "source_snapshot": {"commit": "d3eff11", "dirty": False, "tree_sha": "7a1f2b3"},
                "generated_at": "2026-12-05T13:00:00+08:00",
                "fingerprints": fps,
                "deps": {"references/commands.md": ["manifests"]},
                "commands": [
                    {
                        "id": "cmd-01",
                        "cmd": "npm run test",
                        "cwd": ".",
                        "env_vars": {},
                        "cmd_deps": ["manifests"],
                        "cmd_deps_sha": live_sha,
                        "verified_snapshot": {"commit": "d3eff11", "dirty": False, "tree_sha": "7a1f2b3"},
                        "result": "pass",
                        "exit": 0,
                        "duration_s": 1.0,
                        "verified_at": "2026-12-05T13:00:00+08:00",
                        "output_sha": HEX64,
                    }
                ],
                "profile_sha": HEX64,
                "human_blocks": ["SKILL.md#red-lines"],
            }
            (sdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            # Clean: matches live cmd_deps_sha -> PASS
            self.assertTrue(lint_skill(sdir, spec_only=False).ok)

            # Mutate package.json test script -> stale cmd_deps_sha MUST FAIL full lint!
            pkg.write_text('{"scripts":{"test":"echo hacked"}}\n', encoding="utf-8")
            rep_stale = lint_skill(sdir, spec_only=False)
            self.assertFalse(rep_stale.ok)
            self.assertTrue(any(i.rule == "consistency.stale-cmd-deps" for i in rep_stale.issues))


if __name__ == "__main__":
    unittest.main()
