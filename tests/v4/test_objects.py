"""Offline regression tests for the optional compiled-object index."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import tempfile
import unittest

from qatlib_metadata import objects as obj


def position(start, end):
    return {"start": {"line": 1, "column": start}, "end": {"line": 1, "column": end}}


def entry(name="Qatlib.Example.gate"):
    return dict(kind="declaration", declaration_kind="def", fqn=name, module="Qatlib.Example",
                file="Qatlib/Example.lean", range=position(0, 13), selection_range=position(4, 8),
                type="Nat", note="A gate.", fields=[], constructors=[],
                type_refs=["Nat"], value_refs=["Nat.zero"], proof_refs=None)


class Objects(unittest.TestCase):
    def test_selection_filters_deriving_and_local_instances(self):
        row = entry()
        self.assertEqual(obj.object_row(row, ["def gate := 0"])["kind"], "def")
        self.assertIsNone(obj.object_row(row, ["def next := 0"]))
        row["declaration_kind"] = "instance"
        self.assertIsNone(obj.object_row(row, ["local instance : X where"]))
        self.assertTrue(obj.object_row(row, ["deriving Repr"])["generated"])
        row["declaration_kind"] = "theorem"
        self.assertIsNone(obj.object_row(row, ["local instance : P := by trivial"]))

    def test_trailers_missing_rows_and_ownership(self):
        m = dict(module="Qatlib.Example", path="Qatlib/Example.lean")
        trailer = dict(kind="module", module=m["module"], file=m["path"], declarations=1)
        for bad in ([entry()], [entry(), entry(), trailer], [trailer], [trailer, entry()],
                    [dict(entry(), file="Wrong.lean"), trailer], [dict(entry(), type_refs=None), trailer]):
            with self.assertRaises(ValueError):
                list(obj.checked_rows(map(json.dumps, bad), [m]))
        self.assertEqual(list(obj.checked_rows(map(json.dumps, [entry(), trailer]), [m])), [entry()])
        self.assertEqual(list(obj.checked_rows([json.dumps(dict(trailer, declarations=0))], [m])), [])

    def test_verified_cache_reuse_and_invalidation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src = root / "Qatlib/Example.lean"
            src.parent.mkdir()
            src.write_text("def gate := 0\n")
            (root / "lean-toolchain").write_text("leanprover/lean4:v4.35.0\n")
            srcs = dict(module="Qatlib.Example", path="Qatlib/Example.lean",
                        source_sha256=obj.hash_file(src), compiled={})
            for suffix in (".olean", ".olean.server", ".olean.private", ".ir", ".ir.sig"):
                asset = src.with_suffix(suffix)
                asset.write_bytes(suffix.encode())
                srcs["compiled"][suffix] = obj.hash_file(asset)
            trailer = dict(kind="module", module=srcs["module"], file=srcs["path"], declarations=1)
            run = Mock(return_value=SimpleNamespace(stdout=obj.encode(entry())+obj.encode(trailer)))
            def run_export():
                return list(obj.from_artifacts(root, root, [srcs], [], root / "cache", 1, run))
            self.assertEqual(run_export(), [entry()])
            self.assertEqual(run_export(), [entry()])
            self.assertEqual(run.call_count, 1)
            cache, = (root / "cache").glob("*.jsonl")
            cache.write_bytes(b"broken\n")
            self.assertEqual(run_export(), [entry()])
            self.assertEqual(run.call_count, 2)
            src.with_suffix(".olean").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "artifact drift"):
                run_export()
            srcs["compiled"][".olean"] = obj.hash_file(src.with_suffix(".olean"))
            self.assertEqual(run_export(), [entry()])
            self.assertEqual(run.call_count, 3)
            src.write_text("def gate := 1\n")
            with self.assertRaisesRegex(ValueError, "source drift"):
                run_export()
            self.assertEqual(run.call_count, 3)
