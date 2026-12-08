import json
import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from qatlib_metadata.sources import (
    build_source_index,
    fetch_versioned,
    match_candidates,
    scan_local,
    sha256_file,
)


class SourceTests(unittest.TestCase):
    def test_scan_local_preserves_and_hashes_original(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "Paper05.txt"
            source.write_text("source text", encoding="utf-8")
            records = scan_local([root])
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["paper_id"], "Paper05")
            self.assertEqual(records[0]["sha256"], sha256_file(source))
            self.assertTrue(source.read_text(encoding="utf-8"))

    def test_bare_arxiv_id_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "bare arXiv"):
                fetch_versioned("arXiv:2501.00001", Path(temporary) / "out.txt")

    def test_qatlas_pending_is_not_a_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cli = root / "qatlas"
            cli.write_text("#!/bin/sh\nexit 202\n", encoding="utf-8")
            cli.chmod(0o755)
            result = fetch_versioned("arXiv:2501.00001v2", root / "source.txt", qatlas_cli=str(cli))
            self.assertTrue(result["pending"])
            self.assertFalse((root / "source.txt").exists())

    def test_hash_mismatch_removes_bad_artifact(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cli = root / "qatlas"
            cli.write_text(
                "#!/bin/sh\nout=; while [ $# -gt 0 ]; do case \"$1\" in --output) out=$2; shift 2;; *) shift;; esac; done\n"
                "printf 'bad bytes' > \"$out\"\n",
                encoding="utf-8",
            )
            cli.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                fetch_versioned(
                    "arXiv:2501.00001v2",
                    root / "source.txt",
                    "0" * 64,
                    qatlas_cli=str(cli),
                )
            self.assertFalse((root / "source.txt").exists())

    def test_match_prefers_exact_hash_and_builds_index(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "raw" / "Paper05.txt"
            source.parent.mkdir()
            source.write_text("source text", encoding="utf-8")
            expected = {
                "papers": {
                    "Paper05": {
                        "id": "Paper05",
                        "arxiv_id": "2501.00001",
                        "arxiv_version": "v2",
                        "sha256": sha256_file(source),
                    }
                }
            }
            candidates = match_candidates(expected["papers"]["Paper05"], scan_local([root / "raw"]))
            self.assertEqual(candidates[0]["paper_id"], "Paper05")
            index = build_source_index(expected, [root / "raw"], root / "source-index.json")
            self.assertEqual(index["missing"], [])
            self.assertEqual(index["papers"]["Paper05"]["sha256"], sha256_file(source))
            self.assertTrue(json.loads((root / "source-index.json").read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
