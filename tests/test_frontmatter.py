"""Unit tests for strict SKILL.md frontmatter parser and serializer."""

from __future__ import annotations

import unittest

from qsf.frontmatter import FrontmatterError, dump_frontmatter, parse_skill_markdown


class TestFrontmatter(unittest.TestCase):
    def test_valid_roundtrip(self) -> None:
        fm = {
            "name": "cozy-crumbs-testing",
            "description": "Tests cozy-crumbs (Vite + TS): unit, sim, UX. Use when verifying changes.",
            "license": "Apache-2.0",
            "metadata": {"generator": "qsf/0.1.0", "source-commit": "d3eff11"},
        }
        dumped = dump_frontmatter(fm)
        doc = dumped + "\n\n# Title\nBody line\n"
        parsed = parse_skill_markdown(doc)
        self.assertEqual(parsed.frontmatter, fm)
        self.assertIn("# Title", parsed.body)

    def test_rejects_unquoted_colon_space(self) -> None:
        bad = "---\nname: demo-testing\ndescription: Tests demo: unit and e2e\n---\n# Body\n"
        with self.assertRaises(FrontmatterError):
            parse_skill_markdown(bad)

    def test_rejects_block_scalar(self) -> None:
        bad = "---\nname: demo-testing\ndescription: >-\n  Multi-line description\n---\n# Body\n"
        with self.assertRaises(FrontmatterError):
            parse_skill_markdown(bad)

    def test_rejects_unknown_keys(self) -> None:
        bad = '---\nname: "demo-testing"\ndescription: "Tests demo"\ncompatibility: "macOS"\n---\n# Body\n'
        with self.assertRaises(FrontmatterError):
            parse_skill_markdown(bad)

    def test_rejects_nested_metadata_and_duplicate_keys(self) -> None:
        nested = '---\nname: "demo-testing"\ndescription: "Tests demo"\nmetadata:\n  a: "1"\n    b: "2"\n---\n'
        with self.assertRaises(FrontmatterError):
            parse_skill_markdown(nested)
        dup = '---\nname: "demo-testing"\nname: "demo-testing"\ndescription: "Tests demo"\n---\n'
        with self.assertRaises(FrontmatterError):
            parse_skill_markdown(dup)


if __name__ == "__main__":
    unittest.main()
