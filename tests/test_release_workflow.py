"""
Tests for what .github/workflows/release.yml promises (read as text: no YAML library)

Run with:  python3 -m unittest discover tests
"""

import re
import unittest
from pathlib import Path

WORKFLOW = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release.yml").read_text(
    encoding="utf-8")


class TestReleaseWorkflow(unittest.TestCase):
    def test_it_only_drafts_pre_releases(self):
        commands = re.findall(r"gh release create .+", re.sub(r"\\\n\s*", "", WORKFLOW))
        self.assertEqual(len(commands), 1)
        self.assertIn(" --draft ", commands[0])
        self.assertIn(" --prerelease ", commands[0])

    def test_a_draft_is_refused_from_any_branch_but_main(self):
        self.assertRegex(
            WORKFLOW,
            r"if: inputs\.dry_run == false && github\.ref != 'refs/heads/main'\n +run: \|\n"
            r' +echo "::error::Draft releases are cut from main only"\n +exit 1\n')


if __name__ == "__main__":
    unittest.main()
