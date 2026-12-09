"""Core v4 validation against the full design fixture, with registry evidence."""
import copy,json,os,shutil,tempfile,unittest,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"python"))
from qatlib_metadata import MetadataStore,build_indexes,write_indexes,validate_tree,validate_paper,make_proposal,apply_proposal
from qatlib_metadata.common import atomic_write

class SharedCore(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name);self.meta=self.root/"metadata"
        shutil.copytree(ROOT/"tests/v4/fixtures/metadata",self.meta)
        self.store=MetadataStore.open(self.root)
        self.registry={"declarations":self.store.theorems_index(),"modules":[m for row in self.store.papers_index().values() for m in row["modules"]]}
        # The design sample intentionally includes references to Units outside
        # the small sample corpus. A complete fixture has resolvable relations.
        for unit_id in self.store.units_index():
            unit=self.store.unit(unit_id)
            unit["relations"]=[]
            atomic_write(self.meta/"units"/unit["level"]/(unit_id+".json"),unit)
        write_indexes(self.root,self.registry)
    def tearDown(self):self.tmp.cleanup()
    def test_complete_fixture_and_determinism(self):
        self.assertEqual(validate_tree(self.root,None,self.registry),[])
        a=MetadataStore.open(self.root).digest()
        write_indexes(self.root,self.registry)
        self.assertEqual(a,MetadataStore.open(self.root).digest())
    def test_theorem_note_sources_and_reverse_links(self):
        registry=copy.deepcopy(self.registry)
        fqn=next(iter(registry["declarations"]))
        row=registry["declarations"][fqn]
        row["note"]="A precise declaration docstring."
        row["note_source"]="docstring"
        item=build_indexes(self.root,registry)["theorems.json"][fqn]
        self.assertEqual(item["note"],"A precise declaration docstring.")
        self.assertEqual(item["note_source"],"docstring")
        self.assertEqual(item["paper_links"],self.registry["declarations"][fqn]["paper_links"])
        row.pop("note")
        item=build_indexes(self.root,registry)["theorems.json"][fqn]
        self.assertEqual(item["note_source"],"formal_statement")
        self.assertEqual(item["note"],item["statement"])
    def test_curated_note_override_is_digest_pinned_and_provenance_explicit(self):
        reg=copy.deepcopy(self.registry)
        fqn=next(iter(reg["declarations"]))
        row=reg["declarations"][fqn]
        row.pop("note",None)
        note={"statement_sha256":row["statement_sha256"],"note":"An independently written description of the statement."}
        atomic_write(self.meta/"theorem_notes.json",{fqn:note})
        result=write_indexes(self.root,reg)["theorems.json"][fqn]
        self.assertEqual(result["note_source"],"curated_note")
        self.assertEqual(result["note"],note["note"])
        self.assertEqual(validate_tree(self.root,None,reg),[])
        self.assertEqual(validate_tree(self.root),[])
        row["note"]="An actual Lean docstring."
        row["note_source"]="docstring"
        self.assertEqual(build_indexes(self.root,reg)["theorems.json"][fqn]["note_source"],"docstring")
        note["statement_sha256"]="0"*64
        atomic_write(self.meta/"theorem_notes.json",{fqn:note})
        with self.assertRaisesRegex(ValueError,"stale theorem note"):build_indexes(self.root,reg)
    def test_explicit_release_exclusion_does_not_remove_theorem_inventory(self):
        # A paper exists in the actual compiled inventory, but no paper JSON
        # will be published for it. Nonlisted omissions must still fail.
        reg=copy.deepcopy(self.registry)
        extra="Qatlib.Papers.Excluded.Basic.example"
        row=copy.deepcopy(next(iter(reg["declarations"].values())))
        row["module"]="Qatlib.Papers.Excluded.Basic"
        row["file"]="Qatlib/Papers/Excluded/Basic.lean"
        reg["declarations"][extra]=row
        reg["modules"].append(row["module"])
        write_indexes(self.root,reg)
        self.assertIn("theorem.owner",[f.code for f in validate_tree(self.root,None,reg)])
        manifest=self.store.manifest()
        manifest["excluded_papers"]={"Excluded":"source_unavailable"}
        atomic_write(self.meta/"manifest.json",manifest)
        self.assertEqual(validate_tree(self.root,None,reg),[])
        self.assertEqual(MetadataStore.open(self.root).theorem(extra)["paper_links"],[])
        self.assertNotIn("Excluded",MetadataStore.open(self.root).papers_index())
        manifest["excluded_papers"]["Unknown"]="source_unavailable"
        atomic_write(self.meta/"manifest.json",manifest)
        self.assertIn("paper.exclusions",[f.code for f in validate_tree(self.root,None,reg)])
    def test_pin_and_path(self):
        with self.assertRaises(ValueError):MetadataStore.open(self.root,"a"*40)
        with self.assertRaises(ValueError):self.store.paper("../outside")
    def test_missing_source_and_invalid_binding_rejected(self):
        p=self.store.paper("QuantumSearch05")
        p["source"].pop("sha256")
        self.assertTrue(validate_paper(p,self.registry))
        p=self.store.paper("QuantumSearch05")
        p["theorem_bindings"][0]["claims"]=["c999"]
        self.assertTrue(validate_paper(p,self.registry))
    def test_erratum_active_keys_and_actual_evidence(self):
        p=self.store.paper("QuantumSearch05")
        self.assertEqual(validate_paper(p,self.registry),[])
        for mutate,key in (
            (lambda e:e.update(claims=["c999"]),"erratum.claim"),
            (lambda e:e["lean_evidence"][0].update(fqn="Qatlib.Unknown.theorem"),"reference.fqn"),
            (lambda e:e["lean_evidence"][0].update(file="Qatlib/Papers/QuantumSearch05/Wrong.lean"),"reference.file"),
            (lambda e:e["assessment"].pop("basis"),"schema.paper"),
        ):
            with self.subTest(key=key):
                changed=copy.deepcopy(p);mutate(changed["errata"][0])
                self.assertIn(key,[f.code for f in validate_paper(changed,self.registry)])
        duplicate=copy.deepcopy(p);duplicate["errata"].append(copy.deepcopy(duplicate["errata"][0]))
        self.assertTrue(any("duplicate" in f.code or "duplicate" in f.message.lower()
                            for f in validate_paper(duplicate,self.registry)))

    def test_erratum_propagation_requires_real_paper_or_claim_target(self):
        p=self.store.paper("QuantumSearch05")
        edge={"target":"QuantumSearch05.c003","kind":"corrected","locator":"a fixed source location",
              "evidence_url":"https://arxiv.org/abs/quant-ph/0503205v1"}
        path=self.meta/"papers/QuantumSearch05.json"
        for target in ("QuantumSearch05","QuantumSearch05.c003","QuantumSearch05:c003","c003"):
            with self.subTest(target=target):
                edge["target"]=target;p["errata"][0]["propagation"]=[edge]
                atomic_write(path,p)
                self.assertEqual(validate_tree(self.root,None,self.registry),[])
        for target in ("UnknownPaper","QuantumSearch05.c999","UnknownPaper:c003","e001","https://example.org/paper"):
            with self.subTest(target=target):
                edge["target"]=target;p["errata"][0]["propagation"]=[edge]
                atomic_write(path,p)
                self.assertIn("erratum.propagation.target",[f.code for f in validate_tree(self.root,None,self.registry)])

    def test_actual_registry_and_index_inventory(self):
        reg=copy.deepcopy(self.registry)
        reg["declarations"].pop(next(iter(reg["declarations"])))
        self.assertTrue(validate_tree(self.root,None,reg))
        idx=self.store.papers_index();idx["QuantumSearch05"]["claims"]=999
        atomic_write(self.meta/"papers.json",idx)
        self.assertTrue(validate_tree(self.root,None,self.registry))
    def test_intake_proposal_checks_actual_ownership_and_review_pin(self):
        from qatlib_metadata.proposal import make_intake_proposal
        paper=self.store.paper("QuantumSearch05")
        commit=self.store.manifest()["libraries"][0]["commit"]
        proposal=make_intake_proposal(self.store,paper,self.registry,candidate_commit=commit)
        self.assertEqual(proposal["changes"]["papers"]["QuantumSearch05"],paper)
        changed=copy.deepcopy(paper);changed["theorem_bindings"]=changed["theorem_bindings"][1:]
        with self.assertRaisesRegex(ValueError,"inventory"):
            make_intake_proposal(self.store,changed,self.registry,candidate_commit=commit)
        with self.assertRaisesRegex(ValueError,"pin"):
            make_intake_proposal(self.store,paper,self.registry,candidate_commit="f"*40)

    def test_atomic_proposal_and_stale_base(self):
        paper=self.store.paper("QuantumSearch05")
        paper["summary"]="Updated reader introduction."
        proposal=make_proposal(self.store,{"papers":{"QuantumSearch05":paper}},self.store.digest())
        receipt=apply_proposal(self.root,proposal,self.registry)
        self.assertTrue(Path(receipt["backup"]).is_dir())
        self.assertEqual(MetadataStore.open(self.root).paper("QuantumSearch05")["summary"],paper["summary"])
        with self.assertRaises(ValueError):apply_proposal(self.root,proposal,self.registry)

if __name__=="__main__":unittest.main()
