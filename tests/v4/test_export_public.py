"""Public projection tests on exact-commit Git fixtures.

The shared store/schema/index modules are supplied as a strict mock contract:
this worktree owns export/reader_view while their implementation lands in a
separate work package. The mock verifies delegation without duplicating their
business logic.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / "python"))

from qatlib_metadata import export  # noqa: E402
from qatlib_metadata.export import (  # noqa: E402
    ExportError,
    audit_candidate_tree,
    export_legacy,
    export_public,
    verify_export_receipt,
)

PUBLIC_FQN = "Qatlib.Papers.Fixture.Main.theorem"
PUBLIC_FILE = "Qatlib/Papers/Fixture/Main.lean"


def git(repository: Path, *arguments: str) -> str:
    return subprocess.check_output(
        ["git", "-C", os.fspath(repository), *arguments], text=True
    ).strip()


def commit(repository: Path, message: str) -> str:
    git(repository, "add", ".")
    git(
        repository,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--quiet",
        "-m",
        message,
    )
    return git(repository, "rev-parse", "HEAD")


def initialize(repository: Path) -> None:
    repository.mkdir()
    git(repository, "init", "--quiet", "--initial-branch=main")


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@contextlib.contextmanager
def shared_contract():
    calls: list[tuple[str, object]] = []

    class Store:
        @classmethod
        def open(cls, root, expected_pin):
            calls.append(("store", expected_pin))
            return cls(root)

        def __init__(self, root):
            self.root = Path(root)
            self._manifest = json.loads((self.root / "metadata/manifest.json").read_text())
            self._papers = json.loads((self.root / "metadata/papers.json").read_text())
            self._units = json.loads((self.root / "metadata/units.json").read_text())
            self._domains = json.loads((self.root / "metadata/domains.json").read_text())

        def manifest(self):
            return self._manifest

        def papers_index(self):
            return self._papers

        def units_index(self):
            return self._units

        def domains(self):
            return self._domains

        def theorems_index(self):
            from qatlib_metadata.theorem_shards import load_index
            return load_index(self.root/"metadata")

        def paper(self, paper_id):
            return json.loads((self.root / "metadata/papers" / f"{paper_id}.json").read_text())

    def validate_tree(root, expected, registry):
        calls.append(("schema", (Path(root), expected, set(registry.get("declarations",registry)))))
        if PUBLIC_FQN not in registry.get("declarations",registry):
            raise ValueError("registry does not contain the public fixture theorem")

    def build_indexes(root, registry):
        calls.append(("indexes", (Path(root), set(registry.get("declarations",registry)))))
        root = Path(root)
        return {
            "papers.json": json.loads((root / "metadata/papers.json").read_text()),
            "units.json": json.loads((root / "metadata/units.json").read_text()),
            "theorems.json": __import__("qatlib_metadata.theorem_shards",fromlist=["load_index"]).load_index(root/"metadata"),
        }

    modules = {
        "qatlib_metadata.store": types.SimpleNamespace(MetadataStore=Store),
        "qatlib_metadata.schema": types.SimpleNamespace(validate_tree=validate_tree),
        "qatlib_metadata.indexes": types.SimpleNamespace(build_indexes=build_indexes),
    }
    with mock.patch.dict(sys.modules, modules):
        yield calls


class ExportFixture:
    def __init__(self, directory: Path):
        self.directory = directory
        self.public = directory / "public"
        self.metadata = directory / "metadata"
        initialize(self.public)
        initialize(self.metadata)
        (self.public / PUBLIC_FILE).parent.mkdir(parents=True)
        (self.public / PUBLIC_FILE).write_text("theorem fixture : True := trivial\n")
        (self.public/"lean-toolchain").write_text("leanprover/lean4:v4.35.0\n")
        self.public_commit = commit(self.public, "pin public code")
        self.metadata_tree = self.metadata / "metadata"
        self._write_metadata()
        self.metadata_commit = commit(self.metadata, "pin metadata")
        self.declarations = directory / "declarations.jsonl"
        # Unit fixture for release evidence shape; actual Lean export is covered
        # independently by test_theorem_index's pinned compiled fixture.
        import hashlib
        from qatlib_metadata.declarations import FORMAT_VERSION, ARTIFACT_SUFFIXES
        def digest(bytes_):return hashlib.sha256(bytes_).hexdigest()
        source_sha=digest((self.public/PUBLIC_FILE).read_bytes())
        module=PUBLIC_FILE.removesuffix(".lean").replace("/",".")
        stmt=f"theorem {PUBLIC_FQN.rsplit(chr(46),1)[-1]} : True"
        pos={"line":1,"column":0}
        span={"start":pos,"end":pos}
        row={"fqn":PUBLIC_FQN,"file":PUBLIC_FILE,"module":module,"type":"True",
             "statement":stmt,"statement_sha256":digest(stmt.encode()),"source_sha256":source_sha,
             "range":span,"selection_range":span}
        self.declarations.write_text(json.dumps(row)+"\n")
        write_json(self.declarations.with_suffix(".manifest.json"),{
            "format":FORMAT_VERSION,"namespace":"Qatlib","commit":self.public_commit,
            "toolchain":"leanprover/lean4:v4.35.0","declarations_file":self.declarations.name,
            "declarations_sha256":digest(self.declarations.read_bytes()),"declaration_count":1,
            "modules":[{"file":PUBLIC_FILE,"module":module,"source_sha256":source_sha,
                        "artifacts":{suffix:"a"*64 for suffix in ARTIFACT_SUFFIXES}}]})

    def _write_metadata(self, *, schema_version=4, private=False, fqn=PUBLIC_FQN):
        manifest = {
            "schema_version": schema_version,
            "libraries": [
                {
                    "repository": "quantum-atlas-ai/qatlib",
                    "namespace": "Qatlib",
                    "commit": self.public_commit,
                    "lean_toolchain": "leanprover/lean4:v4.35.0",
                }
            ],
        }
        paper = {
            "id": "Fixture",
            "title": "Fixture paper",
            "source": {"kind": "paper", "sha256": "a" * 64},
            "claims": [{"id": "c001"}],
            "supplemental_results": [],
            "theorem_bindings": [{"fqn": fqn, "claims": ["c001"]}],
        }
        if private:
            paper["private_path"] = "/home/example/private/source.pdf"
        write_json(self.metadata_tree / "manifest.json", manifest)
        write_json(self.metadata_tree / "domains.json", {"schema_version": 1, "domains": []})
        write_json(self.metadata_tree / "papers.json", {"Fixture": {"file": "metadata/papers/Fixture.json", "modules": []}})
        write_json(self.metadata_tree / "papers/Fixture.json", paper)
        write_json(self.metadata_tree / "units.json", {})
        write_json(self.metadata_tree / "theorems.json", {fqn: {"file": PUBLIC_FILE}})

    def rewrite(self, **options) -> str:
        self._write_metadata(**options)
        return commit(self.metadata, "rewrite fixture")


class PublicExportTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.fixture = ExportFixture(self.directory)

    def export(self, name="out", metadata_commit=None):
        output = self.directory / name
        revision = metadata_commit or self.fixture.metadata_commit
        # Existing projection cases exercise the historical exact-pair replay.
        with mock.patch.object(export, "HISTORICAL_PAIRS", {(revision, self.fixture.public_commit)}):
            return output, export_public(
            revision,
            self.fixture.public_commit,
            output,
            metadata_repo=self.fixture.metadata,
            public_repo=self.fixture.public,
            declarations=self.fixture.declarations,
        )

    def verify_historical(self, path):
        with mock.patch.object(export, "HISTORICAL_PAIRS", {(self.fixture.metadata_commit,self.fixture.public_commit)}):
            return verify_export_receipt(path)

    def test_receipt_write_failure_leaves_no_public_tree(self):
        from qatlib_metadata import common
        with shared_contract(), mock.patch.object(common, "atomic_write", side_effect=OSError("injected receipt failure")):
            with self.assertRaisesRegex(OSError,"injected"):
                self.export("receipt-failure")
        self.assertFalse((self.directory/"receipt-failure").exists())

    def test_nonhistorical_pair_requires_manifest_transition_digest(self):
        with shared_contract():
            root, receipt = self.export("pair-missing")
        path = root.with_name("pair-missing.receipt.json")
        with self.assertRaisesRegex(ExportError,"transition digest"):
            verify_export_receipt(path)
        receipt["transition_sha256"] = "a"*64
        write_json(path, receipt)
        with self.assertRaisesRegex(ExportError,"transition digest"):
            verify_export_receipt(path)

    def test_new_release_requires_transition_receipt(self):
        with self.assertRaisesRegex(ExportError, "checked release transition"):
            export_public(self.fixture.metadata_commit, self.fixture.public_commit,
                          self.directory / "not-released", metadata_repo=self.fixture.metadata,
                          public_repo=self.fixture.public, declarations=self.fixture.declarations)

    def test_schema_keywords_are_not_mistaken_for_declaration_names(self):
        schema_path = self.fixture.metadata_tree / "schemas/v4/papers-index.schema.json"
        write_json(schema_path, {"type": "object", "properties": {
            "theorems": {"type": "integer", "minimum": 0}
        }})
        revision = commit(self.fixture.metadata, "include public schema")
        with shared_contract():
            output, result = self.export("schema-tree", revision)
        self.assertIn("metadata/schemas/v4/papers-index.schema.json", result["files"])
        self.assertTrue((output / "metadata/schemas/v4/papers-index.schema.json").is_file())

    def test_fixed_commits_export_identical_trees_and_external_receipt(self):
        before = {
            repo: (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain"))
            for repo in (self.fixture.metadata, self.fixture.public)
        }
        with shared_contract() as calls:
            first, receipt = self.export("first")
            second, _ = self.export("second")
        self.assertEqual(
            sorted(path.relative_to(first).as_posix() for path in first.rglob("*")),
            sorted(path.relative_to(second).as_posix() for path in second.rglob("*")),
        )
        for relative in sorted(path.relative_to(first).as_posix() for path in first.rglob("*")):
            if (first / relative).is_file():
                self.assertEqual((first / relative).read_bytes(), (second / relative).read_bytes(), relative)
        self.assertEqual(receipt["tree_sha256"], _receipt(second)["tree_sha256"])
        self.assertEqual(receipt["metadata_commit"], self.fixture.metadata_commit)
        self.assertEqual(receipt["public_commit"], self.fixture.public_commit)
        self.assertEqual(receipt["output"], "first")
        self.assertEqual([call[0] for call in calls], ["schema", "store", "indexes"] * 2)
        self.assertEqual(
            before,
            {
                repo: (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain"))
                for repo in (self.fixture.metadata, self.fixture.public)
            },
        )
        self.assertEqual(self.verify_historical(first.with_name("first.receipt.json")), receipt)

    def test_reader_archive_is_reproducible_and_bound_to_pairing(self):
        with shared_contract():
            output, pair = self.export("reader-tree")
        receipt = output.with_name("reader-tree.receipt.json")
        a = output.with_name("first.tar.gz")
        b = output.with_name("second.tar.gz")
        with mock.patch.object(export,"HISTORICAL_PAIRS",{(pair["metadata_commit"],pair["public_commit"])}):
            result = export.package_reader_archive(receipt,a)
            self.assertEqual(export.package_reader_archive(receipt,b),result)
            self.assertEqual(a.read_bytes(),b.read_bytes())
            self.assertEqual(result["files"],len(pair["files"]))
            with self.assertRaises(FileExistsError):
                export.package_reader_archive(receipt,a)

    def test_receipt_rejects_every_file_digest_error(self):
        with shared_contract():
            output, receipt = self.export()
        receipt_path = output.with_name("out.receipt.json")
        for relative in sorted(receipt["files"]):
            with self.subTest(relative=relative):
                self.verify_historical(receipt_path)
                target = output / relative
                original = target.read_bytes()
                target.write_bytes(original + b"tamper")
                with self.assertRaisesRegex(ExportError, "digest"):
                    verify_export_receipt(receipt_path)
                target.write_bytes(original)

    def test_rejects_non_public_fqn_private_field_and_wrong_version(self):
        cases = (
            ({"fqn": "QatlibDev.Papers.Fixture.Main.theorem"}, "FQNs absent"),
            ({"private": True}, "private or process field"),
            ({"schema_version": 3}, "schema version 4"),
        )
        for options, diagnostic in cases:
            with self.subTest(options=options):
                revision = self.fixture.rewrite(**options)
                with shared_contract(), self.assertRaisesRegex(ExportError, diagnostic):
                    self.export(f"rejected-{len(options)}-{options.get('schema_version', 4)}", revision)

    def test_private_path_scan_distinguishes_public_urls_and_local_paths(self):
        export._reject_private_data({"url":"https://university.example/home/author/paper.pdf",
                                     "citation":"See https://example.org/users/1 and time/space.",
                                     "statement":r"$E(X:\bar{X})$, $r:\ |A|$."},"paper")
        for path in ("/home/user/private.pdf","Document: /tmp/work/a.pdf","file:///Users/a/file.pdf","C:/Users/a/book.pdf",r"C:\Users\a\book.pdf",r"D:\secret.txt"):
            with self.subTest(path=path), self.assertRaisesRegex(ExportError,"private machine path"):
                export._reject_private_data({"note":path},"paper")
        with self.assertRaisesRegex(ExportError,"private repository link"):
            export._reject_private_data({"url":"https://github.com/quantum-atlas-ai/qatlib-dev/blob/main/x"},"paper")

    def test_theorem_index_names_are_not_private_metadata_field_names(self):
        row={"module":"Qatlib.Concepts.Resource.Main","statement":"theorem source_ledger : True",
             "file":"Qatlib/Concepts/Resource/Main.lean","statement_sha256":"a"*64,"paper_links":[]}
        data={"Qatlib.Concepts.Resource.source_ledger":row,
              "Real.boundary_ledger":row}
        for path in ("metadata/theorems.json","metadata/theorems/a.json"):
            export._reject_private_data(data,path)
            contaminated={"Qatlib.Concepts.Resource.source_ledger":{**row,"private_path":"/home/user/a"}}
            with self.assertRaisesRegex(ExportError,"private or process field"):
                export._reject_private_data(contaminated,path)
        with self.assertRaisesRegex(ExportError,"private or process field"):
            export._reject_private_data(data,"metadata/papers/Test.json")

    def test_rejects_manifest_self_reference_and_pin_mismatch(self):
        self_pin = {
            "schema_version": 4,
            "libraries": [
                {
                    "repository": "quantum-atlas-ai/qatlib",
                    "namespace": "Qatlib",
                    "commit": self.fixture.metadata_commit,
                    "lean_toolchain": "leanprover/lean4:v4.35.0",
                }
            ],
        }
        with self.assertRaisesRegex(ExportError, "own Metadata commit"):
            export._validate_manifest(
                self_pin, self.fixture.metadata_commit, self.fixture.public_commit
            )

        manifest = self.fixture.metadata_tree / "manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "libraries": [
                        {
                            "repository": "quantum-atlas-ai/qatlib",
                            "namespace": "Qatlib",
                            "commit": "0" * 40,
                            "lean_toolchain": "leanprover/lean4:v4.35.0",
                        }
                    ],
                }
            )
        )
        revision = commit(self.fixture.metadata, "wrong pin")
        with shared_contract(), self.assertRaisesRegex(ExportError, "does not match"):
            self.export(metadata_commit=revision)

    def test_legacy_entry_replays_only_an_old_revision(self):
        legacy = self.fixture.metadata / "public/metadata/papers.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text('{"Fixture": {}}\n')
        revision = commit(self.fixture.metadata, "legacy data")
        (self.fixture.metadata / "README.md").write_text("current checkout\n")
        commit(self.fixture.metadata, "current checkout")
        destination = self.directory / "legacy"
        export_legacy(self.fixture.metadata, revision, destination)
        self.assertEqual((destination / "papers.json").read_bytes(), b'{"Fixture": {}}\n')
        self.assertEqual(
            json.loads((destination / "source.json").read_text())["revision"], revision
        )
        with self.assertRaisesRegex(ExportError, "historical commits"):
            export_legacy(self.fixture.metadata, git(self.fixture.metadata, "rev-parse", "HEAD"), self.directory / "current")

    def test_candidate_audit_uses_explicit_allowlist(self):
        candidate = self.directory / "candidate"
        for relative in (
            "LICENSE",
            "pyproject.toml",
            "metadata/manifest.json",
            "python/qatlib_metadata/export.py",
        ):
            path = candidate / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}\n" if path.suffix == ".json" else "fixture\n")
        private = candidate / "TASK/task.json"
        private.parent.mkdir(parents=True)
        private.write_text("{}\n")
        result = audit_candidate_tree(candidate)
        self.assertFalse(result["ready"])
        self.assertEqual(result["rejected"], ["TASK/task.json"])
        historical = candidate / "docs/claim-audit.md"
        historical.parent.mkdir(parents=True)
        historical.write_text("private history\n")
        self.assertIn("docs/claim-audit.md", audit_candidate_tree(candidate)["rejected"])
        historical.unlink()
        private.unlink()
        self.assertTrue(audit_candidate_tree(candidate)["ready"])


def _receipt(output: Path):
    return json.loads(output.with_name(output.name + ".receipt.json").read_text())


if __name__ == "__main__":
    unittest.main()
