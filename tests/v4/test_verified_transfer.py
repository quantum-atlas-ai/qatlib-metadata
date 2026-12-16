"""An ownership change is a content-checked transfer, including the interfaces left behind."""
import copy
from types import SimpleNamespace
import unittest

from qatlib_metadata.common import digest_json
from qatlib_metadata.verified_transfer import check_bridges, check_record, check_subset, project


class VerifiedTransfer(unittest.TestCase):
    def setUp(self):
        self.module = "Qatlib.Papers.Model01.MainResult"
        self.name = "Qatlib.Papers.Model01.bound"
        self.decls = {self.name: dict(module=self.module, file="MainResult.lean", statement_sha256="a"*64)}
        self.pin = dict(repository="quantum-atlas-ai/QatlibQuantumDynamics", paper="Model02",
                        retained_modules={self.module: digest_json({self.name: "a"*64})})
        self.pins = {"Model01": self.pin}
        self.manifest = {"domain_transfers": self.pins}

    def test_ownership_is_statement_scoped(self):
        self.assertEqual(check_bridges(self.manifest, {}, self.decls), {self.module})
        for bad in ({}, {self.name: dict(self.decls[self.name], statement_sha256="b"*64)},
                    {**self.decls, "extra": self.decls[self.name]},
                    {**self.decls, "fork": dict(self.decls[self.name], module=self.module+".Other")}):
            with self.assertRaises(ValueError):
                check_bridges(self.manifest, {}, bad)
        with self.assertRaises(ValueError):
            check_bridges(self.manifest, {"Model01": {}}, self.decls)
        self.pins["Other"] = self.pin
        with self.assertRaises(ValueError):
            check_bridges(self.manifest, {}, self.decls)

    def test_only_citations_move(self):
        rel = {"target": "Model01", "note": "p. 12", "kind": "cites"}
        original = {"Model01": {}, "Other": {"relations": [rel], "claims": [1]}}
        result = project(original, self.pins)
        self.assertEqual(list(result), ["Other"])
        self.assertEqual(result["Other"]["claims"], [1])
        self.assertEqual(result["Other"]["relations"][0]["target"], "external:"+self.pin["repository"]+"/Model02")
        self.assertEqual(rel["target"], "Model01")
        rel["kind"] = "extends"
        with self.assertRaises(ValueError):
            project(original, self.pins)

    def test_only_exact_subsets(self):
        new = SimpleNamespace(toolchain="Lean", dependency_digest="fixed", module_identities={self.module: "x"},
                              registry={"declarations": self.decls})
        old = copy.deepcopy(new)
        old.module_identities["Removed"] = "y"
        check_subset(old, new)
        for field, val in (("dependency_digest", "wrong"), ("toolchain", "wrong"),
                           ("registry", {"declarations": {}}), ("module_identities", {self.module: "y"})):
            bad = copy.deepcopy(new)
            setattr(bad, field, val)
            with self.assertRaises(ValueError):
                check_subset(old, bad)

    def test_reject_lost_claim_finding_and_statement(self):
        paper = dict(id="Model01", source={"sha256": "v"}, claims=[dict(id="c001")],
                     errata=[dict(id="e001")], supplemental_results=[], theorem_bindings=[dict(fqn=self.name)])
        target = dict(paper, id="Model02")
        row = dict(paper="Model02", source_sha256="v", target_source_sha256="v",
                   claims={"c001":"c001"}, errata={"e001":"e001"}, supplemental_results={},
                   theorems={self.name:self.name}, source_statement_sha256={self.name:"a"*64},
                   source_fqn_modules={self.name:self.module}, external_fqns={}, target_statement_sha256={self.name:"a"*64})
        reader = dict(theorems=[dict(fqn=self.name, statement_sha256="a"*64)])
        check_record(paper, target, row, reader, self.decls)
        for key in ("claims", "errata", "theorems"):
            with self.assertRaises(ValueError):
                check_record(paper, target, {**row, key:{}}, reader, self.decls)
        with self.assertRaises(ValueError):
            check_record(paper, target, row, {"theorems":[]}, self.decls)
