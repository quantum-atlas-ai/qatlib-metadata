"""Verify the calendar version, public identity and optional immutable release tags."""
import argparse
from pathlib import Path
import json
import re
import subprocess
import tomllib


def git(repo, *command):
    return subprocess.check_output(["git", "--no-optional-locks", "-C", repo, *command],
                                   text=True).strip()


def check_version(library, project):
    public = tomllib.loads(library)
    metadata = tomllib.loads(project)["project"]
    if public["name"] != "Qatlib" or metadata["name"] != "qatlib-metadata":
        raise ValueError("expected the Qatlib and Metadata projects")
    version = public["version"]
    if not re.fullmatch(r"20[0-9]{2}\.(?:[1-9]|1[0-2])\.[1-9][0-9]*", version):
        raise ValueError("expected a calendar version YYYY.M.N with a positive monthly ordinal")
    if metadata["version"] != version:
        raise ValueError("calendar versions differ")
    return "v" + version


def check_manifest(doc, public_sha, toolchain):
    expected = {"namespace": "Qatlib", "repository": "quantum-atlas-ai/qatlib",
                "commit": public_sha, "lean_toolchain": toolchain}
    if doc.get("schema_version") != 4 or doc.get("libraries") != [expected]:
        raise ValueError("schema, public commit or toolchain mismatch")
    if not re.fullmatch(r"[a-f0-9]{64}", doc.get("transition_sha256", "")):
        raise ValueError("missing transition digest")


def check(library, metadata, phase):
    if phase not in {"candidate", "paired", "published"}:
        raise ValueError("unknown release phase")
    if phase == "candidate":
        result = check_version((library / "lakefile.toml").read_text(),
                               (metadata / "pyproject.toml").read_text())
        return {"phase": phase, "version": result, "pair_checked": False, "tags_checked": False}

    sha = git(library, "rev-parse", "HEAD")
    meta = git(metadata, "rev-parse", "HEAD")
    for root in (library, metadata):
        if git(root, "status", "--porcelain"):
            raise ValueError("the release check requires clean worktrees")
    version = check_version(git(library, "show", sha + ":lakefile.toml"),
                            git(metadata, "show", meta + ":pyproject.toml"))
    doc = json.loads(git(metadata, "show", meta + ":metadata/manifest.json"))
    check_manifest(doc, sha, git(library, "show", sha + ":lean-toolchain"))
    if phase == "published":
        for root, tag, commit in ((library, version, sha), (metadata, version, meta),
                                   (metadata, "qatlib-" + sha, meta)):
            if git(root, "rev-parse", "--verify", "refs/tags/" + tag + "^{commit}") != commit:
                raise ValueError("incorrect release tag " + tag)
    return {"phase": phase, "version": version, "public_commit": sha, "metadata_commit": meta,
            "pair_checked": True, "tags_checked": phase == "published"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True, help="local Qatlib checkout")
    parser.add_argument("--metadata", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--phase", choices=("candidate", "paired", "published"), default="published")
    args = parser.parse_args()
    try:
        result = check(args.library, args.metadata, args.phase)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"VERSION_PAIR_ERROR: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
