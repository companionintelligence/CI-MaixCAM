"""
Tests for the app packager (scripts/package_app.py)

Run with:  python3 -m unittest discover tests
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, str(ROOT / "scripts"))

import package_app  # noqa: E402
from package_app import PackageError  # noqa: E402

needs_3_10 = unittest.skipIf(sys.version_info < (3, 10), "the import check needs Python 3.10")


def git_env():
    # Never the repository a calling git hook may point at.
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def app_sources():
    """What belongs to the app under src/: the files git tracks, or in a copy without git the code."""
    src = ROOT / "src"
    if (ROOT / ".git").exists():
        listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", "src"],
                                check=True, capture_output=True, env=git_env()).stdout
        names = [os.fsdecode(name)[len("src/"):] for name in listed.split(b"\0") if name]
    else:
        names = [path.relative_to(src).as_posix() for path in src.rglob("*.py")] + ["app.yaml"]
    # Hidden files, bytecode and what `maixtool release` run inside src/ leaves in dist/ stay out,
    # and so does a tracked file that has been deleted.
    return {name for name in names
            if not any(part.startswith(".") or part in ("__pycache__", "dist") for part in name.split("/"))
            and not name.endswith((".pyc", ".pyo")) and (src / name).is_file()}


class TempDirTestCase(unittest.TestCase):
    def temp_dir(self):
        path = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        return path


class TestThisTree(TempDirTestCase):
    """What the repository would ship right now"""

    def test_versions_agree(self):
        package_app.check_versions(ROOT)

    @needs_3_10
    def test_every_import_resolves(self):
        files = package_app.package_files(ROOT)
        self.assertEqual(package_app.unresolved_imports(ROOT, files), [])

    def test_zip_holds_the_sources_and_license_under_the_app_id(self):
        app_id = package_app.read_manifest(ROOT)["id"]
        sources = app_sources()
        self.assertLessEqual({"main.py", "app.yaml"}, sources)
        with zipfile.ZipFile(package_app.build(ROOT, self.temp_dir())) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {f"{app_id}/{name}" for name in sources | {"LICENSE.md"}},
            )
            self.assertEqual(archive.read(f"{app_id}/main.py"), (ROOT / "src" / "main.py").read_bytes())

    def test_the_same_sources_give_the_same_bytes(self):
        first = package_app.build(ROOT, self.temp_dir()).read_bytes()
        self.assertEqual(package_app.build(ROOT, self.temp_dir()).read_bytes(), first)

    def test_release_notes_are_the_changelog_entry_alone(self):
        version = package_app.check_versions(ROOT)
        entry = package_app.changelog_entry(ROOT, version)
        self.assertTrue(entry.startswith(f"## {version}"))
        self.assertNotIn("\n## ", entry)


class TestRefusals(TempDirTestCase):
    """A throwaway copy of what the packager reads, broken on purpose"""

    def setUp(self):
        self.root = self.temp_dir()
        # Code and the manifest only: such a copy passes the rule for a tree without git,
        # whatever assets the real src/ tracks.
        for path in [ROOT / "src" / "app.yaml", *(ROOT / "src").rglob("*.py")]:
            copy = self.root / path.relative_to(ROOT)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, copy)
        for name in ("CHANGELOG.md", "LICENSE.md", "requirements.txt"):
            shutil.copy(ROOT / name, self.root / name)
        self.version = package_app.check_versions(self.root)

    def replace(self, name, old, new):
        path = self.root / name
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def git(self, *args):
        # Only the throwaway copy.
        subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, env=git_env())

    def test_another_requested_version(self):
        for expected in ("9.9.9", f"v{self.version}", ""):
            with self.assertRaisesRegex(PackageError, "but the sources say"):
                package_app.check_versions(self.root, expected)

    def test_each_place_must_agree(self):
        places = {
            "src/app.yaml": "version: ",
            "src/utils/config.py": '"version": "',
            "src/main.py": "Version: ",
            "CHANGELOG.md": "## ",
        }
        for name, prefix in places.items():
            with self.subTest(name):
                self.replace(name, prefix + self.version, prefix + "9.9.9")
                with self.assertRaisesRegex(PackageError, "disagree"):
                    package_app.check_versions(self.root)
                self.replace(name, prefix + "9.9.9", prefix + self.version)

    @needs_3_10
    def test_an_import_the_device_lacks(self):
        (self.root / "src" / "ui" / "extra.py").write_text(
            "import not_on_device\nimport utils.gone\nfrom .missing import thing\n")
        found = package_app.unresolved_imports(self.root, package_app.package_files(self.root))
        self.assertEqual(found, [
            "ui/extra.py:1 imports not_on_device",
            "ui/extra.py:2 imports utils.gone",
            "ui/extra.py:3 imports .missing",
        ])

    def test_a_checkout_refuses_what_git_does_not_track(self):
        self.git("init", "-q")
        self.git("add", "-f", "src")
        package_app.package_files(self.root)
        self.write("src/companion_config.json", '{"network": {"api_key": "dummy"}}')
        self.write("src/logs/session.jsonl", "{}")
        self.write("src/local_notes.py", "")
        self.write(".gitignore", "src/local_notes.py\n")  # ignored is not tracked either
        with self.assertRaisesRegex(
                PackageError,
                r"git does not track.*\n  src/companion_config\.json\n  src/local_notes\.py"
                r"\n  src/logs/session\.jsonl$"):
            package_app.package_files(self.root)

    def test_a_checkout_ships_the_assets_it_tracks(self):
        self.write("src/assets/icon.png", "png")
        self.git("init", "-q")
        self.git("add", "-f", "src")
        names = [name for name, _ in package_app.package_files(self.root)]
        self.assertIn("assets/icon.png", names)

    def test_without_git_only_code_and_the_manifest_ship(self):
        package_app.package_files(self.root)
        self.write("src/companion_config.json", "{}")
        with self.assertRaisesRegex(PackageError, r"no git.*\n  src/companion_config\.json$"):
            package_app.package_files(self.root)

    def test_hidden_files_bytecode_and_maixtool_output_stay_out(self):
        for name in (".env", ".DS_Store", "__pycache__/main.cpython-311.pyc", "stray.pyc",
                     "dist/pack/ci.companion_capture/main.py"):
            self.write(f"src/{name}", "x")
        names = [name for name, _ in package_app.package_files(self.root)]
        self.assertEqual(
            [n for n in names if n.startswith((".", "__pycache__", "dist")) or n.endswith(".pyc")], [])


if __name__ == "__main__":
    unittest.main()
