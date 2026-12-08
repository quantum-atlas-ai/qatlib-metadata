import json
import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from qatlib_metadata.collect import (
    ResultValidationError,
    accept_result,
    allocate_ids,
    merge_paper,
    parse_result,
    residual_tasks,
    validate_task_result,
)
from qatlib_metadata.tasks import create_queue


class CollectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        cls.queue = cls.root / "queue.db"
        cls.task = {
            "task_id": "Paper05-paper-001",
            "input_sha256": "a" * 64,
            "expected_fqns": ["Qatlib.A", "Qatlib.B"],
            "sections_required": ["section-001"],
            "dims_required": ["math"],
            "fields_required": ["relations"],
            "unit_ids_required": [],
        }
        create_queue([dict(cls.task, task_dir=str(cls.root), role="PAPER_FILL")], cls.queue)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def valid_result(self):
        return {
            "task_id": self.task["task_id"],
            "input_sha256": self.task["input_sha256"],
            "status": "ok",
            "sections_read": ["section-001"],
            "new_claims": [
                {"key": "new-c-001", "locator": "p1", "statement": "result", "aspects": ["math"]}
            ],
            "new_supplemental": [
                {"key": "new-s-001", "statement": "supplemental", "aspects": ["math"]}
            ],
            "bindings": [
                {"fqn": "Qatlib.A", "claims": ["new-c-001"]},
                {"fqn": "Qatlib.B", "claims": [], "supp_ref": "new-s-001"},
            ],
            "coverage": {"math": {"rank": "B", "target": "target", "boundary": "boundary", "covered_by": [{"fqn": "Qatlib.A"}]}},
            "fields": {"relations": {"relation": "value"}},
        }

    def test_strict_json_parser_rejects_wrapping(self):
        path = self.root / "wrapped.txt"
        path.write_text("```json\n{}\n```\n", encoding="utf-8")
        with self.assertRaises(ResultValidationError):
            parse_result(path)

    def test_exact_set_validation(self):
        result = self.valid_result()
        self.assertEqual(validate_task_result(self.task, result), result)
        bad = json.loads(json.dumps(result))
        bad["bindings"] = bad["bindings"][:1]
        with self.assertRaisesRegex(ResultValidationError, "bindings FQN set"):
            validate_task_result(self.task, bad)

    def test_null_empty_claim_and_bad_rank_are_rejected(self):
        null_result = json.loads(json.dumps(self.valid_result()))
        null_result["fields"]["relations"] = None
        with self.assertRaisesRegex(ResultValidationError, "null"):
            validate_task_result(self.task, null_result)
        empty = json.loads(json.dumps(self.valid_result()))
        empty["bindings"][1] = {"fqn": "Qatlib.B", "claims": []}
        with self.assertRaisesRegex(ResultValidationError, "supp_ref"):
            validate_task_result(self.task, empty)
        rank = json.loads(json.dumps(self.valid_result()))
        rank["coverage"]["math"]["rank"] = "unknown"
        with self.assertRaisesRegex(ResultValidationError, "rank"):
            validate_task_result(self.task, rank)

    def test_accept_result_updates_ledger_and_writes_once(self):
        path = self.root / "result.json"
        write_result = self.valid_result()
        path.write_text(json.dumps(write_result, sort_keys=True), encoding="utf-8")
        from qatlib_metadata.tasks import connect

        connection = connect(self.queue)
        try:
            receipt = accept_result(self.task, path, self.root / "results", connection)
        finally:
            connection.close()
        output = Path(receipt["result_path"])
        before = output.read_bytes()
        self.assertTrue(output.exists())
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["status"], "ok")
        self.assertEqual(before, output.read_bytes())

    def test_allocate_ids_are_stable_and_merged(self):
        result = self.valid_result()
        allocation = allocate_ids({"claims": [], "supplemental_results": []}, [result])
        self.assertEqual(allocation["claims"]["new-c-001"], "c001")
        self.assertEqual(allocation["supplemental"]["new-s-001"], "s001")
        merged = merge_paper({"id": "Paper05", "claims": [], "theorem_bindings": [], "supplemental_results": []}, [result])
        self.assertEqual(merged["claims"][0]["id"], "c001")
        self.assertEqual(merged["supplemental_results"][0]["id"], "s001")
        self.assertEqual(merged["theorem_bindings"][0]["claims"], ["c001"])
        self.assertEqual(merged["theorem_bindings"][1]["supplemental"], "s001")
        again = allocate_ids({"claims": [], "supplemental_results": []}, [result])
        self.assertEqual(again, allocation)

    def test_residual_tasks_from_errors(self):
        report = {"errors": [{"task_id": "task", "role": "PAPER_FILL", "error": "missing"}]}
        self.assertEqual(residual_tasks(report)[0]["reason"], "missing")


if __name__ == "__main__":
    unittest.main()
