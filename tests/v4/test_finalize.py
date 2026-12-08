"""Real schema and actual-registry fixture for the final migration gate."""
from pathlib import Path
import copy,json,sys,tempfile,unittest
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"python"))
from qatlib_metadata.finalize import finalize,FinalizeError,assemble_verified_records
from qatlib_metadata.tasks import create_queue
from qatlib_metadata.common import read_json

class FinalizeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.queue=self.root/"queue.db";create_queue([],self.queue)
        fixture=ROOT/"tests/v4/fixtures/metadata"
        p=read_json(fixture/"papers/QuantumSearch05.json")
        self.manifest=read_json(fixture/"manifest.json");self.domains=read_json(fixture/"domains.json")
        self.registry={"declarations":read_json(fixture/"theorems.json"),"modules":read_json(fixture/"papers.json")["QuantumSearch05"]["modules"]}
        units={f.stem:read_json(f) for f in (fixture/"units").glob("*/*.json")}
        for u in units.values():u["relations"]=[]
        self.seed={"papers":{"QuantumSearch05":{"record":p,"claim_complete":True}},"units":units}
        self.expected={"papers":{"QuantumSearch05":{"expected_fqns":[x["fqn"] for x in p["theorem_bindings"]]}},"units":list(units),"theorems":list(self.registry["declarations"])}
        self.source={"records":{"QuantumSearch05":{"status":"text_ready","source":p["source"]}}}
    def tearDown(self):self.tmp.cleanup()
    def run_finalize(self):
        seed=self.root/"seed.json";seed.write_text(json.dumps(self.seed))
        return finalize(self.queue,seed,self.root/"results",self.root/"out",expected=self.expected,source_index=self.source,registry=self.registry,manifest=self.manifest,domains=self.domains,historical_migration=True)
    def test_full_tree_indexes_and_zero_pending(self):
        receipt=self.run_finalize()
        root=Path(receipt["out"])
        self.assertEqual(receipt["report"]["theorems"],6)
        for name in ("manifest","papers","units","theorems","domains"):
            self.assertTrue((root/"metadata"/(name+".json")).is_file())
        self.assertFalse(receipt["report"]["ready_for_staging"])
        self.assertTrue(receipt["report"]["historical_migration_only"])
    def assemble_reviewed(self, source_receipt, **kwargs):
        paper=self.seed["papers"]["QuantumSearch05"]["record"]
        return assemble_verified_records(self.root/"assembled",papers={"QuantumSearch05":paper},
            units=self.seed["units"],expected=self.expected,source_index=self.source,
            source_receipt=source_receipt,registry=self.registry,manifest=self.manifest,domains=self.domains,historical_migration=True,**kwargs)
    def test_assemble_requires_actual_source_digest_receipt(self):
        with self.assertRaisesRegex(FinalizeError,"receipt is stale"):
            self.assemble_reviewed({"verified_ids":["QuantumSearch05"],"errors":{}})
    def test_assemble_verified_reviewed_records(self):
        row=self.source["records"]["QuantumSearch05"]
        row["text_sha256"]="b"*64
        receipt={"verified_ids":["QuantumSearch05"],"errors":{},
                 "verified_sources":{"QuantumSearch05":{"source_sha256":row["source"]["sha256"],"text_sha256":"b"*64,"supplement_sha256":[]}}}
        result=self.assemble_reviewed(receipt)
        self.assertFalse(result["ready_for_staging"])
        self.assertTrue(result["historical_migration_only"])
        self.assertEqual(result["papers"],1)
    def test_complete_natural_language_note_gate(self):
        row=self.source["records"]["QuantumSearch05"]
        row["text_sha256"]="b"*64
        receipt={"verified_ids":["QuantumSearch05"],"errors":{},
                 "verified_sources":{"QuantumSearch05":{"source_sha256":row["source"]["sha256"],"text_sha256":"b"*64,"supplement_sha256":[]}}}
        fqn=next(iter(self.registry["declarations"]))
        decl=self.registry["declarations"][fqn]
        decl.pop("note",None)
        with self.assertRaisesRegex(FinalizeError,"complete natural-language"):
            self.assemble_reviewed(receipt,require_complete_notes=True)
        result=self.assemble_reviewed(receipt,require_complete_notes=True,curated_notes={fqn:{"statement_sha256":decl["statement_sha256"],"note":"An independently curated natural-language description."}})
        self.assertEqual(result["theorem_note_counts"]["curated_note"],1)
        self.assertNotIn("formal_statement",result["theorem_note_counts"])
    def test_no_automatic_review_stamp(self):
        self.seed["papers"]["QuantumSearch05"]["record"].pop("coverage_review")
        with self.assertRaisesRegex(FinalizeError,"cannot auto-assign"):self.run_finalize()
    def test_missing_source_rejected(self):
        self.source["records"].clear()
        with self.assertRaisesRegex(FinalizeError,"missing original source"):self.run_finalize()
    def test_incomplete_binding_rejected(self):
        self.seed["papers"]["QuantumSearch05"]["record"]["theorem_bindings"].pop()
        with self.assertRaisesRegex(FinalizeError,"incomplete expected binding"):self.run_finalize()
    def test_wrong_registry_rejected(self):
        self.registry["declarations"].pop(next(iter(self.registry["declarations"])))
        with self.assertRaisesRegex(FinalizeError,"compiled registry"):self.run_finalize()
    def test_incomplete_grade_rejected(self):
        self.seed["papers"]["QuantumSearch05"]["record"]["coverage_claims"].pop("resource")
        with self.assertRaisesRegex(FinalizeError,"candidate validation"):self.run_finalize()
if __name__=="__main__":unittest.main()
