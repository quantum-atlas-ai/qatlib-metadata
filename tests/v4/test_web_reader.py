import unittest
from qatlib_metadata.web_reader import project

class Store:
    def papers_index(self): return {"P":{}}
    def units_index(self): return {"U":{}}
    def paper(self,key):
        return {"theorem_bindings":[{"fqn":"Qatlib.p"}],"coverage_claims":{"math":{"rank":"A","covered_by":[{"fqn":"Qatlib.shared"}]}},"errata":[]}
    def unit(self,key):return {"modules":[{"module":"Qatlib.Shared"}]}
    def theorems_index(self):
        return {"Qatlib.p":{"module":"Qatlib.Paper","note":"Paper result","statement":"True","paper_links":[{"paper_id":"P","claims":["c001"]}]},
                "Qatlib.shared":{"module":"Qatlib.Shared","note":"Shared result","statement":"True","paper_links":[]}}

class ReaderTest(unittest.TestCase):
    def test_projection_includes_binding_and_coverage_evidence(self):
        p=dict(project(Store()))
        self.assertEqual([x["fqn"] for x in p["papers/P.json"]["theorems"]],["Qatlib.p","Qatlib.shared"])
        self.assertEqual([x["fqn"] for x in p["units/U.json"]["theorems"]],["Qatlib.shared"])
        self.assertEqual(p["catalog.json"]["papers"],[{"id":"P","grades":{"math":"A"}}])

if __name__=="__main__":unittest.main()
