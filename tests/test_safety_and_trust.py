"""Unit tests for command expansion, safety classification, and host-side trust store."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from qsf import safety
from qsf.runtime import qsf_rt
from qsf.safety import analyze_command, build_sanitized_env
from qsf.verify.trust import grant_command_trust, is_command_trusted, trust_file_path


class TestSafetyAndTrust(unittest.TestCase):
    def test_npm_hook_expansion_catches_hidden_destructive_command(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "package.json").write_text(
                json.dumps({
                    "scripts": {
                        "pretest": "rm -rf /tmp/something",
                        "test": "vitest run",
                        "chain1": "npm run chain2",
                        "chain2": "npm run chain3",
                        "chain3": "npm run chain4",
                        "chain4": "npm run chain5",
                        "chain5": "vitest run",
                        "safe": "vitest run && tsc --noEmit",
                        "side": "npx cap sync",
                    }
                }),
                encoding="utf-8",
            )
            a_dest = analyze_command("npm run test", repo)
            self.assertEqual(a_dest.level, "destructive")

            a_safe = analyze_command("N=10 npm run safe", repo)
            self.assertEqual(a_safe.level, "safe")
            self.assertEqual(a_safe.env_vars, {"N": "10"})

            a_side = analyze_command("npm run side", repo)
            self.assertEqual(a_side.level, "side_effect")

            a_deep = analyze_command("npm run chain1", repo)
            self.assertTrue(a_deep.depth_exceeded)
            self.assertEqual(a_deep.level, "unknown")

    def test_makefile_expansion_and_destructive_patterns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "Makefile").write_text(
                "test:\n\tpython3 -m unittest discover -s tests\n\nwipe:\n\tgit reset --hard HEAD\n",
                encoding="utf-8",
            )
            self.assertEqual(analyze_command("make test", repo).level, "safe")
            self.assertEqual(analyze_command("make wipe", repo).level, "destructive")
            self.assertEqual(analyze_command("xcrun simctl erase all", repo).level, "destructive")
            self.assertEqual(analyze_command("adb uninstall com.demo.app", repo).level, "destructive")
            self.assertEqual(analyze_command("echo $(whoami)", repo).level, "unknown")

    def test_host_trust_invalidates_when_script_body_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as qhome:
            repo = Path(td)
            cfg_dir = Path(qhome)
            pkg = repo / "package.json"
            pkg.write_text(json.dumps({"scripts": {"test": "vitest run"}}), encoding="utf-8")

            a1 = analyze_command("npm run test", repo)
            self.assertFalse(is_command_trusted(repo, a1, config_dir=cfg_dir))
            grant_command_trust(repo, [a1], config_dir=cfg_dir)
            self.assertTrue(is_command_trusted(repo, a1, config_dir=cfg_dir))
            # Trust file MUST live in host config dir, NEVER inside repo
            self.assertTrue(trust_file_path(cfg_dir).is_file())
            self.assertFalse((repo / ".qsf" / "trust.json").exists())

            # Mutate script body -> old trust automatically invalidated!
            pkg.write_text(json.dumps({"scripts": {"test": "vitest run && echo extra"}}), encoding="utf-8")
            a2 = analyze_command("npm run test", repo)
            self.assertNotEqual(a1.expanded_script_sha256, a2.expanded_script_sha256)
            self.assertFalse(is_command_trusted(repo, a2, config_dir=cfg_dir))

            # Destructive commands are NEVER granted trust
            a_bad = analyze_command("rm -rf build", repo)
            added = grant_command_trust(repo, [a_bad], config_dir=cfg_dir)
            self.assertEqual(added, [])
            self.assertFalse(is_command_trusted(repo, a_bad, config_dir=cfg_dir))

    def test_sanitized_env_strips_secrets(self) -> None:
        env = build_sanitized_env({"N": "10"})
        self.assertEqual(env["N"], "10")
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)

    def test_safety_and_runtime_classification_parity(self) -> None:
        # Canonical rule specs & env allowlist MUST be byte-for-byte identical between verify & qsf_rt
        self.assertEqual(safety.DESTRUCTIVE_RULE_SPECS, qsf_rt.DESTRUCTIVE_RULE_SPECS)
        self.assertEqual(safety.SIDE_EFFECT_RULE_SPECS, qsf_rt.SIDE_EFFECT_RULE_SPECS)
        self.assertEqual(safety.SAFE_RULE_SPECS, qsf_rt.SAFE_RULE_SPECS)
        self.assertEqual(safety.SAFE_ENV_ALLOWLIST, qsf_rt.SAFE_ENV_ALLOWLIST)

        cases = [
            ("eslint --fix src/", "side_effect"),
            ("npx eslint src/ --fix", "side_effect"),
            ("eslint src/", "safe"),
            ("prettier --write .", "side_effect"),
            ("prettier --check .", "safe"),
            ("ruff check --fix src/", "side_effect"),
            ("ruff check src/", "safe"),
            ("black src/", "side_effect"),
            ("black --check src/", "safe"),
            ("vite", "side_effect"),
            ("vite build", "safe"),
            ("npm run dev", "side_effect"),
            ("npm run apk", "side_effect"),
            ("git commit -m test", "side_effect"),
            ("git status", "safe"),
            ("npx cap sync", "side_effect"),
            ("pip install foo", "side_effect"),
            ("brew install jq", "side_effect"),
            ("rm -rf build", "destructive"),
            ("twine upload dist/*", "destructive"),
            ("terraform destroy", "destructive"),
            ("curl -X POST https://api.prod.example.com/v1", "destructive"),
            ("vitest run", "safe"),
            ("python3 -m unittest discover -s tests -v", "safe"),
            ("echo $(whoami)", "unknown"),
            ("npm run fixlint", "side_effect"),
        ]
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "package.json").write_text(
                json.dumps({"scripts": {"fixlint": "eslint --fix src/"}}),
                encoding="utf-8",
            )
            for cmd, expected_level in cases:
                a_gen = analyze_command(cmd, repo)
                a_rt = qsf_rt.analyze_command_rt(cmd, repo)
                self.assertEqual(a_gen.level, expected_level, f"generator mismatch for {cmd!r}")
                self.assertEqual(a_rt["level"], a_gen.level, f"runtime/generator drift for {cmd!r}")
                self.assertEqual(a_rt["cmd_signature_sha256"], a_gen.cmd_signature_sha256, f"sig drift for {cmd!r}")
                self.assertEqual(a_rt["expanded_script_sha256"], a_gen.expanded_script_sha256, f"exp sha drift for {cmd!r}")


if __name__ == "__main__":
    unittest.main()
