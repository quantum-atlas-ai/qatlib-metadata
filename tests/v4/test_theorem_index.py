import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from qatlib_metadata import declarations

COMMIT = "a" * 40
TOOLCHAIN = "leanprover/lean4:v4.35.0"


def position(line=3):
    return {"line": line, "column": 0, "char_utf16": 0}


def source_range(line=3):
    return {"start": position(line), "end": position(line + 1)}


def declaration_row(module, name="result", elaborated_type="True", line=3):
    return {
        "kind": "declaration",
        "module": module.module,
        "file": module.source,
        "fqn": f"Qatlib.Fixture.{name}",
        "type": elaborated_type,
        "note": "Fixture declaration documentation.",
        "range": source_range(line),
        "selection_range": source_range(line),
    }


def completion(module):
    return {"kind": "module", "module": module.module,
            "file": module.source, "declarations": 1}


class RegistryFixture:
    def __init__(self, root, sources):
        self.root = root
        self.repo = root / "repo"
        self.artifacts = root / "artifacts"
        self.sources = sources
        self.repo.mkdir()
        self.artifacts.mkdir()
        (self.repo / "lean-toolchain").write_text(TOOLCHAIN + "\n", encoding="utf-8")
        for source in sources:
            path = self.repo / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"-- {source}\n", encoding="utf-8")
            for suffix in declarations.ARTIFACT_SUFFIXES:
                artifact = declarations._artifact_path(self.artifacts, source, suffix)
                artifact.parent.mkdir(parents=True, exist_ok=True)
                artifact.write_bytes(f"{source}:{suffix}".encode())

    def build(self, runner, **kwargs):
        return declarations.build_declaration_registry(
            self.repo, self.artifacts, self.sources,
            namespace="Qatlib", commit=COMMIT, out=self.root / "declarations.jsonl",
            runner=runner, commit_resolver=lambda _: COMMIT, **kwargs)


class DeclarationRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def fixture(self, sources=("Qatlib/Fixture/A.lean",)):
        return RegistryFixture(self.root, sources)

    def test_context_partition_uses_fresh_compiler_rows(self):
        sources = [f"Qatlib/Fixture/{label}.lean" for label in "ABCD"]
        fixture = self.fixture(sources)
        groups = [[sources[2], sources[0]], [sources[3]], [sources[1]]]
        path = self.root / "render.json"
        path.write_text(json.dumps(groups, indent=1))
        calls = []

        def runner(command, **kwargs):
            calls.append(command[4:])
            rows = []
            for file in command[4:]:
                module = declarations.ModuleInput(file, file[:-5].replace("/", "."))
                rows.extend([declaration_row(module, name=Path(file).stem, elaborated_type="False"),
                             completion(module)])
            return types.SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, rows)), stderr="")

        result = fixture.build(runner, batch_size=2, render_batches=path)
        self.assertEqual(calls, groups)
        self.assertEqual(result["render_batch_count"], 3)
        self.assertEqual(result["render_batches_sha256"],
                         hashlib.sha256(declarations._json_bytes(groups)).hexdigest())
        self.assertEqual(result["reused_module_count"], 0)
        records = declarations.load_declarations(self.root / "declarations.jsonl")
        self.assertEqual([r["type"] for r in records], ["False"] * 4)

    def test_context_partition_rejects_incomplete_or_untrusted_inputs(self):
        a, b = "Qatlib/Fixture/A.lean", "Qatlib/Fixture/B.lean"
        fixture = self.fixture([a, b])
        path = self.root / "render.json"
        for groups in ([], [[a]], [[a], [a]], [[a, b]], [[b], []], [[a], ["Qatlib/Other.lean"]],
                       [[{"source": a, "type": "True"}], [b]]):
            with self.subTest(groups=groups):
                path.write_text(json.dumps(groups))
                runner = mock.Mock()
                with self.assertRaises(declarations.DeclarationError):
                    fixture.build(runner, batch_size=1, render_batches=path)
                runner.assert_not_called()

    def test_unitary_printing_profiles_only_partition_source_paths(self):
        from qatlib_metadata.render_plan import partition
        paths = [f"Qatlib/Fixture/{name}.lean" for name in "ABCDE"]
        data = {
            "old": dict(module="Qatlib.Prior.Name", next_module="Qatlib.Fixture.A",
                        statement="S ∈ Matrix.unitaryGroup I ℂ"),
            "other": dict(module="Qatlib.Fixture.B", statement="T ∈ 𝐔[I]"),
            "self": dict(module="Qatlib.Fixture.C", statement="R ∈ 𝐔[I]"),
        }
        self.assertEqual(partition(reversed(paths), data, 2), [paths[:1], paths[1:3], paths[3:]])
        self.assertEqual(partition(paths, {}, 10), [paths])
        with self.assertRaisesRegex(ValueError, "missing declaration"):
            partition(paths[1:], data, 2)
        with self.assertRaisesRegex(ValueError, "mixed unitary"):
            partition(paths, dict(data, changed=dict(module="Qatlib.Fixture.A", statement="S ∈ 𝐔[I]")), 2)

    def test_namespace_section_binder_and_source_digest(self):
        fixture = self.fixture()
        module = declarations.ModuleInput("Qatlib/Fixture/A.lean", "Qatlib.Fixture.A")
        elaborated = "∀ {α : Type} (sectionBinder : α), sectionBinder = sectionBinder"

        def runner(command, **kwargs):
            self.assertEqual(command[:2], ["lean", "--run"])
            self.assertEqual(kwargs["env"]["ELAN_TOOLCHAIN"], TOOLCHAIN)
            rows = [declaration_row(module, elaborated_type=elaborated), completion(module)]
            return types.SimpleNamespace(returncode=0, stdout="\n".join(json.dumps(row) for row in rows), stderr="")

        manifest = fixture.build(runner)
        [record] = declarations.load_declarations(self.root / "declarations.jsonl")
        self.assertEqual(record["type"], elaborated)
        self.assertEqual(record["note"], "Fixture declaration documentation.")
        self.assertIn("sectionBinder", record["statement"])
        expected_source = hashlib.sha256((fixture.repo / module.source).read_bytes()).hexdigest()
        self.assertEqual(record["source_sha256"], expected_source)
        expected_statement = hashlib.sha256(record["statement"].encode()).hexdigest()
        self.assertEqual(record["statement_sha256"], expected_statement)
        self.assertEqual(manifest["declarations_sha256"],
                         hashlib.sha256((self.root / "declarations.jsonl").read_bytes()).hexdigest())
        self.assertEqual(manifest["modules"][0]["source_sha256"], expected_source)

    def test_cross_module_rows_are_sorted_and_every_module_completes(self):
        sources = ("Qatlib/Fixture/B.lean", "Qatlib/Fixture/A.lean")
        fixture = self.fixture(sources)
        modules = [declarations.ModuleInput(source, source[:-5].replace("/", ".")) for source in sources]

        def runner(command, **kwargs):
            rows = []
            by_source = {module.source: module for module in modules}
            for source in command[4:]:
                module = by_source[source]
                rows.extend([declaration_row(module, name=module.module.rsplit(".", 1)[-1]), completion(module)])
            return types.SimpleNamespace(returncode=0, stdout="\n".join(json.dumps(row) for row in rows), stderr="")

        manifest = fixture.build(runner, batch_size=1)
        records = declarations.load_declarations(self.root / "declarations.jsonl")
        self.assertEqual([record["file"] for record in records], sorted(sources))
        self.assertEqual(manifest["declaration_count"], 2)

    def test_duplicate_fqn_fails_without_output(self):
        sources = ("Qatlib/Fixture/A.lean", "Qatlib/Fixture/B.lean")
        fixture = self.fixture(sources)

        def runner(command, **kwargs):
            rows = []
            for source in command[4:]:
                module = declarations.ModuleInput(source, source[:-5].replace("/", "."))
                rows.extend([declaration_row(module), completion(module)])
            return types.SimpleNamespace(returncode=0, stdout="\n".join(json.dumps(row) for row in rows), stderr="")

        with self.assertRaisesRegex(declarations.DuplicateDeclarationError, "duplicate declaration FQN"):
            fixture.build(runner)
        self.assertFalse((self.root / "declarations.jsonl").exists())

    def test_missing_artifact_fails_before_lean(self):
        fixture = self.fixture()
        declarations._artifact_path(fixture.artifacts, fixture.sources[0], ".olean.server").unlink()
        runner = mock.Mock()
        with self.assertRaisesRegex(declarations.ArtifactError, ".olean.server"):
            fixture.build(runner)
        runner.assert_not_called()

    def test_missing_module_completion_fails(self):
        fixture = self.fixture()
        module = declarations.ModuleInput(fixture.sources[0], "Qatlib.Fixture.A")
        runner = mock.Mock(return_value=types.SimpleNamespace(
            returncode=0, stdout=json.dumps(declaration_row(module)), stderr=""))
        with self.assertRaisesRegex(declarations.ExportError, "did not complete"):
            fixture.build(runner)

    def test_repeated_build_is_byte_deterministic(self):
        fixture = self.fixture()
        module = declarations.ModuleInput(fixture.sources[0], "Qatlib.Fixture.A")
        runner = mock.Mock(return_value=types.SimpleNamespace(
            returncode=0,
            stdout="\n".join([json.dumps(declaration_row(module)), json.dumps(completion(module))]),
            stderr=""))
        first = fixture.build(runner)
        output = self.root / "declarations.jsonl"
        manifest_path = self.root / "declarations.manifest.json"
        original = output.read_bytes(), manifest_path.read_bytes()
        second = fixture.build(runner)
        self.assertEqual(first, second)
        self.assertEqual((output.read_bytes(), manifest_path.read_bytes()), original)

    def test_incremental_registry_uses_transitive_artifacts_and_exact_trusted_manifest(self):
        sources = [f"Qatlib/Fixture/{name}.lean" for name in "ABC"]
        def snapshot(name, source_list):
            directory = self.root / name
            directory.mkdir()
            fixture = RegistryFixture(directory, source_list)
            (fixture.repo / "lake-manifest.json").write_text("{}")
            for source in source_list:
                fixture_trace = declarations._artifact_path(fixture.artifacts, source, ".trace")
                fixture_trace.write_text(json.dumps({"depHash": f"{ord(Path(source).stem):016x}"}))
            def git(*args):
                return subprocess.check_output(["git","-C",str(fixture.repo),*args],text=True).strip()
            git("init","-q"); git("config","user.name","Fixture");git("config","user.email","fixture@example.org")
            git("add",".");git("commit","-qm",name)
            return fixture, git("rev-parse","HEAD")
        old, old_commit = snapshot("old", sources)
        new, new_commit = snapshot("new", [*sources[:2], "Qatlib/Fixture/D.lean"])
        # B has byte-identical sources and companions, but a changed transitive
        # build identity. C was deleted, D added.
        declarations._artifact_path(new.artifacts, sources[1], ".trace").write_text(
            json.dumps({"depHash":"e"*16}))
        seen = []
        def runner(command, **kwargs):
            rows = []
            for source in command[4:]:
                seen.append(source)
                module = declarations.ModuleInput(source, source[:-5].replace("/", "."))
                rows.extend([declaration_row(module, name=Path(source).stem), completion(module)])
            return types.SimpleNamespace(returncode=0, stdout="\n".join(json.dumps(row) for row in rows), stderr="")
        def build(fixture, commit, **kwargs):
            return declarations.build_declaration_registry(
                fixture.repo, fixture.artifacts, fixture.sources, namespace="Qatlib",
                commit=commit, out=fixture.root / "declarations.jsonl", runner=runner, **kwargs)
        old_manifest = build(old, old_commit)
        old_path = old.root / "declarations.jsonl"
        previous = dict(previous_registry=old_path, previous_snapshot=old.repo,
                        previous_manifest_sha256=declarations._file_sha256(old_path.with_suffix(".manifest.json")))
        seen.clear()
        changed = build(new, new_commit, **previous)
        self.assertEqual(seen, [sources[1], "Qatlib/Fixture/D.lean"])
        self.assertEqual(changed["reused_module_count"], 1)
        self.assertEqual(changed["exported_module_count"], 2)
        incremental_bytes = (new.root / "declarations.jsonl").read_bytes()
        build(new, new_commit)
        self.assertEqual(incremental_bytes, (new.root / "declarations.jsonl").read_bytes())
        with self.assertRaisesRegex(declarations.SnapshotError, "trusted digest"):
            build(new, new_commit, **{**previous,"previous_manifest_sha256":"0"*64})
        # A changed companion forces export even with unchanged source and depHash.
        declarations._artifact_path(new.artifacts, sources[0], ".olean.private").write_bytes(b"changed")
        seen.clear()
        self.assertEqual(build(new,new_commit,**previous)["reused_module_count"], 0)
        self.assertEqual(len(seen), 3)

    def test_non_library_and_test_modules_are_excluded(self):
        fixture = self.fixture(("Qatlib/Fixture/A.lean",))
        included, excluded = declarations._module_inputs([
            "Qatlib/Fixture/A.lean", "Mathlib/Init.lean", "Qatlib/Tests/A.lean",
            "verification/QatlibTests/A.lean"], "Qatlib")
        self.assertEqual([module.source for module in included], ["Qatlib/Fixture/A.lean"])
        self.assertEqual([item["reason"] for item in excluded],
                         ["outside_namespace", "test_module", "test_module"])

    def test_private_or_internal_fqn_is_rejected_at_boundary(self):
        fixture = self.fixture()
        module = declarations.ModuleInput(fixture.sources[0], "Qatlib.Fixture.A")
        row = declaration_row(module)
        row["fqn"] = "Qatlib.Fixture._private.hidden"
        runner = mock.Mock(return_value=types.SimpleNamespace(
            returncode=0, stdout="\n".join([json.dumps(row), json.dumps(completion(module))]), stderr=""))
        with self.assertRaisesRegex(declarations.ExportError, "private/internal"):
            fixture.build(runner)

    def test_malformed_source_digest_is_rejected_when_reading(self):
        fixture = self.fixture()
        module = declarations.ModuleInput(fixture.sources[0], "Qatlib.Fixture.A")
        runner = mock.Mock(return_value=types.SimpleNamespace(
            returncode=0,
            stdout="\n".join([json.dumps(declaration_row(module)), json.dumps(completion(module))]),
            stderr=""))
        fixture.build(runner)
        path = self.root / "declarations.jsonl"
        record = json.loads(path.read_text())
        record["source_sha256"] = "0" * 63
        path.write_text(json.dumps(record) + "\n")
        with self.assertRaisesRegex(declarations.DeclarationError, "source digest"):
            declarations.load_declarations(path)

    def test_exporter_uses_compiled_visibility_ranges_and_imports(self):
        source = declarations.EXPORTER.read_text(encoding="utf-8")
        for expected in ("publicPart.constNames", ".thmInfo thm", "rangedNames.contains thm.name",
                         "isInternalDetail", "isPrivateName", "importModules", "ppExprLegacy",
                         "rangeJson ranges.range", "rangeJson ranges.selectionRange"):
            self.assertIn(expected, source)
        self.assertNotIn("getUsedConstants", source)

    def test_cli_is_a_thin_shared_package_entry(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/v4/build_theorem_index.py"), "--help"],
            text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--module-list", result.stdout)
        self.assertIn("--artifact-dir", result.stdout)


@unittest.skipUnless(os.environ.get("QATLIB_METADATA_RUN_LEAN") == "1",
                     "set QATLIB_METADATA_RUN_LEAN=1 to run the small real Lean fixture")
class ActualLeanFixtureTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("lake") and shutil.which("lean"), "Lean/Lake is not installed")
    def test_delta_reuses_real_unchanged_artifact_and_reexports_changed_statement(self):
        # A two-leaf project with no external dependencies: actually compile,
        # retain the historical source, edit one theorem, and measure reuse
        # against the real Lake depHash and .olean companion bytes.
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            root = parent / "project"
            root.mkdir()
            # This test reads all three .olean parts from the workspace. A warm
            # Lake cache can otherwise satisfy a build using cache paths alone.
            env = {**os.environ, "ELAN_TOOLCHAIN": TOOLCHAIN, "LEAN_NUM_THREADS": "2",
                   "LAKE_RESTORE_ARTIFACTS": "true"}
            def command(*args):
                result = subprocess.run(args, cwd=root, env=env, text=True,
                                        capture_output=True, timeout=90)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout.strip()
            def write(name, content):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            modules = ["Qatlib/Fixture/A.lean", "Qatlib/Fixture/B.lean"]
            write("lean-toolchain", TOOLCHAIN + "\n")
            write("lakefile.toml", 'name = "Qatlib"\ndefaultTargets = ["Qatlib"]\n[[lean_lib]]\nname = "Qatlib"\n')
            write(".gitignore", ".lake/\n")
            write("Qatlib.lean", "module\npublic import Qatlib.Fixture.A\npublic import Qatlib.Fixture.B\n")
            write(modules[0], "module\npublic section\nnamespace Qatlib.Fixture\n"
                  "/-- A real fixture proof. -/\ntheorem alpha : True := trivial\nend Qatlib.Fixture\n")
            write(modules[1], "module\npublic section\nnamespace Qatlib.Fixture\n"
                  "/-- An unchanged proof. -/\ntheorem beta (n : Nat) : n = n := rfl\nend Qatlib.Fixture\n")
            command("lake", "build", "Qatlib")
            command("git", "init", "-q")
            command("git", "config", "user.name", "Fixture")
            command("git", "config", "user.email", "fixture@example.org")
            command("git", "add", ".")
            command("git", "commit", "-qm", "baseline")
            before = command("git", "rev-parse", "HEAD")
            previous = parent / "previous"
            command("git", "worktree", "add", "--detach", str(previous), before)
            artifacts = root / ".lake/build/lib/lean"
            old_path = parent / "old/declarations.jsonl"
            old_path.parent.mkdir()
            baseline = declarations.build_declaration_registry(root, artifacts, modules,
                                          namespace="Qatlib", commit=before, out=old_path)
            self.assertEqual((baseline["exported_module_count"], baseline["reused_module_count"]), (2, 0))
            old_rows = {x["fqn"]: x for x in declarations.load_declarations(old_path)}
            write(modules[0], "module\npublic section\nnamespace Qatlib.Fixture\n"
                  "/-- A changed proof. -/\ntheorem alpha : True ∧ True := ⟨trivial, trivial⟩\n"
                  "end Qatlib.Fixture\n")
            command("git", "add", modules[0])
            command("git", "commit", "-qm", "change one theorem")
            after = command("git", "rev-parse", "HEAD")
            command("lake", "build", "Qatlib")
            new_path = parent / "new/declarations.jsonl"
            new_path.parent.mkdir()
            old_digest = hashlib.sha256(old_path.with_suffix(".manifest.json").read_bytes()).hexdigest()
            delta = declarations.build_declaration_registry(root, artifacts, modules,
                         namespace="Qatlib", commit=after, out=new_path,
                         previous_registry=old_path, previous_snapshot=previous,
                         previous_manifest_sha256=old_digest)
            self.assertEqual((delta["exported_module_count"], delta["reused_module_count"]), (1, 1))
            self.assertEqual(delta["declaration_count"], 2)
            new_rows = {x["fqn"]: x for x in declarations.load_declarations(new_path)}
            self.assertEqual(new_rows["Qatlib.Fixture.beta"], old_rows["Qatlib.Fixture.beta"])
            self.assertNotEqual(new_rows["Qatlib.Fixture.alpha"]["statement_sha256"],
                                old_rows["Qatlib.Fixture.alpha"]["statement_sha256"])
            old_modules = {x["file"]: x for x in baseline["modules"]}
            new_modules = {x["file"]: x for x in delta["modules"]}
            self.assertEqual(old_modules[modules[1]], new_modules[modules[1]])
            self.assertNotEqual(old_modules[modules[0]]["dep_hash"], new_modules[modules[0]]["dep_hash"])

    @unittest.skipUnless(shutil.which("lean"), "Lean is not installed")
    def test_namespace_section_private_and_cross_module_import(self):
        files = {
            "Qatlib/Fixture/A.lean": """module
public section
namespace Qatlib.Fixture
class LocalProof : Prop where
  holds : True
local instance : LocalProof := ⟨trivial⟩
def length : Nat → Nat
  | 0 => 0
  | n + 1 => n
theorem base {α : Type} (x : α) : x = x := rfl
private theorem hidden : True := trivial
end Qatlib.Fixture
""",
            "Qatlib/Fixture/B.lean": """module
public import Qatlib.Fixture.A
public section
namespace Qatlib.Fixture
section
variable {α : Type} (sectionBinder : α)
theorem across : sectionBinder = sectionBinder := base sectionBinder
end
end Qatlib.Fixture
""",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "lean-toolchain").write_text(TOOLCHAIN + "\n")
            env = {**os.environ, "ELAN_TOOLCHAIN": TOOLCHAIN, "LEAN_PATH": str(root)}
            for source, code in files.items():
                path = root / source
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(code)
                result = subprocess.run(
                    ["lean", "-o", str(Path(source).with_suffix(".olean")), source],
                    cwd=root, env=env, text=True, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "add", "lean-toolchain", *files], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "commit", "-qm", "fixed source"], cwd=root, check=True)
            commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
            manifest = declarations.build_declaration_registry(
                root, root, files, namespace="Qatlib", commit=commit,
                out=root / "declarations.jsonl", batch_size=2, timeout=60)
            records = {record["fqn"]: record for record in declarations.load_declarations(root / "declarations.jsonl")}
            self.assertEqual(set(records), {"Qatlib.Fixture.base", "Qatlib.Fixture.across", "Qatlib.Fixture.LocalProof.holds"})
            self.assertIn("sectionBinder", records["Qatlib.Fixture.across"]["type"])
            self.assertEqual(records["Qatlib.Fixture.across"]["module"], "Qatlib.Fixture.B")
            self.assertGreaterEqual(records["Qatlib.Fixture.base"]["range"]["start"]["line"], 3)
            self.assertEqual(manifest["declaration_count"], 3)
            verified = declarations.load_verified_registry(root / "declarations.jsonl", root)
            self.assertEqual(set(verified["declarations"]), set(records))
            (root / "Qatlib/Fixture/A.lean").write_text(files["Qatlib/Fixture/A.lean"] + "\n-- changed")
            with self.assertRaises(declarations.SnapshotError):
                declarations.load_verified_registry(root / "declarations.jsonl", root)


if __name__ == "__main__":
    unittest.main()
