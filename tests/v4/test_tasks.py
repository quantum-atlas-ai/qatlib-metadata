import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from qatlib_metadata.tasks import (
    create_queue,
    plan_paper_tasks,
    plan_unit_tasks,
    split_fqns,
    split_sections,
    write_task_bundle,
)


class TaskPlanningTests(unittest.TestCase):
    def test_split_sections_is_lossless_and_deterministic(self):
        text = "\n\n".join(f"paragraph {index}" for index in range(20))
        sections = split_sections(text, limit=40)
        recovered = "\n\n".join(section["text"] for section in sections)
        self.assertEqual(recovered, text)
        self.assertEqual([section["id"] for section in sections], [f"section-{index:03d}" for index in range(1, 8)])
        self.assertEqual(split_sections(text, limit=40), sections)

    def test_split_fqns_deduplicates_and_chunks(self):
        fqns = [f"Qatlib.Foo.{index}" for index in range(10)] * 2
        chunks = split_fqns(fqns, limit=4)
        self.assertEqual([len(chunk) for chunk in chunks], [4, 4, 2])
        self.assertEqual(sorted(item for chunk in chunks for item in chunk), sorted(set(fqns)))

    def test_complete_seed_has_zero_tasks(self):
        seed = {"id": "Paper05", "missing_fields": [], "expected_fqns": []}
        self.assertEqual(plan_paper_tasks(seed, {"declarations": []}, {"text": "x"}), [])
        self.assertEqual(plan_unit_tasks([{"id": "Unit", "missing_fields": []}]), [])

    def test_write_task_bundle_is_frozen_and_atomic(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = {
                "task_id": "Paper05-paper-001",
                "role": "PAPER_FILL",
                "input": {
                    "seed": {"id": "Paper05", "missing_fields": ["relations"]},
                    "registry": {"declarations": [{"fqn": "Qatlib.Foo"}]},
                    "source": {"text": "source"},
                },
                "fields_required": ["relations"],
                "expected_fqns": [],
            }
            first = write_task_bundle(task, root)
            first_digest = first["input_sha256"]
            task_file = root / "tasks" / task["task_id"] / "task.json"
            before = task_file.read_bytes()
            second = write_task_bundle(task, root)
            self.assertEqual(second["input_sha256"], first_digest)
            self.assertEqual(task_file.read_bytes(), before)
            self.assertTrue((root / "tasks" / task["task_id"] / "prompt.txt").exists())

    def test_create_queue_rejects_duplicate_and_uses_wal(self):
        with tempfile.TemporaryDirectory() as temporary:
            queue = Path(temporary) / "queue.db"
            record = {
                "task_id": "task",
                "role": "PAPER_FILL",
                "task_dir": temporary,
                "input_sha256": "0" * 64,
            }
            create_queue([record], queue)
            with self.assertRaises(sqlite3.IntegrityError):
                create_queue([record], queue)
            connection = sqlite3.connect(queue)
            mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
            connection.close()
            self.assertEqual(mode, "wal")


if __name__ == "__main__":
    unittest.main()
