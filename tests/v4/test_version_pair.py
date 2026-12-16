"""Verify snapshot pairing without using the network or the working repository."""
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/v4/check_version_pair.py"
api = runpy.run_path(str(SCRIPT))
LIBRARY = 'name="Qatlib"\nversion="2026.12.10"'
PROJECT = '[project]\nname="qatlib-metadata"\nversion="2026.12.10"'
TOOLCHAIN = "leanprover/lean4:v4.35.0"


def git(folder, *args):
    return subprocess.check_output(["git", "-C", folder, "-c", "user.name=Tester",
                                    "-c", "user.email=test@example.invalid",
                                    "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false",
                                    *args], text=True).strip()


def make(root, files):
    root.mkdir()
    git(root, "init", "-q")
    for name, content in files.items():
        f = root / name
        f.parent.mkdir(exist_ok=True)
        f.write_text(content)
    git(root, "add", ".")
    git(root, "commit", "-qm", "fixture")
    return git(root, "rev-parse", "HEAD")


def manifest(sha):
    return {"libraries": [{"namespace": "Qatlib", "repository": "quantum-atlas-ai/qatlib",
                           "commit": sha, "lean_toolchain": TOOLCHAIN}],
            "schema_version": 4, "transition_sha256": "a" * 64}


class TestVersionPair(unittest.TestCase):
    def test_version(self):
        self.assertEqual(api["check_version"](LIBRARY, PROJECT), "v2026.12.10")
        with self.assertRaises(ValueError):
            api["check_version"](LIBRARY, PROJECT.replace("2026.12.10", "4.0.6"))
        for bad in ("4.35.0", "2026.0.1", "2026.13.2", "2026.12.0", "2026.01.03", "2026.12.1.dev"):
            with self.subTest(version=bad), self.assertRaises(ValueError):
                api["check_version"](LIBRARY.replace("2026.12.10", bad),
                                     PROJECT.replace("2026.12.10", bad))

    def test_manifest(self):
        sha = "f" * 40
        for field, value in (("schema_version", 5), ("transition_sha256", "x"), ("libraries", [])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                api["check_manifest"]({**manifest(sha), field: value}, sha, TOOLCHAIN)
        with self.assertRaises(ValueError):
            api["check_manifest"](manifest(sha), "a" * 40, TOOLCHAIN)
        with self.assertRaises(ValueError):
            api["check_manifest"](manifest(sha), sha, "leanprover/lean4:stable")

    def test_published_tags_and_clean_checkout(self):
        with tempfile.TemporaryDirectory() as folder:
            lib, md = Path(folder) / "lib", Path(folder) / "md"
            sha = make(lib, {"lakefile.toml": LIBRARY, "lean-toolchain": TOOLCHAIN})
            first = make(md, {"pyproject.toml": PROJECT,
                              "metadata/manifest.json": json.dumps(manifest(sha))})
            check = api["check"]
            self.assertFalse(check(lib, md, "candidate")["pair_checked"])
            self.assertFalse(check(lib, md, "paired")["tags_checked"])
            git(lib, "tag", "v2026.12.10")
            git(md, "tag", "-a", "v2026.12.10", "-m", "snapshot")
            git(md, "tag", "qatlib-" + sha)
            self.assertEqual(check(lib, md, "published")["metadata_commit"], first)
            (md / "note").write_text("local change")
            with self.assertRaisesRegex(ValueError, "clean"):
                check(lib, md, "published")
            git(md, "add", "note")
            git(md, "commit", "-qm", "unpaired revision")
            with self.assertRaisesRegex(ValueError, "incorrect release tag"):
                check(lib, md, "published")
