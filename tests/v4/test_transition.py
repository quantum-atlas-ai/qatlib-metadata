"""Negative release-transition cases against the complete v4 design fixture."""
import copy
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))
from qatlib_metadata.common import atomic_write, digest_bytes, digest_json
from qatlib_metadata.indexes import write_indexes
from qatlib_metadata.proposal import apply_proposal, make_proposal, _apply_transition_proposal
from qatlib_metadata.store import MetadataStore
from qatlib_metadata.transition import (
    Snapshot, build_plan, check_transition, recompute_release_receipt,
    _module_fingerprints, _without_comments, IMPORT, main, verify_live_public_head, LEGACY_VERSION,
)


class TransitionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "old"
        self.root.mkdir()
        shutil.copytree(ROOT / "tests/v4/fixtures/metadata", self.root / "metadata")
        self.store = MetadataStore.open(self.root)
        for uid in self.store.units_index():
            u = self.store.unit(uid)
            u["relations"] = []
            atomic_write(self.root / "metadata/units" / u["level"] / (uid + ".json"), u)
        self.pid = "QuantumSearch05"
        self.registry = {"declarations": self.store.theorems_index(),
                         "modules": sorted({m for row in self.store.papers_index().values()
                                            for m in row["modules"]})}
        self.registry["modules"] += sorted({x["module"] for x in self.registry["declarations"].values()} - set(self.registry["modules"]))
        write_indexes(self.root, self.registry)
        self.fqn = self.store.paper(self.pid)["theorem_bindings"][0]["fqn"]
        self.mod = self.registry["declarations"][self.fqn]["module"]
        self.module_ids = {m: digest_json(m) for m in self.registry["modules"]}
        self.old = self.snap(self.store.manifest()["libraries"][0]["commit"], self.registry,
                             self.module_ids, self.module_ids, "a" * 40)
        self.new = self.snap("b" * 40, self.registry, self.module_ids, self.module_ids, "b" * 40)

    def snap(self, commit, registry, ids, direct, tree):
        return Snapshot(commit, tree, "lean", registry, ids, direct, "e"*64, digest_json(registry))

    def paper(self):
        paper = self.store.paper(self.pid)
        paper["coverage_review"]["library_commit"] = self.new.commit
        return paper

    def reviews(self, plan, paper):
        return {self.pid: {"plan_sha256": digest_json(plan),
                           "source_sha256": paper["source"]["sha256"],
                           "dimensions": {d: {"reason": "Rechecked the original statement and actual type.",
                                              "source_location": "Section 2",
                                              "assessment_sha256": digest_json(row)}
                                          for d, row in paper["coverage_claims"].items()}}}

    def changed(self):
        reg = copy.deepcopy(self.registry)
        fqn = self.fqn + "_new"
        row = copy.deepcopy(reg["declarations"][self.fqn])
        row["statement"] = "theorem " + fqn + " : True"
        row["statement_sha256"] = digest_bytes(row["statement"].encode())
        reg["declarations"][fqn] = row
        ids = {**self.module_ids, self.mod: "f"*64}
        self.new = self.snap("b"*40, reg, ids, ids, "b"*40)
        p = self.paper()
        p["theorem_bindings"].append({"fqn": fqn, "claims": ["c001"]})
        return {"papers": {self.pid: p}}

    def test_new_declaration_requires_review_even_when_grade_unchanged(self):
        changes = self.changed()
        plan = build_plan(self.store, self.old, self.new, changes, {})
        self.assertEqual(set(plan["affected"]), {self.pid})
        with self.assertRaisesRegex(ValueError, "affected and reviewed"):
            check_transition(self.store, self.old, self.new, changes, {}, plan, {})
        reviews = self.reviews(plan, changes["papers"][self.pid])
        output, receipt = check_transition(self.store, self.old, self.new, changes, {}, plan, reviews)
        self.assertEqual(set(receipt["reviews"]), {self.pid})
        self.assertEqual(output["papers"][self.pid]["coverage_claims"], self.store.paper(self.pid)["coverage_claims"])

    def test_unaffected_reused_and_final_relocation(self):
        plan = build_plan(self.store, self.old, self.new, {}, {})
        self.assertEqual(plan["affected"], {})
        self.assertEqual(plan["reused"], [self.pid])
        final = self.snap("c"*40, self.registry, self.module_ids, self.module_ids, self.new.tree)
        output, receipt = check_transition(self.store, self.old, self.new, {}, {}, plan, {}, final)
        self.assertEqual(output["papers"][self.pid], self.store.paper(self.pid))
        self.assertEqual(output["manifest"]["coverage_review_bases"], [self.old.commit])
        target = Path(self.tmp.name) / "candidate"
        shutil.copytree(self.root, target)
        paper_file=target/"metadata"/"papers"/(self.pid+".json")
        preserved=paper_file.read_bytes()
        _apply_transition_proposal(target, output, receipt, final, expected_base=plan["base_digest"], receipt_path=Path(self.tmp.name)/"receipt.json")
        self.assertEqual(paper_file.read_bytes(), preserved)
        recompute_release_receipt(self.store, MetadataStore.open(target), self.old, self.new, final, receipt)
        with self.assertRaisesRegex(ValueError, "identity differ"):
            check_transition(self.store, self.old, self.new, {}, {}, plan, {},
                             self.snap("c"*40, self.registry, self.module_ids, self.module_ids, "d"*40))

    def test_two_releases_keep_last_actual_review_and_exact_paper_bytes(self):
        plan = build_plan(self.store, self.old, self.new, {}, {})
        output, receipt = check_transition(self.store, self.old, self.new, {}, {}, plan, {})
        target = Path(self.tmp.name) / "released"
        shutil.copytree(self.root, target)
        paperfile=target/"metadata"/"papers"/(self.pid+".json")
        # Noncanonical formatting is part of the prior data bytes.
        original=paperfile.read_bytes()
        _apply_transition_proposal(target, output, receipt, self.new,
                                   expected_base=plan["base_digest"], receipt_path=Path(self.tmp.name)/"first.json")
        self.assertEqual(paperfile.read_bytes(),original)
        base=MetadataStore.open(target)
        next_snapshot=self.snap("d"*40,self.registry,self.module_ids,self.module_ids,"d"*40)
        next_plan=build_plan(base,self.new,next_snapshot,{}, {})
        next_output,next_receipt=check_transition(base,self.new,next_snapshot,{}, {},next_plan,{})
        self.assertEqual(next_output["papers"][self.pid]["coverage_review"]["library_commit"],self.old.commit)
        self.assertEqual(next_output["manifest"]["coverage_review_bases"],[self.old.commit])
        _apply_transition_proposal(target,next_output,next_receipt,next_snapshot,
                                   expected_base=next_plan["base_digest"],receipt_path=Path(self.tmp.name)/"second.json")
        self.assertEqual(paperfile.read_bytes(),original)
        self.assertEqual(MetadataStore.open(target).manifest()["libraries"][0]["commit"],next_snapshot.commit)

    def test_historical_review_bases_derived_not_supplied(self):
        from qatlib_metadata.schema import validate_tree
        fake="f"*40
        manifest=self.store.manifest()
        manifest["coverage_review_bases"]=[fake]
        changes={"manifest":manifest}
        plan=build_plan(self.store,self.old,self.new,changes,{})
        output,_=check_transition(self.store,self.old,self.new,changes,{},plan,{})
        self.assertEqual(output["manifest"]["coverage_review_bases"],[self.old.commit])
        self.assertNotIn(fake,output["manifest"]["coverage_review_bases"])
        atomic_write(self.root/"metadata"/"manifest.json",manifest)
        self.assertIn("coverage.history",[f.code for f in validate_tree(self.root,None,self.registry)])

    def test_legacy_v1_receipt_is_still_recomputable(self):
        plan=build_plan(self.store,self.old,self.new,{}, {},version=LEGACY_VERSION)
        output,receipt=check_transition(self.store,self.old,self.new,{}, {},plan,{})
        self.assertEqual(receipt["format"],LEGACY_VERSION)
        self.assertEqual(output["papers"][self.pid]["coverage_review"]["library_commit"],self.new.commit)
        self.assertNotIn("coverage_review_bases",output["manifest"])
        target=Path(self.tmp.name)/"legacy";shutil.copytree(self.root,target)
        _apply_transition_proposal(target,output,receipt,self.new,
                                   expected_base=plan["base_digest"],receipt_path=Path(self.tmp.name)/"legacy.json")
        recompute_release_receipt(self.store,MetadataStore.open(target),self.old,self.new,self.new,receipt)

    def test_same_compiled_identity_rendering_only_does_not_require_review(self):
        reg=copy.deepcopy(self.registry)
        row=reg["declarations"][self.fqn]
        row["statement"] += "\n"
        row["statement_sha256"]=digest_bytes(row["statement"].encode())
        new=self.snap("b"*40,reg,self.module_ids,self.module_ids,"b"*40)
        plan=build_plan(self.store,self.old,new,{}, {})
        self.assertEqual(plan["declaration_delta"]["rendered_only"],[self.fqn])
        self.assertEqual(plan["declaration_delta"]["changed"],[])
        self.assertEqual(plan["affected"],{})
        ids={**self.module_ids,self.mod:"f"*64}
        changed=self.snap("b"*40,reg,ids,self.module_ids,"b"*40)
        plan=build_plan(self.store,self.old,changed,{}, {})
        self.assertEqual(plan["declaration_delta"]["rendered_only"],[])
        self.assertEqual(plan["declaration_delta"]["changed"],[self.fqn])
        self.assertIn(self.pid,plan["affected"])

    def test_reused_review_pin_and_status_cannot_be_rewritten(self):
        plan = build_plan(self.store, self.old, self.new, {}, {})
        paper = self.paper()
        paper["coverage_review"]["note"] = "unreviewed rewrite"
        with self.assertRaisesRegex(ValueError, "reused Paper review changed"):
            check_transition(self.store, self.old, self.new, {"papers": {self.pid: paper}}, {}, plan, {})
        paper = self.paper()  # candidate pin alone is not a new semantic review
        with self.assertRaisesRegex(ValueError, "reused Paper review changed"):
            check_transition(self.store, self.old, self.new, {"papers": {self.pid: paper}}, {}, plan, {})
        prior = self.store.paper(self.pid)
        prior["coverage_review"]["library_commit"] = "f"*40
        atomic_write(self.root/"metadata"/"papers"/(self.pid+".json"), prior)
        plan = build_plan(self.store, self.old, self.new, {}, {})
        with self.assertRaisesRegex(ValueError, "unreviewed baseline"):
            check_transition(self.store, self.old, self.new, {}, {}, plan, {})

    def test_failed_receipt_write_leaves_production_digest_unchanged(self):
        plan = build_plan(self.store, self.old, self.new, {}, {})
        output, receipt = check_transition(self.store, self.old, self.new, {}, {}, plan, {})
        path = Path(self.tmp.name)/"failed-receipt.json"
        from qatlib_metadata import proposal
        real = proposal.atomic_write
        def fail(target, *args, **kwargs):
            if target == path: raise OSError("injected receipt write failure")
            return real(target,*args,**kwargs)
        before = self.store.digest()
        with mock.patch.object(proposal,"atomic_write",side_effect=fail):
            with self.assertRaisesRegex(OSError,"injected"):
                _apply_transition_proposal(self.root,output,receipt,self.new,
                                           expected_base=plan["base_digest"],receipt_path=path)
        self.assertEqual(self.store.digest(),before)
        self.assertFalse(path.exists())

    def test_artifact_bytes_bound_and_shared_root_requires_decision(self):
        direct = {**self.module_ids, "Qatlib.Concepts": "f"*64}
        new = self.snap("b"*40, self.registry, self.module_ids, direct, self.new.tree)
        with self.assertRaisesRegex(ValueError,"shared impact mapping"):
            build_plan(self.store,self.old,new,{}, {})
        plan = build_plan(self.store,self.old,self.new,{}, {})
        output, receipt = check_transition(self.store,self.old,self.new,{}, {},plan,{})
        target = Path(self.tmp.name)/"candidate-artifacts"
        shutil.copytree(self.root,target)
        _apply_transition_proposal(target,output,receipt,self.new,expected_base=plan["base_digest"],
                                   receipt_path=Path(self.tmp.name)/"artifact-receipt.json")
        notes = target/"metadata/theorem_notes.json"
        notes.write_bytes(notes.read_bytes()+b"\n")
        with self.assertRaisesRegex(ValueError, "artifact byte digest"):
            recompute_release_receipt(self.store,MetadataStore.open(target),self.old,self.new,self.new,receipt)

    def test_grade_change_and_stale_review_rejected(self):
        changes = self.changed()
        plan = build_plan(self.store, self.old, self.new, changes, {})
        p = changes["papers"][self.pid]
        reviews = self.reviews(plan, p)
        reviews[self.pid]["dimensions"]["math"]["assessment_sha256"] = "0"*64
        with self.assertRaisesRegex(ValueError, "stale assessment"):
            check_transition(self.store, self.old, self.new, changes, {}, plan, reviews)
        reviews = self.reviews(plan, p)
        reviews[self.pid]["dimensions"].pop("math")
        with self.assertRaisesRegex(ValueError, "four dimensions"):
            check_transition(self.store, self.old, self.new, changes, {}, plan, reviews)

    def test_plain_apply_disallows_bypass(self):
        changes = self.changed()
        proposal = make_proposal(self.store, changes)
        with self.assertRaisesRegex(ValueError, "checked transition"):
            apply_proposal(self.root, proposal, self.new.registry)
        manifest = copy.deepcopy(self.store.manifest())
        manifest["libraries"][0]["commit"] = self.new.commit
        with self.assertRaisesRegex(ValueError, "checked transition"):
            apply_proposal(self.root, make_proposal(self.store, {"manifest": manifest}), self.registry)

    def test_dependency_change_with_same_statement_forces_review(self):
        ids = {**self.module_ids, self.mod: "0"*64}
        self.new = self.snap("b"*40, self.registry, ids, self.module_ids, "b"*40)
        plan = build_plan(self.store, self.old, self.new, {}, {})
        self.assertIn(self.pid, plan["affected"])
        self.assertFalse(plan["declaration_delta"]["changed"])

    def test_direct_shared_impact_explicit(self):
        shared = next(m for m in self.module_ids if m.startswith("Qatlib.Concepts."))
        direct = {**self.module_ids, shared: "f"*64}
        self.new = self.snap("b"*40, self.registry, self.module_ids, direct, "b"*40)
        with self.assertRaisesRegex(ValueError, "shared impact mapping"):
            build_plan(self.store, self.old, self.new, {}, {})
        plan = build_plan(self.store, self.old, self.new, {}, {shared: {"papers": [self.pid], "reason": "New shared result actually relates to this Paper."}})
        self.assertIn("shared_semantic_impact:" + shared, plan["affected"][self.pid])

    def test_source_version_changes_even_same_bytes(self):
        p = self.paper()
        p["source"]["url"] += "?version=2"
        plan = build_plan(self.store, self.old, self.new, {"papers": {self.pid: p}}, {})
        self.assertIn("paper_semantic_change", plan["affected"][self.pid])

    def test_excluding_published_paper_removes_record_and_recomputes(self):
        manifest = copy.deepcopy(self.store.manifest())
        manifest["excluded_papers"] = {self.pid: "source_unavailable"}
        changes = {"manifest": manifest}
        with self.assertRaisesRegex(ValueError, "excluded or transferred"):
            build_plan(self.store, self.old, self.new, {**changes, "papers": {self.pid: self.paper()}}, {})
        plan = build_plan(self.store, self.old, self.new, changes, {})
        self.assertEqual(plan["affected"], {})
        self.assertEqual(plan["reused"], [])
        output, receipt = check_transition(self.store, self.old, self.new, changes, {}, plan, {})
        self.assertEqual(output["papers"], {})
        target = Path(self.tmp.name) / "excluded-applied"
        shutil.copytree(self.root, target)
        _apply_transition_proposal(
            target, output, receipt, self.new,
            expected_base=plan["base_digest"],
            receipt_path=Path(self.tmp.name) / "excluded-receipt.json",
        )
        self.assertFalse((target / "metadata/papers" / f"{self.pid}.json").exists())
        self.assertFalse((target / "metadata/reader/papers" / f"{self.pid}.json").exists())
        recompute_release_receipt(self.store, MetadataStore.open(target), self.old, self.new, self.new, receipt)

    def test_transitive_module_identity(self):
        a, b = "Qatlib.Foundations.A", "Qatlib.Papers.B"
        rows = {a: {"source_sha256": "a", "artifacts": {}}, b: {"source_sha256": "b", "artifacts": {}}}
        deps = {a: set(), b: {a}}
        x = _module_fingerprints(rows, deps, "deps")
        rows[a]["source_sha256"] = "changed"
        y = _module_fingerprints(rows, deps, "deps")
        self.assertNotEqual(x[b], y[b])
        self.assertEqual(IMPORT.findall(_without_comments("public import /- nested /- x -/ -/ all Qatlib.Foundations.A\n-- import Qatlib.C\n")), [a])



class ProductionApplyGateTests(unittest.TestCase):
    def test_apply_requires_actual_final_inputs_before_reading_store(self):
        args = ["apply", "--base-tag", "v4.0.0"]
        for key in ("root", "old-registry", "old-code", "candidate-registry",
                    "candidate-code", "changes", "shared-impact", "out", "plan", "reviews", "sources"):
            args.extend(["--" + key, "unused"])
        with mock.patch("qatlib_metadata.transition.MetadataStore.open") as opened:
            with self.assertRaises(SystemExit) as failure:
                main(args)
            self.assertEqual(failure.exception.code, 2)
            opened.assert_not_called()

    def test_production_requires_canonical_live_public_main(self):
        sha = "a" * 40
        with mock.patch("qatlib_metadata.transition.subprocess.check_output") as query:
            query.return_value = sha + "\trefs/heads/main\n"
            verify_live_public_head(sha)
            self.assertIn("https://github.com/quantum-atlas-ai/qatlib.git", query.call_args.args[0])
            query.return_value = "b" * 40 + "\trefs/heads/main\n"
            with self.assertRaisesRegex(ValueError, "actual Public main"):
                verify_live_public_head(sha)

if __name__ == "__main__":
    unittest.main()
