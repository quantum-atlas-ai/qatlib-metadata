"""Negative cases for the optional exact module relocation check."""

from __future__ import annotations

import copy
import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from qatlib_metadata import transition
from qatlib_metadata import verified_relocation as vr
from qatlib_metadata.common import digest_json
from qatlib_metadata.navigation import source


class VerifiedRelocationTest(unittest.TestCase):
    before = "Qatlib.Concepts.Gates.Cnot"
    after = "Qatlib.Concepts.Circuit.Gates.Cnot.Execution"
    fqn = "Qatlib.Concepts.Gates.cnot_execution"

    def setUp(self):
        self.moves = {self.before: self.after}

    def test_only_the_staged_candidate_acquires_new_schemas(self):
        with TemporaryDirectory() as tmp:
            old, installed = Path(tmp) / "old", Path(tmp) / "installed"
            for d, value in ((old, b"old"), (installed, b"new")):
                d.mkdir()
                (d / "unit.schema.json").write_bytes(value)
            evidence = {"base": vr.schema_inventory(old), "candidate": vr.schema_inventory(installed)}
            with mock.patch.object(vr, "schema_directory", return_value=installed):
                with self.assertRaisesRegex(ValueError, "tool schema mismatch"):
                    vr.stage_schemas(old, {**evidence, "candidate": evidence["base"]})
                vr.stage_schemas(old, evidence)
                self.assertEqual(vr.schema_inventory(old), evidence["candidate"])
                with self.assertRaisesRegex(ValueError, "base schemas changed"):
                    vr.stage_schemas(old, evidence)
                (old / "untracked").write_bytes(b"surprise")
                with self.assertRaises(ValueError):
                    vr.schema_inventory(old)

    def test_only_import_targets_can_change(self):
        prefix = "/- import Qatlib.Concepts.Gates.Cnot /- nested -/ -/\nmodule\n"
        imports = "public import Mathlib.A\nimport all " + self.before + "\n"
        body = (
            "-- import "
            + self.before
            + "\nexample : True := trivial\n"
            + 'def text := "import '
            + self.before
            + '"\n'
        )
        left = (prefix + imports + body).encode()
        right = vr.map_header(left, self.moves)
        self.assertEqual(right, (prefix + imports.replace(self.before, self.after) + body).encode())
        self.assertNotEqual(right, left.replace(self.before.encode(), self.after.encode()))
        self.assertIn(b"import all " + self.after.encode(), right)
        self.assertEqual(
            vr.map_header(b"module\nimport Qatlib.Concepts.Gates.CnotExtra", self.moves),
            b"module\nimport Qatlib.Concepts.Gates.CnotExtra",
        )

    def test_sorted_complete_aggregate(self):
        body = b"module\npublic import Qatlib.A\npublic import Qatlib.B\n"
        vr._aggregate(body, {"Qatlib.A", "Qatlib.B"})
        for bad in (body[:-1], body.replace(b"Qatlib.A", b"Qatlib.B"), body + b"public import Qatlib.B\n"):
            with self.assertRaises(ValueError):
                vr._aggregate(bad, {"Qatlib.A", "Qatlib.B"})

    def test_only_package_version_and_standalone_client_may_be_added(self):
        original = b'name = "Qatlib"\n[leanOptions]\nautoImplicit=false\nwarningAsError=true\n'
        client = b'[[lean_exe]]\nname="cache"\nsrcDir="scripts"\nroot="QatlibCache"\n'
        candidate = b'version="1.2.3"\n' + original + client
        vr._config(original, candidate)
        for bad in (
            candidate + client,
            candidate + b'moreLeanArgs=["-DwarningAsError=false"]\n',
            candidate.replace(b"false", b"true"),
            candidate.replace(b"true", b"1"),
            candidate.replace(b"QatlibCache", b"Qatlib"),
            candidate.replace(b"1.2.3", b"v4"),
        ):
            with self.assertRaises(ValueError):
                vr._config(original, bad)

    def test_an_equal_statement_does_not_allow_a_changed_type_or_note(self):
        before = {
            "module": self.before,
            "file": source(self.before),
            "type": "True",
            "statement": "same",
            "note": "old",
        }
        after = {**before, "module": self.after, "file": source(self.after)}
        old = SimpleNamespace(registry={"declarations": {self.fqn: before}})
        new = SimpleNamespace(registry={"declarations": {self.fqn: after}})
        vr._registries(old, new, self.moves)
        for key in (
            "note",
            "type",
            "statement",
            "statement_sha256",
            "module",
            "file",
            "range",
            "selection_range",
            "unknown",
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                drift = SimpleNamespace(registry={"declarations": {self.fqn: {**after, key: "drift"}}})
                vr._registries(old, drift, self.moves)

    def test_evidence_paths_only(self):
        file = source(self.before)
        item = {"fqn": self.fqn, "file": file, "note": "See " + file}
        old = SimpleNamespace(registry={"declarations": {self.fqn: {"file": file}}})
        record = {
            "coverage_claims": {"math": {"rank": "C", "covered_by": [item]}},
            "errata": [],
            "coverage_review": {"library_commit": "abc"},
            "summary": "See " + file,
        }
        projected = vr.relocate_papers({"P": record}, old, self.moves)["P"]
        ref = projected["coverage_claims"]["math"]["covered_by"][0]
        self.assertEqual(ref["file"], source(self.after))
        self.assertEqual(ref["note"], "See " + source(self.after))
        self.assertEqual(projected["summary"], record["summary"])
        self.assertEqual(projected["coverage_review"], record["coverage_review"])
        self.assertEqual(item["file"], file)
        old.registry["declarations"][self.fqn]["file"] = "other.lean"
        with self.assertRaises(ValueError):
            vr.relocate_papers({"P": record}, old, self.moves)

    def test_revision_specific_links_and_non_tokens_remain_byte_identical(self):
        file = source(self.before)
        moved = source(self.after)
        pinned = "https://example.org/lib/blob/" + "1" * 40 + "/" + file + "#L4-L12"
        quoted = "Old [statement](" + pinned + "). Local " + file + ":4-12"
        self.assertEqual(
            vr.relocate_note(quoted, {file: moved}),
            "Old [statement](" + pinned + "). Local " + moved + ":4-12",
        )
        for token in ("prefix" + file, file + "er", "subdir/" + file):
            self.assertEqual(vr.relocate_note(token, {file: moved}), token)

    def test_inventory_includes_each_original_module_once(self):
        old = {"u": {"modules": [{"module": self.before, "file": source(self.before)}]}}
        current = {
            "u": {"topic": "Circuit.Gates", "modules": [{"module": self.after, "file": source(self.after)}]}
        }
        changes = {
            "domains": {
                "topics": {
                    "Circuit.Gates": {"neighbor": "Circuit.Logic"},
                    "Circuit.Logic": {"neighbor": "Circuit.Gates"},
                }
            }
        }
        store = mock.Mock()
        store.domains.return_value = {}
        new = SimpleNamespace(registry={"declarations": {}})
        vr._catalogue(store, old, current, changes, self.moves, new)
        with self.assertRaisesRegex(ValueError, "unit coverage"):
            vr._catalogue(store, old, current, changes, {**self.moves, "extra": "next"}, new)
        old["u"]["modules"][0]["file"] = "bogus.lean"
        with self.assertRaisesRegex(ValueError, "unexpected baseline"):
            vr._catalogue(store, old, current, changes, self.moves, new)

    def test_mismatches_and_missing_compiler_evidence(self):
        row = {k: 0 for k in vr.COUNTS}
        row.update(
            old=self.before,
            new=self.after,
            constants=3,
            private=1,
            public=2,
            definitions=1,
            theorem=2,
            mismatches=[],
            extensions=None,
            codegen=[[0, [1, 2]]],
        )
        batch = [(self.before, self.after)]
        self.assertEqual(vr._parse_comparison(json.dumps(row), batch), [row])
        for bad in (
            dict(row, constants=True),
            dict(row, mismatches=["type"]),
            dict(row, new="other"),
            dict(row, public=-1),
            dict(row, constants=4),
            dict(row, theorem=0),
            dict(row, unhandled=True),
            dict(row, codegen=[[1, [2, 2]], [1, [2, 3]]]),
            dict(row, codegen=[[4, [1, 2]]]),
        ):
            with self.assertRaises(ValueError):
                vr._parse_comparison(json.dumps(bad), batch)
        for size in (0, 2):
            with self.assertRaises(ValueError):
                vr._parse_comparison((json.dumps(row) + "\n") * size, batch)

    def test_only_reviewed_and_fully_matching_transcripts_can_be_replayed(self):
        row = {k: 0 for k in vr.COUNTS}
        row.update(
            old=self.before,
            new=self.after,
            constants=1,
            public=1,
            theorem=1,
            mismatches=[],
            extensions=None,
            codegen=[[0, [4, 3]]],
        )
        modules = [
            {
                "module": self.before,
                "declaration_count": 1,
                "source_sha256": "a" * 64,
                "artifacts": {k: "b" * 64 for k in vr.PARTS},
            }
        ]
        inputs = {
            "comparator_sha256": "c" * 64,
            "batch_size": vr.BATCH_SIZE,
            "command": vr.COMMAND,
            "old": {"modules": modules, "toolchain": "lean"},
            "candidate": {"modules": [{**modules[0], "module": self.after}], "toolchain": "lean"},
        }
        batch = {"old": [self.before], "stdout": json.dumps(row) + "\n"}
        record = {"format": vr.FORMAT, "machine_sha256": "d" * 64, "inputs": inputs, "batches": [batch]}
        expected = vr._summary([row], inputs)
        self.assertEqual(vr._transcript(record, inputs, self.moves), expected)
        self.assertEqual(expected["codegen"], {self.before: [[0, [4, 3]]]})
        with TemporaryDirectory() as d:
            target = Path(d) / "comparison.json"
            target.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unapproved"):
                vr._replay(str(target), inputs, self.moves)
            digest = sha256(target.read_bytes()).hexdigest()
            with mock.patch.object(vr, "RECORDED_COMPARISONS", frozenset([digest])):
                self.assertEqual(vr._replay(str(target), inputs, self.moves), expected)
                for level in vr.PARTS:
                    changed = copy.deepcopy(inputs)
                    changed["candidate"]["modules"][0]["artifacts"][level] = "f" * 64
                    with self.assertRaisesRegex(ValueError, "changed comparison inputs"):
                        vr._replay(str(target), changed, self.moves)
                for k in ("command", "comparator_sha256", "batch_size"):
                    with self.assertRaisesRegex(ValueError, "changed comparison inputs"):
                        vr._replay(str(target), {**inputs, k: "different"}, self.moves)
                target.write_bytes(target.read_bytes() + b"\n")
                with self.assertRaisesRegex(ValueError, "unapproved"):
                    vr._replay(str(target), inputs, self.moves)
        for bad in (
            {**record, "format": "unknown"},
            {**record, "batches": []},
            {**record, "batches": [batch, batch]},
            {**record, "batches": [{**batch, "old": ["missing"]}]},
            {**record, "batches": [{**batch, "stdout": ""}]},
            {**record, "batches": [{**batch, "stdout": json.dumps({**row, "mismatches": ["type"]})}]},
            {**record, "batches": [{**batch, "stdout": json.dumps(row)[:-1] + ',"mismatches":[]}'}]},
            {**record, "batches": [{**batch, "stdout": json.dumps({**row, "extensions": [1]})}]},
            {**record, "machine_sha256": "not a digest"},
        ):
            with self.assertRaises(ValueError):
                vr._transcript(bad, inputs, self.moves)

    def test_three_artifact_layers_are_required(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            record = {"file": "Qatlib/Test.lean", "artifacts": {}}
            (root / "Qatlib").mkdir()
            for suffix in vr.PARTS:
                blob = suffix.encode()
                (root / ("Qatlib/Test" + suffix)).write_bytes(blob)
                record["artifacts"][suffix] = sha256(blob).hexdigest()
            vr._files(root, record)
            for file in vr._files(root, record):
                with self.subTest(suffix=file.name), self.assertRaises(ValueError):
                    blob = file.read_bytes()
                    file.write_bytes(blob + b"x")
                    try:
                        vr._files(root, record)
                    finally:
                        file.write_bytes(blob)

    def test_legacy_and_unpinned_input_never_opt_in(self):
        store = mock.Mock()
        store.manifest.return_value = {"libraries": [{"namespace": "Qatlib", "commit": "a"}]}
        with mock.patch.object(transition, "read_records", return_value=({}, {})):
            for opts in ({}, {"version": transition.LEGACY_VERSION, "base_tag": "v1.0.0"}):
                with self.assertRaisesRegex(ValueError, "formal v2"):
                    transition.build_plan(
                        store, SimpleNamespace(commit="a"), None, {}, {}, relocation={}, **opts
                    )

    def test_verified_projection_distinguishes_changed_grades_and_shared_impact(self):
        # Exercise discovery with a tiny mocked verifier. Production callers can
        # only supply artifact directories or an approved literal transcript.
        store = mock.Mock()
        store.manifest.return_value = {"libraries": [{"namespace": "Qatlib", "commit": "a"}]}
        store.theorems_index.return_value = {}
        store.digest.return_value = "stable"
        store.domains.return_value = {}
        old = transition.Snapshot(
            "a", "A", "lean", {"declarations": {}}, {self.before: "a"}, {self.before: "a"}, "x", "y"
        )
        new = transition.Snapshot(
            "b", "B", "lean", {"declarations": {}}, {self.after: "b"}, {self.after: "b"}, "x", "y"
        )
        paper = {
            "coverage_claims": {"math": {"rank": "C", "covered_by": [{"file": source(self.before)}]}},
            "coverage_review": {"status": "reviewed", "library_commit": "a"},
            "errata": [],
            "id": "P",
        }
        original = {"P": paper}
        projection = copy.deepcopy(original)
        projection["P"]["coverage_claims"]["math"]["covered_by"][0]["file"] = source(self.after)
        decisions = {
            m: {"papers": [], "reason": "checked move"} for m in self.moves.keys() | self.moves.values()
        }
        opts = {"base_tag": "v4.0.5", "relocation": {"old_artifacts": "/old", "candidate_artifacts": "/new"}}
        with (
            mock.patch.object(transition, "read_records", return_value=(original, {})),
            mock.patch.object(transition, "formal_base_identity", return_value={"tag": "v4.0.5"}),
            mock.patch.object(
                transition, "_curated_artifacts", return_value={"theorem_notes": {}, "references": ""}
            ),
            mock.patch.object(vr, "verify", return_value=(projection, {"modules": 1})),
        ):
            proposal = {"papers": copy.deepcopy(projection)}
            plan = transition.build_plan(store, old, new, proposal, decisions, **opts)
            self.assertFalse(plan["affected"])
            self.assertFalse(plan["reused"])
            self.assertEqual(plan["relocated"]["P"]["after"], digest_json(projection["P"]))
            output, receipt = transition.check_transition(
                store,
                old,
                new,
                proposal,
                decisions,
                plan,
                {},
                source_artifacts={},
                relocation=opts["relocation"],
            )
            self.assertEqual(output["papers"]["P"]["coverage_review"]["library_commit"], "a")
            self.assertEqual(receipt["relocated"], plan["relocated"])
            with self.assertRaisesRegex(ValueError, "stale"):
                transition.check_transition(
                    store, old, new, proposal, decisions, plan, {}, source_artifacts={}
                )
            changed = copy.deepcopy(proposal)
            changed["papers"]["P"]["coverage_claims"]["math"]["rank"] = "B"
            result = transition.build_plan(store, old, new, changed, decisions, **opts)
            self.assertEqual(result["affected"], {"P": ["coverage_change"]})
            with self.assertRaisesRegex(ValueError, "affected and reviewed"):
                transition.check_transition(
                    store,
                    old,
                    new,
                    changed,
                    decisions,
                    result,
                    {},
                    source_artifacts={},
                    relocation=opts["relocation"],
                )
            explicit = copy.deepcopy(decisions)
            explicit[self.before]["papers"] = ["P"]
            result = transition.build_plan(store, old, new, proposal, explicit, **opts)
            self.assertEqual(result["affected"], {"P": ["shared_semantic_impact:" + self.before]})
            with self.assertRaisesRegex(ValueError, "mapping incomplete"):
                transition.build_plan(store, old, new, proposal, {self.before: explicit[self.before]}, **opts)
