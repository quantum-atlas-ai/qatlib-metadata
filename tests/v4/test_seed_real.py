from pathlib import Path
import sys,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"python"))
from qatlib_metadata.seed import seed_paper

class SeedReal(unittest.TestCase):
    def test_reuse_complete_historical_claim_and_support_residual(self):
        old={"title":"A source", "authors":["A"],"year":"2001","cite_key":"Test",
            "claims":[{"id":"c001","locator":"Theorem 1","statement":"A proposition.","aspects":["math"],"proofs":[
             {"fqn":"QatlibDev.Papers.Test.a","file":"QatlibDev/Papers/Test/Main.lean","coverage":"full"},
             {"fqn":"Qatlib.Papers.Test.b","file":"Qatlib/Papers/Test/Main.lean","coverage":"partial_support"}]}]}
        registry={"Qatlib.Papers.Test.a":{"module":"Qatlib.Papers.Test.Main","file":"Qatlib/Papers/Test/Main.lean","statement":"theorem a : True"},
                  "Qatlib.Papers.Test.b":{"module":"Qatlib.Papers.Test.Main","file":"Qatlib/Papers/Test/Main.lean","statement":"theorem b : True"}}
        source={"status":"text_ready","source":{"kind":"paper","sha256":"a"*64},"claim_reuse_candidate":True,"provenance":"historical_exact"}
        expected={"expected_fqns":list(registry)}
        seed=seed_paper("Test",old,{},source,expected,registry)
        self.assertTrue(seed["claim_complete"])
        self.assertEqual(seed["locked_bindings"],[{"fqn":"Qatlib.Papers.Test.a","claims":["c001"]}])
        self.assertEqual(seed["missing_fqns"],["Qatlib.Papers.Test.b"])
        self.assertEqual(set(seed["dims_required"]),{"math","asymptotic","circuit","resource"})
    def test_external_citations_recovered_only_from_historical_bibliography(self):
        from qatlib_metadata.seed import paper_relations
        old={"relations":[{"target":"ext:1","kind":"cites"},
                          {"target":"ext:2","kind":"cites","note":"Prior citation"},
                          {"target":"ext:3","kind":"cites"}, {"target":"Author19","kind":"cites"}]}
        v2={"references":[{"ref_id":"ext:1","title":"A real citation","authors":["A. Author"],"year":2001,"doi":"10.1/example"}, {"ref_id":"Author19","title":"A named external citation","year":2019}]}
        got=paper_relations(old,v2)
        self.assertEqual(got[0]["note"],"A. Author. A real citation. 2001. DOI: 10.1/example")
        self.assertEqual(got[1]["note"],"Prior citation")
        self.assertNotIn("note",got[2])
        self.assertEqual(got[3]["note"],"A named external citation. 2019")
        self.assertNotIn("note",paper_relations(old,v2,{"Author19"})[3])
if __name__=="__main__":unittest.main()
