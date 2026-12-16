"""Cross-check the optional object publication with its paired legacy theorem index."""
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import unittest

from qatlib_metadata.objects import EDGES, FORMAT, OBJECTS, EXPORTER, hash_file
from qatlib_metadata.theorem_shards import load_index

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless((ROOT / "object-index/index.json").is_file(), "No object snapshot in this checkout")
class ObjectSnapshotTests(unittest.TestCase):
    def test_all_shards_provenance_counts_and_legacy_theorems(self):
        store = ROOT / "object-index"
        index = json.loads((store / "index.json").read_bytes())
        self.assertEqual(index["format"], FORMAT)
        self.assertEqual(index["exporter_sha256"], hash_file(EXPORTER))
        self.assertEqual({str(p.relative_to(store)).removesuffix(".json.gz") for p in store.rglob("*.json.gz")},
                         set(index["owners"]) | {"names", "routes"})
        def payload(name, digest):
            raw = gzip.decompress((store / (name+".json.gz")).read_bytes())
            self.assertEqual(hashlib.sha256(raw).hexdigest(), digest, name)
            return json.loads(raw)
        routes = payload("routes", index["routes_sha256"])
        names = payload("names", index["names_sha256"])
        counts = Counter()
        all_names, proof_locations = [], {}
        edges, backlinks = set(), set()
        seen = set()
        for owner, desc in index["owners"].items():
            self.assertRegex(owner, r"^(paper|unit|module|retained)/[\w.']+$")
            shard = payload(owner, desc["sha256"])
            self.assertEqual((shard["code"], shard["metadata"], shard["owner"]),
                             (index["code"], index["metadata"], owner))
            rows = shard["declarations"]
            self.assertEqual(desc["declarations"], len(rows))
            self.assertEqual(desc["definitions"], sum(r["kind"] in OBJECTS for r in rows))
            for r in rows:
                name = r["fqn"]
                self.assertNotIn(name, seen)
                seen.add(name)
                counts[r["kind"]] += 1
                self.assertEqual(routes[name], [owner, r["kind"], r["module"], r["line"]])
                if r["kind"] != "theorem":
                    all_names.append([name, r["kind"], owner, r["module"], r["line"]])
                if r["proof_refs"] is not None:
                    proof_locations[name] = r["module"]
                for e in EDGES:
                    edges.update((name, other, e) for other in r[e] or [])
                    backlinks.update((other, name, e) for other in r["used_by"].get(e, []))
        self.assertEqual(counts, index["counts"])
        self.assertEqual(seen, routes.keys())
        self.assertTrue(edges == backlinks, "unmatched edges in the compiled reference graph")
        self.assertEqual(sorted(all_names), names)
        manifest = json.loads((ROOT / "metadata/manifest.json").read_bytes())
        if any(x["namespace"] == index["namespace"] and x["commit"] == index["code"] for x in manifest["libraries"]):
            self.assertEqual(proof_locations, {name: r["module"] for name, r in
                load_index(ROOT/"metadata").items() if r["module"].startswith(index["namespace"] + ".")})
