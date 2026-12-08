import json,shutil,tempfile,unittest
from pathlib import Path
from qatlib_metadata import MetadataStore,validate_tree
from qatlib_metadata.theorem_shards import load_index,write_index
from qatlib_metadata.schema import schema_directory
from jsonschema import Draft202012Validator

class TheoremShardsTests(unittest.TestCase):
    def test_physical_index_roundtrip_tamper_and_stable_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            example=Path(__file__).resolve().parents[2]/"tests/v4/fixtures/metadata"
            shutil.copytree(example,root/"metadata")
            meta=root/"metadata";data=load_index(meta)
            write_index(meta,data,threshold=1)
            descriptor=json.loads((meta/"theorems.json").read_text())
            schema=json.loads((schema_directory()/"theorems-shards.schema.json").read_text())
            Draft202012Validator(schema).validate(descriptor)
            store=MetadataStore.open(root)
            self.assertEqual(store.theorems_index(),data)
            self.assertEqual(store.theorem(next(iter(data))),data[next(iter(data))])
            self.assertEqual(validate_tree(root),[])
            before=store.digest();write_index(meta,data,threshold=1)
            self.assertEqual(store.digest(),before)
            shard=meta/descriptor["shards"][0]["file"]
            shard.write_bytes(shard.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError,"digest mismatch"):
                store.theorems_index()
