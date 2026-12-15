"""Reuse one complete, independently pinned grouped theorem export.

Run after the current audit has been signed, before creating its registry
binding. A miss is an error. This command never starts Lean, selects a subset,
changes the previous registration or signs anything.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import runpy
import shutil
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from . import declarations as d
from .common import canonical_json, digest_bytes, read_json

# The receipt verifier is part of the mathematical repository. Load only its
# reviewed Git blob, never Python supplied in a downloaded artifact.
RECEIPT_API = "3c4e1f741fb45c1fe6ef561b65d0df24c688b8ff7e712c3e72b5a54f285e9457"
REPOSITORY = "quantum-atlas-ai/qatlib-staging"
COMPANIONS = (*d.ARTIFACT_SUFFIXES, ".ilean", ".ir", ".ir.sig")
OUTPUTS = ("declarations.jsonl", "render-batches.json", "exact-reuse.json", "declarations.manifest.json")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def regular(path):
    require(path.is_file() and not path.is_symlink(), f"expected regular file: {path.name}")
    return path


def sha(path):
    with regular(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])


def receipt_api(repo, commit):
    data = git(repo, "show", commit + ":scripts/verification_receipt.py")
    require(digest_bytes(data) == RECEIPT_API, "unrecognized verification receipt API")
    with TemporaryDirectory() as folder:
        module = Path(folder) / "verification_receipt.py"
        module.write_bytes(data)
        return SimpleNamespace(**runpy.run_path(str(module)))


def checked_receipt(api, repo, evidence, key, commit, run, attempt):
    require(d.COMMIT_RE.fullmatch(commit) and d._resolve_commit(repo) == commit, "snapshot HEAD differs")
    require(not (repo / "lakefile.lean").exists(), "unexpected second Lake configuration")
    require(
        all(isinstance(v, str) and re.fullmatch(r"[1-9][0-9]{0,19}", v) for v in (run, attempt)),
        "invalid workflow identity",
    )
    producer = {
        "repo": REPOSITORY,
        "ref": "refs/heads/main",
        "commit": commit,
        "run": run,
        "run_attempt": attempt,
        "workflow_ref": REPOSITORY + "/.github/workflows/build.yml@refs/heads/main",
    }
    raw = regular(evidence / "unsigned-evidence.json")
    receipt_sha = sha(raw)
    api.verify_signature(raw, regular(evidence / "receipt.sig"), key)
    receipt = read_json(raw)
    require(read_json(regular(evidence / "producer.json")) == producer, "unexpected registry producer")
    identity = api.source_identity(repo, commit)
    api.verify_payload(
        receipt,
        identity,
        read_json(regular(evidence / "platform.json")),
        producer,
        regular(evidence / "full-outputs.jsonl"),
    )
    require(sha(raw) == receipt_sha, "signed evidence changed")
    results = read_json(regular(evidence / "gate-results.json"))
    require(set(results) == set(receipt["gate_logs"]), "gate inventory differs")
    for gate, digest in receipt["gate_logs"].items():
        require(
            results[gate] == {"exit_code": 0, "log_sha256": digest}
            and sha(evidence / (gate + ".log")) == digest,
            f"gate log differs: {gate}",
        )
    require(
        api.audit_evidence(evidence / "axiom_audit.log", len(identity["modules"])) == receipt["audit"],
        "full audit differs",
    )
    require(
        not git(repo, "diff", "--name-only", commit, "--", *api.INPUTS, *api.DRIVERS),
        "dirty source or build inputs",
    )
    require(
        not git(repo, "ls-files", "--others", "--", "Qatlib/*.lean", "Qatlib.lean", "lakefile.lean"),
        "untracked mathematical input",
    )
    return receipt, receipt_sha


def same_compilation(previous, current):
    # The workflow can change between two independently signed builds. Both
    # are authenticated against their own immutable commits, including drivers.
    def stable(source):
        drivers = source["driver_sha256"]
        require(".github/workflows/build.yml" in drivers, "missing build workflow identity")
        return {
            **{k: v for k, v in source.items() if k not in ("tree", "driver_sha256")},
            "drivers": {k: v for k, v in drivers.items() if k != ".github/workflows/build.yml"},
        }

    require(
        stable(previous["source"]) == stable(current["source"]), "source, lock, toolchain or audit changed"
    )
    for field in ("platform", "module_evidence", "module_evidence_sha256", "outputs_sha256"):
        require(previous[field] == current[field], f"signed inputs differ: {field}")
    for field in ("modules", "declarations", "public", "private"):
        require(previous["audit"][field] == current["audit"][field], f"audit counts differ: {field}")


def checked_plan(previous, current, manifest, signed):
    sources = d.read_module_list(regular(previous / "modules.txt"))
    require(sources == d.read_module_list(regular(current / "modules.txt")), "module lists differ")
    modules, excluded = d._module_inputs(sources, "Qatlib")
    require(modules and not excluded and manifest["excluded_modules"] == [], "partial module inventory")
    expected = sorted(r["path"] for r in signed["module_evidence"] if r["module"] != "Qatlib")
    require(
        sorted(sources) == expected and len(expected) == len(signed["module_evidence"]) - 1,
        "incomplete source census",
    )
    fields = {
        "namespace": "Qatlib",
        "format": d.FORMAT_VERSION,
        "declarations_file": "declarations.jsonl",
        "lock_sha256": signed["source"]["lock_sha256"],
        "toolchain": signed["source"]["toolchain"],
        "driver_sha256": sha(Path(d.__file__)),
        "exporter_sha256": sha(d.EXPORTER),
        "exported_module_count": 0 if "exact_reuse_sha256" in manifest else len(modules),
        "reused_module_count": len(modules) if "exact_reuse_sha256" in manifest else 0,
        "module_list_sha256": digest_bytes(d._json_bytes(expected)),
    }
    if "exact_reuse_sha256" in manifest:
        anchor = manifest["exact_reuse_sha256"]
        require(
            isinstance(anchor, str) and re.fullmatch("[0-9a-f]{64}", anchor), "invalid exact reuse digest"
        )
        fields["exact_reuse_sha256"] = anchor
    require(
        set(manifest)
        == set(fields)
        | {
            "commit",
            "modules",
            "excluded_modules",
            "declaration_count",
            "declarations_sha256",
            "render_batch_count",
            "render_batches_sha256",
        },
        "unknown registry manifest fields",
    )
    path = regular(previous / "render-batches.json")
    groups = d._render_batches(path, modules, 64)
    plan = [[item.source for item in batch] for batch in groups]
    fields.update(render_batch_count=len(plan), render_batches_sha256=digest_bytes(d._json_bytes(plan)))
    for field, expected_value in fields.items():
        require(
            type(manifest.get(field)) is type(expected_value) and manifest[field] == expected_value,
            f"previous export mismatch: {field}",
        )
    require([r["file"] for r in manifest["modules"]] == expected, "manifest inventory differs")
    return path, sha(path)


def exact_manifest(manifest, commit, anchor):
    """Reconstruct the immediate parent from the same immutable inventory."""
    data = {k: v for k, v in manifest.items() if k != "exact_reuse_sha256"}
    size = len(data["modules"])
    if anchor is None:
        return {**data, "commit": commit, "exported_module_count": size, "reused_module_count": 0}
    require(isinstance(anchor, str) and re.fullmatch("[0-9a-f]{64}", anchor), "invalid reuse anchor")
    return {
        **data,
        "commit": commit,
        "exported_module_count": 0,
        "reused_module_count": size,
        "exact_reuse_sha256": anchor,
    }


def check_lineage(folder, manifest, binding, key_sha, plan_sha, drivers):
    """The independently pinned manifest commits to the record except the
    current binding, which itself hashes the manifest and must be re-derived.
    Retain one previous digest, never a nested record or an ancestor checkout.
    """
    filename = folder / "exact-reuse.json"
    anchor = manifest.get("exact_reuse_sha256")
    if anchor is None:
        require(not os.path.lexists(filename), "unexpected reuse evidence on a fresh export")
        return
    record = read_json(regular(filename))
    require(sha(filename) == digest_bytes(canonical_json(record)), "noncanonical grouped reuse proof")
    supplied = record.pop("current_binding")
    require(supplied == binding, "reuse binding differs from the verified native binding")
    require(digest_bytes(canonical_json(record)) == anchor, "untrusted grouped reuse evidence")
    parent = record["previous_binding"]
    require(parent.keys() == binding.keys(), "parent binding fields differ")
    for k in binding.keys() - {"producer", "receipt_sha256", "registry_manifest_sha256"}:
        require(parent[k] == binding[k], f"ancestor identity drift: {k}")
    producer = parent["producer"]
    require(
        d.COMMIT_RE.fullmatch(producer["commit"]) and re.fullmatch("[0-9a-f]{64}", parent["receipt_sha256"]),
        "invalid previous producer",
    )
    require(producer.keys() == binding["producer"].keys(), "parent producer fields differ")
    for k in producer.keys() - {"run", "run_attempt", "commit"}:
        require(producer[k] == binding["producer"][k], "unrecognized ancestor workflow")
    for k in ("run", "run_attempt"):
        require(re.fullmatch(r"[1-9][0-9]{0,19}", producer[k]), "invalid ancestor run")
    older = exact_manifest(manifest, producer["commit"], record["previous_exact_reuse_sha256"])
    require(
        digest_bytes(canonical_json(older)) == parent["registry_manifest_sha256"],
        "parent does not identify the same full inventory",
    )
    previous_drivers = record["previous_drivers"]
    require(previous_drivers.keys() == drivers.keys(), "unexpected prior build driver inventory")
    for k, value in previous_drivers.items():
        require(
            re.fullmatch("[0-9a-f]{64}", value)
            and (k == ".github/workflows/build.yml" or value == drivers[k]),
            "prior build driver mismatch",
        )
    expected = lineage(older, parent, key_sha, plan_sha, previous_drivers, drivers)
    require(record == expected, "inconsistent prior reuse fields")


def lineage(previous, binding, key_sha, plan_sha, before, after):
    return {
        "format": "qatlib-metadata.grouped-reuse.v2",
        "trusted_key_sha256": key_sha,
        "previous_binding_sha256": digest_bytes(d._json_bytes(binding) + b"\n"),
        "previous_binding": binding,
        "previous_exact_reuse_sha256": previous.get("exact_reuse_sha256"),
        "render_batches_sha256": previous["render_batches_sha256"],
        "render_plan_file_sha256": plan_sha,
        "reuse_driver_sha256": sha(Path(__file__)),
        "render_batch_count": previous["render_batch_count"],
        "files_checked": (len(previous["modules"]) + 1) * (len(COMPANIONS) + 1),
        "previous_drivers": before,
        "current_drivers": after,
    }


def check_artifacts(repo, root, rows):
    """Rehash all companions and compare the actual Lake trace, including the aggregate."""
    seals = {}
    directories = set()
    for row in rows:
        name = row["module"]
        source = row["path"]
        require(re.fullmatch(r"[a-f0-9]{16}", row["dep_hash"]), f"missing dependency hash: {name}")
        require(source == name.replace(".", "/") + ".lean", "noncanonical module path")
        require(sha(repo / source) == row["source_sha256"], f"changed source: {name}")
        require(set(row["compiled"]) == set(COMPANIONS), f"missing compiled layer: {name}")
        for suffix in (*COMPANIONS, ".trace"):
            path = d._artifact_path(root, source, suffix)
            if path.parent not in directories:
                require(path.parent.resolve() == path.parent, f"unexpected artifact directory: {name}")
                directories.add(path.parent)
            require(path not in seals, f"duplicate artifact path: {name}")
            seals[path] = path.stat(follow_symlinks=False)
            require(stat.S_ISREG(seals[path].st_mode), "nonregular artifact")
            if suffix == ".trace":
                trace = read_json(regular(path))
                require(
                    isinstance(trace, dict) and trace.get("depHash") == row["dep_hash"],
                    f"trace differs: {name}",
                )
            else:
                with path.open("rb") as f:
                    actual = hashlib.file_digest(f, "sha256").hexdigest()
                require(actual == row["compiled"][suffix], f"compiled bytes differ: {name}{suffix}")
    return seals


def reuse(a):
    """Emit an exact copy only after both native bindings and the complete inventory agree."""
    old, new = a.previous_evidence, a.evidence
    require(old != new and a.previous_snapshot != a.repo_root, "use independent worktrees and evidence")
    require(new.is_dir() and not new.is_symlink(), "missing current evidence directory")
    for name in (*OUTPUTS, "registry-binding.json"):
        require(not os.path.lexists(new / name), f"output already exists: {name}")
    for digest in (a.previous_manifest_sha256, a.previous_binding_sha256):
        require(re.fullmatch("[a-f0-9]{64}", digest), "expected independent SHA-256 pins")
    old_manifest = old / "declarations.manifest.json"
    old_binding = old / "registry-binding.json"
    old_jsonl = old / "declarations.jsonl"
    require(sha(old_manifest) == a.previous_manifest_sha256, "previous manifest not trusted")
    require(sha(old_binding) == a.previous_binding_sha256, "previous binding not trusted")
    binding = read_json(old_binding)
    require(
        binding["registry_manifest_sha256"] == a.previous_manifest_sha256,
        "trusted manifest and binding do not correspond",
    )
    require(d.COMMIT_RE.fullmatch(a.commit) and d.COMMIT_RE.fullmatch(a.previous_commit), "invalid commits")
    git(a.repo_root, "merge-base", "--is-ancestor", a.previous_commit, a.commit)
    api = receipt_api(a.repo_root, a.commit)
    key = regular(a.trusted_key)
    key_sha = sha(key)
    prev, previous_sha = checked_receipt(
        api,
        a.previous_snapshot,
        old,
        key,
        a.previous_commit,
        a.previous_run_id,
        binding["producer"]["run_attempt"],
    )
    now, current_sha = checked_receipt(api, a.repo_root, new, key, a.commit, a.run_id, a.run_attempt)
    same_compilation(prev, now)
    require(
        api.bind_registry(old / "unsigned-evidence.json", regular(old_jsonl), old_manifest) == binding,
        "previous binding does not match signed compiled inventory",
    )
    manifest = read_json(old_manifest)
    plan_path, plan_sha = checked_plan(old, new, manifest, now)
    require(
        digest_bytes(canonical_json(manifest)) == a.previous_manifest_sha256,
        "previous manifest is not canonical",
    )
    before = prev["source"]["driver_sha256"]
    after = now["source"]["driver_sha256"]
    check_lineage(old, manifest, binding, key_sha, plan_sha, before)
    record = lineage(manifest, binding, key_sha, plan_sha, before, after)
    require(
        record["previous_binding_sha256"] == a.previous_binding_sha256, "previous binding is not canonical"
    )
    previous_registry = d.load_verified_registry(old_jsonl, a.previous_snapshot)
    require(
        previous_registry["manifest"] == manifest
        and len(previous_registry["declarations"]) == binding["declaration_count"] > 0,
        "previous registry not complete",
    )
    del previous_registry
    seals = check_artifacts(a.repo_root, a.artifact_dir, now["module_evidence"])
    with TemporaryDirectory(dir=new) as folder:
        stage = Path(folder)
        # Preserve every existing row and the original plan. Only the new
        # sidecar identifies this as full reuse from an independently verified build.
        shutil.copyfile(old_jsonl, stage / "declarations.jsonl")
        shutil.copyfile(plan_path, stage / "render-batches.json")
        require(record["files_checked"] == len(seals), "compiled inventory incomplete")
        updated = exact_manifest(manifest, a.commit, digest_bytes(canonical_json(record)))
        (stage / "declarations.manifest.json").write_bytes(canonical_json(updated))
        require(sha(stage / "render-batches.json") == plan_sha, "render plan changed")
        require(
            digest_bytes(d._json_bytes(read_json(stage / "render-batches.json")))
            == manifest["render_batches_sha256"],
            "copied rendering groups differ",
        )
        d.load_verified_registry(stage / "declarations.jsonl", a.repo_root)
        candidate = api.bind_registry(
            new / "unsigned-evidence.json", stage / "declarations.jsonl", stage / "declarations.manifest.json"
        )
        require(
            candidate["receipt_sha256"] == current_sha
            and binding["receipt_sha256"] == previous_sha
            and candidate["declarations_sha256"] == binding["declarations_sha256"]
            and candidate["declaration_count"] == binding["declaration_count"]
            and candidate["module_count"] == binding["module_count"],
            "current binding differs",
        )
        require(
            sha(old_manifest) == a.previous_manifest_sha256
            and sha(old_binding) == a.previous_binding_sha256
            and sha(key) == key_sha,
            "trusted input changed",
        )
        require(
            d._resolve_commit(a.repo_root) == a.commit
            and d._resolve_commit(a.previous_snapshot) == a.previous_commit,
            "source revision changed",
        )
        for path, original in seals.items():
            current = path.stat(follow_symlinks=False)
            require(
                (
                    original.st_dev,
                    original.st_ino,
                    original.st_size,
                    original.st_mtime_ns,
                    original.st_ctime_ns,
                )
                == (
                    current.st_dev,
                    current.st_ino,
                    current.st_size,
                    current.st_mtime_ns,
                    current.st_ctime_ns,
                ),
                "artifact changed during verification",
            )
        record["current_binding"] = candidate
        (stage / "exact-reuse.json").write_bytes(canonical_json(record))
        published = []
        try:
            for name in OUTPUTS:
                os.link(stage / name, new / name)
                published.append(name)
        except OSError:
            for name in published:
                if (stage / name).samefile(new / name):
                    (new / name).unlink()
            raise
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("repo-root", "artifact-dir", "evidence", "previous-snapshot", "previous-evidence"):
        parser.add_argument("--" + key, type=lambda value: Path(value).resolve(strict=True), required=True)
    parser.add_argument("--trusted-key", type=Path, required=True)
    for key in (
        "commit",
        "run-id",
        "run-attempt",
        "previous-commit",
        "previous-run-id",
        "previous-manifest-sha256",
        "previous-binding-sha256",
    ):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args(argv)
    try:
        record = reuse(args)
    except (
        KeyError,
        OSError,
        ValueError,
        TypeError,
        d.DeclarationError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Exact grouped reuse failed: {error}\n")
    binding = record["current_binding"]
    print(
        "EXACT_GROUPED_REUSE_OK",
        binding["module_count"],
        binding["declaration_count"],
        binding["declarations_sha256"],
    )


if __name__ == "__main__":
    main()
