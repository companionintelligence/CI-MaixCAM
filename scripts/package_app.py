#!/usr/bin/env python3
"""Build the Companion Capture app package for MaixCAM.

    python3 scripts/package_app.py [--expect-version X.Y.Z] [--out DIR] [--notes FILE]

src/ is the MaixPy project root (src/app.yaml next to src/main.py). The zip has the layout
`maixtool release` writes: everything under src/, plus LICENSE.md, in a folder named after the
app id. Hidden files, dist/ and bytecode stay out. Before writing it the script checks that

* src/ holds nothing git does not track (in a copy without git: nothing but .py files and
  app.yaml), because the zip gets published;
* src/app.yaml, app.version in utils/config.py, the header of main.py and the newest release in
  CHANGELOG.md give the same version (the one passed to --expect-version, if any);
* every import in the packaged code resolves to the package itself, the standard library, the
  `maix` firmware module or requirements.txt.

--notes writes that CHANGELOG.md entry to FILE. Python 3.10 or newer, standard library only
(and git, in a git checkout).
"""

import argparse
import ast
import hashlib
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSET_PREFIX = "companion-capture-maixcam"
FIRMWARE_MODULES = {"maix"}  # ships with the MaixPy firmware, not with pip
RELEASE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


class PackageError(Exception):
    pass


def _read(root, name):
    return (root / name).read_text(encoding="utf-8")


def _find(root, name, pattern):
    match = re.search(pattern, _read(root, name), re.MULTILINE)
    return match[1] if match else None


def read_manifest(root):
    """The top-level `key: value` lines of src/app.yaml."""
    manifest = {}
    for line in _read(root, "src/app.yaml").splitlines():
        match = re.match(r"(\w+):\s*(.*?)\s*$", line)
        if match:
            manifest[match[1]] = match[2].strip("\"'")
    missing = [key for key in ("id", "name", "version", "author", "desc") if not manifest.get(key)]
    if missing:
        raise PackageError(f"src/app.yaml lacks: {', '.join(missing)}")
    if not re.fullmatch(r"\w[\w.-]*", manifest["id"]):
        raise PackageError(f"src/app.yaml id {manifest['id']!r} cannot be used as a folder name")
    return manifest


def check_versions(root, expected=None):
    """The release version, once every place that states it agrees."""
    version = read_manifest(root)["version"]
    stated = {
        "src/app.yaml": version,
        "src/utils/config.py (app.version)": _find(
            root, "src/utils/config.py", r'"app":\s*\{[^{}]*?"version":\s*"([^"]*)"'),
        "src/main.py (header)": _find(root, "src/main.py", r"^Version:\s*(\S+)"),
        "CHANGELOG.md (newest release)": _find(root, "CHANGELOG.md", r"^## (\d+\.\d+\.\d+)\b"),
    }
    listing = "".join(f"\n  {where}: {found}" for where, found in stated.items())
    if not RELEASE.fullmatch(version):
        raise PackageError(f"src/app.yaml version {version!r} is not X.Y.Z")
    if set(stated.values()) != {version}:
        raise PackageError(f"the sources disagree on the version:{listing}")
    if expected is not None and expected != version:
        raise PackageError(f"asked for {expected!r}, but the sources say:{listing}")
    return version


def changelog_entry(root, version):
    match = re.search(rf"^## {re.escape(version)}\b.*?(?=^## |\Z)", _read(root, "CHANGELOG.md"),
                      re.MULTILINE | re.DOTALL)
    return match[0].rstrip() + "\n"


def tracked_files(root):
    """The paths git tracks under src/, or None when root is not a git checkout."""
    if not (root / ".git").exists():
        return None
    # Ask about this checkout, whatever repository a calling git hook points at.
    env = {key: value for key, value in os.environ.items()
           if key not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "src"],
                            capture_output=True, env=env)
    if listed.returncode:
        raise PackageError(f"git ls-files failed: {os.fsdecode(listed.stderr).strip()}")
    return {os.fsdecode(name) for name in listed.stdout.split(b"\0") if name}


