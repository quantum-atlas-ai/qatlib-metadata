"""Fail-closed exact reuse. Exercise the real JSONL exporter and reader on a small offline fixture."""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from qatlib_metadata import declarations as d
from qatlib_metadata import exact_reuse as ex
from qatlib_metadata.common import read_json
from test_theorem_index import RegistryFixture, completion, declaration_row


class ExactReuseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        old, new = root / "old", root / "current"
        old.mkdir()
        new.mkdir()
        entries = ["Qatlib/Fixture/A.lean", "Qatlib/Fixture/B.lean"]
        fx = RegistryFixture(old, entries)
        (fx.repo / "lake-manifest.json").write_text("{}")
        (fx.repo / "Qatlib.lean").write_text("import Qatlib.Fixture.A\nimport Qatlib.Fixture.B\n")
        (old / "render-batches.json").write_text(json.dumps([[entries[1], entries[0]]]))
        (old / "modules.txt").write_text("\n".join(entries) + "\n")
        shutil.copyfile(old / "modules.txt", new / "modules.txt")
        shutil.copytree(fx.repo, new / "repo")
        key = root / "trusted.pem"
        key.write_bytes(b"fixture")

        def runner(command, **kwargs):
            out = []
            for path in command[4:]:
                module = d.ModuleInput(path, path[:-5].replace("/", "."))
                out.extend([declaration_row(module, name=Path(path).stem), completion(module)])
            return SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, out)), stderr="")

        evidence = []
        for i, path in enumerate(["Qatlib.lean", *entries], 1):
            compiled = {}
            for suffix in ex.COMPANIONS:
                artifact = d._artifact_path(fx.artifacts, path, suffix)
                artifact.write_text(path + suffix)
                compiled[suffix] = ex.sha(artifact)
            dep = f"{i:016x}"
            d._artifact_path(fx.artifacts, path, ".trace").write_text(json.dumps({"depHash": dep}))
            evidence.append(
                {
                    "module": path[:-5].replace("/", "."),
                    "path": path,
                    "dep_hash": dep,
                    "compiled": compiled,
                    "source_sha256": ex.sha(fx.repo / path),
                }
            )
        m = fx.build(runner, render_batches=old / "render-batches.json")
        self.manifest = m
        self.signed = {
            "source": {
                "lock_sha256": m["lock_sha256"],
                "toolchain": m["toolchain"],
                "driver_sha256": {".github/workflows/build.yml": "a" * 64, "audit": "b" * 64},
            },
            "platform": {"lean_version": "fixture"},
            "module_evidence": evidence,
            "module_evidence_sha256": "c" * 64,
            "outputs_sha256": "d" * 64,
            "audit": {"modules": 3, "declarations": 2, "public": 2, "private": 0},
        }
        self.current = copy.deepcopy(self.signed)
        self.current["source"]["driver_sha256"][".github/workflows/build.yml"] = "e" * 64
        for folder in (old, new):
            (folder / "unsigned-evidence.json").write_text(folder.name)

        def bind(receipt, registry, manifest):
            h = read_json(manifest)
            return {
                "producer": {"run_attempt": "1", "run": "1", "commit": h["commit"]},
                "registry_manifest_sha256": ex.sha(manifest),
                "receipt_sha256": ex.sha(receipt),
                "module_count": len(h["modules"]),
                "declaration_count": h["declaration_count"],
                "declarations_sha256": ex.sha(registry),
            }

        binding = bind(
            old / "unsigned-evidence.json", old / "declarations.jsonl", old / "declarations.manifest.json"
        )
        self.bind = bind
        (old / "registry-binding.json").write_bytes(d._json_bytes(binding) + b"\n")
        self.args = SimpleNamespace(
            repo_root=new / "repo",
            commit="b" * 40,
            artifact_dir=fx.artifacts,
            evidence=new,
            run_id="2",
            run_attempt="1",
            trusted_key=key,
            previous_evidence=old,
            previous_snapshot=fx.repo,
            previous_run_id="1",
            previous_commit="a" * 40,
            previous_manifest_sha256=binding["registry_manifest_sha256"],
            previous_binding_sha256=ex.sha(old / "registry-binding.json"),
        )
        # Mock only external Git and signature boundaries. Neither the data
        # checker nor the physical artifact reads are replaced.
        self.verifier = mock.Mock(
            side_effect=lambda api, repo, folder, *args: (
                self.signed if folder == old else self.current,
                ex.sha(folder / "unsigned-evidence.json"),
            )
        )
        for patch in (
            mock.patch.object(ex, "checked_receipt", self.verifier),
            mock.patch.object(ex, "receipt_api", return_value=SimpleNamespace(bind_registry=bind)),
            mock.patch.object(
                d,
                "_resolve_commit",
                side_effect=lambda repo: (
                    self.args.previous_commit if repo == self.args.previous_snapshot else self.args.commit
                ),
            ),
            mock.patch.object(
                ex.subprocess,
                "check_output",
                side_effect=lambda cmd, **kw: "\n".join(entries) if "ls-files" in cmd else "",
            ),
            mock.patch.object(d, "_run_export", side_effect=AssertionError("Lean export forbidden")),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def rejected(self):
        with self.assertRaises((ValueError, OSError, d.DeclarationError)):
            ex.reuse(self.args)
        for name in ex.OUTPUTS:
            self.assertFalse((self.args.evidence / name).exists())

    def test_whole_inventory_only_and_no_overwrite(self):
        report = ex.reuse(self.args)
        self.assertEqual(self.verifier.call_count, 2)
        self.assertEqual(report["files_checked"], 21)
        new = self.args.evidence
        for file in ("declarations.jsonl", "render-batches.json"):
            self.assertEqual((new / file).read_bytes(), (self.args.previous_evidence / file).read_bytes())
        h = read_json(new / "declarations.manifest.json")
        self.assertEqual(
            h,
            {
                **self.manifest,
                "commit": self.args.commit,
                "exported_module_count": 0,
                "reused_module_count": 2,
                "exact_reuse_sha256": ex.digest_bytes(
                    ex.canonical_json({k: v for k, v in report.items() if k != "current_binding"})
                ),
            },
        )
        self.assertFalse((new / "registry-binding.json").exists())
        with self.assertRaisesRegex(ValueError, "already exists"):
            ex.reuse(self.args)

    def test_both_independent_digests_required(self):
        for field in ("previous_binding_sha256", "previous_manifest_sha256"):
            with self.subTest(field=field), mock.patch.object(self.args, field, "0" * 64):
                self.rejected()

    def test_signature_failure_stops_before_reuse(self):
        self.verifier.side_effect = ValueError("invalid signature")
        self.rejected()

    def test_rendering_context_is_order_sensitive_and_complete(self):
        old = self.args.previous_evidence
        plan = old / "render-batches.json"
        for rows in (
            [["Qatlib/Fixture/A.lean", "Qatlib/Fixture/B.lean"]],
            [["Qatlib/Fixture/B.lean"], ["Qatlib/Fixture/A.lean"]],
            [["Qatlib/Fixture/A.lean"]],
            [["Qatlib/Fixture/A.lean"]] * 2,
        ):
            plan.write_text(json.dumps(rows))
            self.rejected()
        plan.unlink()
        self.rejected()

    def test_each_real_layer_and_trace_including_the_aggregate(self):
        for name in ("Qatlib", "Qatlib/Fixture/A", "Qatlib/Fixture/B"):
            for suffix in (*ex.COMPANIONS, ".trace"):
                file = self.args.artifact_dir / (name + suffix)
                blob = file.read_bytes()
                with self.subTest(name=name, suffix=suffix):
                    file.write_bytes(b"{}")
                    try:
                        self.rejected()
                    finally:
                        file.write_bytes(blob)

    def test_changed_source_or_incomplete_module_selection(self):
        file = self.args.repo_root / "Qatlib/Fixture/A.lean"
        file.write_bytes(b"changed")
        self.rejected()
        shutil.copyfile(self.args.previous_snapshot / "Qatlib/Fixture/A.lean", file)
        (self.args.evidence / "modules.txt").write_text("Qatlib/Fixture/A.lean\n")
        self.rejected()

    def test_signed_companion_dependency_or_driver_drift(self):
        for key in ("source_sha256", "dep_hash", "module", "path"):
            with self.subTest(key=key), mock.patch.dict(self.current["module_evidence"][1], {key: "other"}):
                self.rejected()
        for obj, key in (
            (self.current["source"], "toolchain"),
            (self.current["source"], "lock_sha256"),
            (self.current, "platform"),
            (self.current["source"]["driver_sha256"], "audit"),
            (self.current, "outputs_sha256"),
            (self.current["audit"], "private"),
        ):
            with self.subTest(key=key), mock.patch.dict(obj, {key: "other"}):
                self.rejected()

    def test_stale_driver_exporter_or_partial_base(self):
        for field in (
            "driver_sha256",
            "exporter_sha256",
            "exported_module_count",
            "reused_module_count",
            "render_batch_count",
            "module_list_sha256",
            "render_batches_sha256",
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                ex.checked_plan(
                    self.args.previous_evidence,
                    self.args.evidence,
                    {**self.manifest, field: "invalid"},
                    self.signed,
                )
        target = self.args.previous_evidence / "declarations.jsonl"
        target.write_bytes(target.read_bytes().splitlines()[0] + b"\n")
        self.rejected()

    def advance(self):
        """Keep only the immediately preceding registry. Older rows are retired."""
        result = ex.reuse(self.args)
        old, current = self.args.previous_evidence, self.args.evidence
        previous = read_json(current / "declarations.manifest.json")
        binding = self.bind(
            current / "unsigned-evidence.json",
            current / "declarations.jsonl",
            current / "declarations.manifest.json",
        )
        self.assertEqual(binding, result["current_binding"])
        (current / "registry-binding.json").write_bytes(d._json_bytes(binding) + b"\n")
        new_run = str(int(self.args.run_id) + 1)
        future = current.parent / ("current-" + new_run)
        future.mkdir()
        shutil.copytree(current / "repo", future / "repo")
        shutil.copyfile(current / "modules.txt", future / "modules.txt")
        (future / "unsigned-evidence.json").write_text(future.name)
        (old / "declarations.jsonl").rename(old / "retired.jsonl")
        (old / "declarations.manifest.json").rename(old / "retired.manifest.json")
        self.args.previous_evidence = current
        self.args.previous_snapshot = current / "repo"
        self.args.previous_commit = previous["commit"]
        self.args.previous_run_id = self.args.run_id
        self.args.previous_manifest_sha256 = binding["registry_manifest_sha256"]
        self.args.previous_binding_sha256 = ex.sha(current / "registry-binding.json")
        self.args.evidence = future
        self.args.repo_root = future / "repo"
        self.args.commit = chr(96 + int(new_run)) * 40
        self.args.run_id = new_run
        return result

    def test_chain_of_whole_registries_needs_only_immediate_predecessor(self):
        payload = (self.args.previous_evidence / "declarations.jsonl").read_bytes()
        record = self.advance()
        self.assertIsNone(record["previous_exact_reuse_sha256"])
        for _ in range(3):
            digest = read_json(self.args.previous_evidence / "declarations.manifest.json")[
                "exact_reuse_sha256"
            ]
            record = self.advance()
            self.assertEqual(record["previous_exact_reuse_sha256"], digest)
            self.assertNotIn("previous_exact_reuse", record)
            self.assertEqual((self.args.previous_evidence / "declarations.jsonl").read_bytes(), payload)
            self.assertNotIn("modules", record["previous_binding"])

    def test_missing_edited_or_swapped_reuse_record(self):
        self.advance()
        first = self.args.previous_evidence / "exact-reuse.json"
        self.advance()
        marker = self.args.previous_evidence / "exact-reuse.json"
        original = marker.read_bytes()
        for field in (
            "previous_exact_reuse_sha256",
            "render_batches_sha256",
            "render_batch_count",
            "previous_binding_sha256",
            "render_plan_file_sha256",
            "current_binding",
            "files_checked",
        ):
            entry = json.loads(original)
            entry[field] = "other"
            marker.write_bytes(ex.canonical_json(entry))
            self.rejected()
        marker.write_bytes(first.read_bytes())
        self.rejected()
        marker.unlink()
        self.rejected()

    def test_mixed_or_unanchored_even_with_freshly_computed_native_binding(self):
        self.advance()
        previous = self.args.previous_evidence
        file = previous / "declarations.manifest.json"
        original = read_json(file)
        for count, other in ((1, 1), (2, 0), (0, 2)):
            bad = {**original, "exported_module_count": count, "reused_module_count": other}
            if count == 0:
                bad.pop("exact_reuse_sha256")
            file.write_bytes(ex.canonical_json(bad))
            proof = self.bind(previous / "unsigned-evidence.json", previous / "declarations.jsonl", file)
            (previous / "registry-binding.json").write_bytes(d._json_bytes(proof) + b"\n")
            self.args.previous_manifest_sha256 = ex.sha(file)
            self.args.previous_binding_sha256 = ex.sha(previous / "registry-binding.json")
            self.rejected()

    def test_chain_still_rereads_every_compiled_input(self):
        self.advance()
        (self.args.artifact_dir / "Qatlib/Fixture/A.olean.server").write_bytes(b"stale")
        self.rejected()
