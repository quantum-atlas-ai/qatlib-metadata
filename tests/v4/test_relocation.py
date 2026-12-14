import copy
from pathlib import Path
import tempfile
import unittest

from qatlib_metadata.navigation import navigation, source
from qatlib_metadata.relocation import stage, relocate, verify_bindings, read_moves, paper_inventory
from qatlib_metadata.schema import validate_record


class RelocationTest(unittest.TestCase):
    def setUp(self):
        self.old = "Qatlib.Concepts.Gates.Control"
        self.new = "Qatlib.Concepts.Circuit.Gates.Cnot.Control"
        self.fqn = "Qatlib.Concepts.Gates.correct"
        self.moves = {self.old: self.new}
        self.decls = {self.fqn: dict(module=self.old, file=source(self.old), statement="True",
                                     statement_sha256="1"*64, note_source="formal_statement",
                                     note="True", paper_links=[dict(paper_id="P", claims=["c001"])])}
        self.units = {"Gates": dict(id="Gates", title="Gates", level="Foundations", domains=[],
                                    modules=[dict(module=self.old, file=source(self.old))]),
                      "Empty": dict(id="Empty", title="No imports", level="Concepts", domains=[], modules=[])}
        self.domains = {}
        ref = dict(fqn=self.fqn, file=source(self.old))
        self.papers = {"P": dict(coverage_claims={"math": dict(covered_by=[ref], rank="B")},
                                 errata=[dict(lean_evidence=[dict(ref)])], claims=[dict(id="c001")])}
        self.vocab = dict(owners={"Gates":"Circuit.Gates", "Empty":"Circuit.Words"},
                          topics={"Circuit.Gates":dict(neighbor="Circuit.Words"),
                                  "Circuit.Words":dict(neighbor="Circuit.Gates")},
                          capabilities={self.fqn:["Circuit.Words.Cnot.Execution"]})
        stage(self.papers, self.units, self.domains, self.decls, self.moves, self.vocab)

    def check(self):
        return navigation(self.units, self.decls, self.domains["topics"], self.papers)

    def test_paired_and_relocated_preserve_review(self):
        modules, links = self.check()
        self.assertEqual(modules[self.old]["object_path"], "Circuit.Gates.Cnot")
        self.assertEqual(links, self.vocab["capabilities"])
        self.assertFalse(validate_record("unit", self.units["Gates"]))
        changes = relocate(self.papers, self.units, self.moves)
        self.assertEqual(set(changes["units"]), {"Gates"})
        self.assertEqual(self.units["Gates"]["level"], "Foundations")
        math = changes["papers"]["P"]["coverage_claims"]["math"]
        self.assertEqual(math, {"rank":"B", "covered_by":[dict(fqn=self.fqn, file=source(self.new))]})
        self.assertEqual(math["covered_by"], self.papers["P"]["errata"][0]["lean_evidence"])
        moved = copy.deepcopy(self.decls)
        moved[self.fqn].update(module=self.new, file=source(self.new))
        verify_bindings(self.decls, moved, self.moves)
        self.decls = moved
        self.assertEqual(self.check()[1], links)

    def test_invalid_bindings_are_rejected(self):
        for key, val in (("statement", "False"), ("paper_links", []), ("file", "wrong.lean")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                moved = copy.deepcopy(self.decls)
                moved[self.fqn].update(module=self.new, file=source(self.new))
                moved[self.fqn][key] = val
                verify_bindings(self.decls, moved, self.moves)
        with self.assertRaises(ValueError):
            verify_bindings(self.decls, {}, self.moves)

    def test_dangling_capability_and_stale_evidence(self):
        self.papers["P"]["errata"][0]["lean_evidence"][0].pop("next_file")
        with self.assertRaisesRegex(ValueError, "incorrect relocation"):
            self.check()
        self.units["Gates"]["modules"][0]["capabilities"]["unknown"] = ["Circuit.Gates.Cnot.Action"]
        with self.assertRaisesRegex(ValueError, "outside its source"):
            self.check()

    def test_layer_and_collision(self):
        row = self.units["Gates"]["modules"][0]
        row["next_module"] = self.new.replace("Concepts", "Foundations")
        with self.assertRaisesRegex(ValueError, "invalid source"):
            self.check()
        row["next_module"] = self.new
        self.units["Empty"]["modules"].append(dict(row))
        with self.assertRaisesRegex(ValueError, "topic differs"):
            self.check()
        self.units["Empty"]["topic"] = self.units["Gates"]["topic"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.check()

    def test_source_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/"docs").mkdir()
            file = root/"docs/module-moves.tsv"
            line = f"{self.old}\t{self.new}\n"
            file.write_text("old_module\tnew_module\n"+line)
            with self.assertRaisesRegex(ValueError, "inventory"):
                read_moves(root)
            path = root / source(self.new)
            path.parent.mkdir(parents=True)
            path.touch()
            self.assertEqual(read_moves(root), self.moves)
            file.write_text(file.read_text()+line)
            with self.assertRaisesRegex(ValueError, "one-to-one"):
                read_moves(root)

    def test_exclusions_retain_compiled_declarations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            listed = "Qatlib.Papers.Listed.Main"
            deferred = "Qatlib.Papers.Deferred.Main"
            for module in (listed, deferred):
                path = root / source(module)
                path.parent.mkdir(parents=True)
                path.touch()
            index = {"Listed": {"modules": [listed]}}
            declarations = {"Deferred.example": {"module": deferred}}
            self.assertEqual(paper_inventory(index, {"Deferred": "source_unavailable"},
                                             declarations, root), {listed, deferred})
            self.assertNotIn("Deferred", index)
            with self.assertRaisesRegex(ValueError, "paper module inventory"):
                paper_inventory(index, {}, declarations, root)