def refuse_strays(root, names):
    """A local config or log left under src/ must not travel with the app."""
    tracked = tracked_files(root)
    if tracked is None:
        reason = "this copy has no git, so only .py files and app.yaml may be under src/"
        strays = [name for name in names if not (name.endswith(".py") or name == "app.yaml")]
    else:
        reason = "git does not track these (`git add` what belongs to the app, move the rest away)"
        strays = [name for name in names if f"src/{name}" not in tracked]
    if strays:
        raise PackageError(f"{reason}:" + "".join(f"\n  src/{name}" for name in sorted(strays)))


def package_files(root):
    """(name inside the app folder, source path) for everything that ships."""
    src = root / "src"
    files = []
    for path in src.rglob("*"):
        name = path.relative_to(src)
        skipped = any(part.startswith(".") or part in ("__pycache__", "dist") for part in name.parts)
        if path.is_file() and not skipped and path.suffix not in (".pyc", ".pyo"):
            files.append((name.as_posix(), path))
    names = [name for name, _ in files]
    if "main.py" not in names:
        raise PackageError("src/main.py is missing")
    refuse_strays(root, names)
    files.append(("LICENSE.md", root / "LICENSE.md"))
    return sorted(files)


def unresolved_imports(root, files):
    """Imports in the packaged code that nothing on the device would satisfy."""
    if sys.version_info < (3, 10):  # sys.stdlib_module_names
        raise PackageError("checking the imports needs Python 3.10 or newer (MaixPy runs 3.11)")
    shipped = {name for name, _ in files}
    local = {name.split("/")[0].removesuffix(".py") for name in shipped if name.endswith(".py")}
    required = {
        match[1].lower().replace("-", "_")
        for match in re.finditer(r"^([A-Za-z0-9][\w.-]*)", _read(root, "requirements.txt"), re.MULTILINE)
    }
    elsewhere = set(sys.stdlib_module_names) | FIRMWARE_MODULES | required

    def is_shipped(parts):
        path = "/".join(parts)
        return f"{path}.py" in shipped or f"{path}/__init__.py" in shipped

    problems = []
    for name, path in files:
        if not name.endswith(".py"):
            continue
        for node in ast.walk(ast.parse(path.read_bytes(), name)):
            if isinstance(node, ast.Import):
                targets = [(0, alias.name) for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                targets = [(node.level, node.module or "")]
            else:
                continue
            for level, module in targets:
                parts = [part for part in module.split(".") if part]
                if level:
                    found = is_shipped(name.split("/")[:-level] + parts)
                elif parts[0] in local:
                    found = is_shipped(parts)
                else:
                    found = parts[0] in elsewhere
                if not found:
                    problems.append(f"{name}:{node.lineno} imports {'.' * level}{module}")
    return sorted(problems)


def build(root, out_dir):
    """Write the zip and return its path. The same sources give the same bytes."""
    manifest = read_manifest(root)
    files = package_files(root)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{ASSET_PREFIX}-{manifest['version']}.zip"
    with zipfile.ZipFile(target, "w") as archive:
        for name, path in files:
            entry = zipfile.ZipInfo(f"{manifest['id']}/{name}", date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, path.read_bytes())
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--expect-version", help="fail unless the sources are this release")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="output folder (default: dist)")
    parser.add_argument("--notes", type=Path, help="write this release's CHANGELOG.md entry to this file")
    args = parser.parse_args(argv)
    try:
        version = check_versions(ROOT, args.expect_version)
        problems = unresolved_imports(ROOT, package_files(ROOT))
        if problems:
            raise PackageError("imports the device could not satisfy:\n  " + "\n  ".join(problems))
        target = build(ROOT, args.out)
        if args.notes:
            args.notes.parent.mkdir(parents=True, exist_ok=True)
            args.notes.write_text(changelog_entry(ROOT, version), encoding="utf-8")
    except (PackageError, OSError, SyntaxError) as error:
        print(f"package_app: {error}", file=sys.stderr)
        return 1
    print(f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
