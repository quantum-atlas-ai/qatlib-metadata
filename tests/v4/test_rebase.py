from pathlib import Path
import sys,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"python"))
from qatlib_metadata.rebase import rebase_paper

class Rebase(unittest.TestCase):
    def setUp(self):
        self.old={"t":{"statement_sha256":"a","file":"old"},"s":{"statement_sha256":"b","file":"s"}}
        self.new={"t":{"statement_sha256":"a","file":"new"},"s":{"statement_sha256":"b","file":"s"},"t2":{"statement_sha256":"c","file":"t2"}}
        self.src={"kind":"paper","sha256":"e"*64}
        self.row={"source":self.src,"claims":[{"id":"c001"}],"summary":"Summary",
                  "theorem_bindings":[{"fqn":"t","claims":["c001"]}],
                  "supplemental_results":[],"errata":[],
                  "coverage_claims":{"math":{"rank":"A","target":"T","boundary":"B","covered_by":[{"fqn":"t","file":"old"}]}}}
    def test_stable_binding_new_declaration_invalidates_rating(self):
        seed={"expected_fqns":["t","t2"]}
        out=rebase_paper(seed,self.row,self.old,self.new,self.src)
        self.assertEqual(out["missing_fqns"],["t2"])
        self.assertEqual(out["locked_bindings"],self.row["theorem_bindings"])
        self.assertEqual(out["locked_coverage"],{})
    def test_same_theorem_refreshes_evidence_file(self):
        out=rebase_paper({"expected_fqns":["t"]},self.row,self.old,self.new,self.src)
        self.assertEqual(out["missing_fqns"],[])
        self.assertEqual(out["locked_coverage"]["math"]["covered_by"][0]["file"],"new")
    def test_changed_statement_is_not_reused(self):
        self.new["t"]["statement_sha256"]="changed"
        out=rebase_paper({"expected_fqns":["t"]},self.row,self.old,self.new,self.src)
        self.assertEqual(out["missing_fqns"],["t"])
        self.assertEqual(out["locked_coverage"],{})
    def test_source_change_prevents_claim_reuse(self):
        target={**self.src,"sha256":"d"*64}
        seed={"expected_fqns":["t"],"claim_complete":False}
        self.assertEqual(rebase_paper(seed,self.row,self.old,self.new,target),seed)
    def test_restore_citation_note_without_overwriting_review(self):
        self.row["relations"]=[{"kind":"cites","target":"ext:1"},
                               {"kind":"cites","target":"ext:2","note":"Reviewed note"}]
        seed={"expected_fqns":["t"],"record":{"relations":[
            {"kind":"cites","target":"ext:1","note":"Historical citation"},
            {"kind":"cites","target":"ext:2","note":"Do not replace"}]}}
        out=rebase_paper(seed,self.row,self.old,self.new,self.src)
        self.assertEqual(out["record"]["relations"][0]["note"],"Historical citation")
        self.assertEqual(out["record"]["relations"][1]["note"],"Reviewed note")
if __name__=="__main__":unittest.main()
