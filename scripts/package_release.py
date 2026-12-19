"""Build a checksummed source-only deployment ZIP from committed Git files."""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = {
    ".env.example", "LICENSE", "pyproject.toml", "requirements.txt",
    "README.md", "UPGRADE.md", "SETUP_GUIDE.md", "ARCHITECTURE.md", "ARCHITECTURE_REVIEW.md",
    "CHANGELOG.md", "CLOUD_PRIVACY_AND_TERMS.md", "DEPLOYMENT_CHECKLIST.md",
    "PERFORMANCE_ARCHITECTURE.md", "PERMISSIONS.md",
}
SUFFIXES = {"src": {".py"}, "tests": {".py"}, "scripts": {".ps1", ".py"}}
REQUIRED = {
    ".env.example", "LICENSE", "pyproject.toml", "requirements.txt",
    "scripts/install.ps1", "scripts/run.ps1", "scripts/self-check.ps1",
    "src/translator_bot/app.py",
}


def allowed_path(name: str) -> bool:
    path = PurePosixPath(name)
    return name in ROOT_FILES or (
        len(path.parts) > 1 and path.parts[0] in SUFFIXES
        and path.suffix in SUFFIXES[path.parts[0]]
        and all(not part.startswith(".") and part != "__pycache__" for part in path.parts)
        and path.as_posix() == name and "\\" not in name and ":" not in name
    )


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args])


def build_package(root: Path, output: Path, ref: str = "HEAD") -> tuple[Path, Path]:
    commit = git(root, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    entries = git(root, "ls-tree", "-rz", commit).decode("utf-8").split("\0")
    paths = []
    for entry in filter(None, entries):
        metadata, name = entry.split("\t", 1)
        mode, kind, _ = metadata.split()
        if allowed_path(name):
            if kind != "blob" or mode not in {"100644", "100755"}:
                raise ValueError(f"Non-regular release entry: {name}")
            paths.append(name)
    if not REQUIRED.issubset(paths):
        raise ValueError("Deployment candidate is missing required source files.")
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"toffee-translate-{commit[:12]}.zip"
    prefix = "toffee-translate/"
    git(root, "archive", "--format=zip", f"--prefix={prefix}",
        f"--output={archive.resolve()}", commit, "--", *paths)
    with zipfile.ZipFile(archive) as package:
        actual = [item.filename for item in package.infolist() if not item.is_dir()]
        expected = {prefix + name for name in paths}
        if len(actual) != len(expected) or set(actual) != expected or package.testzip() is not None:
            raise ValueError("Deployment archive failed content or integrity verification.")
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    checksum = archive.with_suffix(".zip.sha256")
    checksum.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    return archive, checksum


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--ref", default="HEAD")
    args = parser.parse_args()
    for path in build_package(ROOT, args.output, args.ref):
        print(path)


if __name__ == "__main__":
    main()
