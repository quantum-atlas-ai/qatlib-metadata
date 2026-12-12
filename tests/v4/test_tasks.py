import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from qatlib_metadata.tasks import (
    create_queue,
    make_prompt,
    plan_paper_tasks,
    plan_unit_tasks,
    split_fqns,
    split_sections,
    verify_bundle_input,
    write_task_bundle,
)


class TaskPlanningTests(unittest.TestCase):
    prompts = Path(__file__).resolve().parents[2] / "python/qatlib_metadata/prompts"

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

    def test_paper_bundles_include_the_same_offline_grading_criteria(self):
        dimensions = (self.prompts / "dimensions.txt").read_text(encoding="utf-8")
        coverage = (self.prompts / "coverage.txt").read_text(encoding="utf-8")
        for key in ("math", "asymptotic", "circuit", "resource"):
            self.assertIn(key, dimensions)
        for grade in "ABCD":
            self.assertIn(f"\n{grade} ", coverage)
        self.assertIn("not_applicable", coverage)
        self.assertIn("allowed_evidence_fqns", coverage)

        with tempfile.TemporaryDirectory() as temporary:
            for role, complete in (("PAPER_FILL", False), ("PAPER_ASSESS", True)):
                with self.subTest(role=role):
                    seed = {
                        "id": "Paper05",
                        "record": {},
                        "claim_complete": complete,
                        "dims_required": ["math"],
                        "expected_fqns": [],
                    }
                    (task,) = plan_paper_tasks(seed, {"declarations": []}, {"text": "source"})
                    self.assertEqual(task["role"], role)
                    bundle = write_task_bundle(task, temporary)
                    folder = Path(bundle["task_dir"])
                    frozen = json.loads((folder / "task.json").read_text(encoding="utf-8"))
                    self.assertEqual(frozen["dims_required"], ["math"])
                    self.assertIn("prompt.txt", frozen["input_files"])
                    self.assertEqual(verify_bundle_input(folder, frozen), bundle["input_sha256"])
                    prompt = (folder / "prompt.txt").read_text(encoding="utf-8")
                    self.assertIn(dimensions, prompt)
                    self.assertIn(coverage, prompt)
                    self.assertIn(role, prompt)

    def test_only_paper_grading_roles_receive_the_grading_instructions(self):
        dimensions = (self.prompts / "dimensions.txt").read_text(encoding="utf-8")
        for role in ("CLAIM_SECTION", "BIND_FOREST", "UNIT_FILL", "SOURCE_IDENTITY"):
            with self.subTest(role=role):
                prompt = make_prompt({"role": role})
                self.assertNotIn("dims_required", prompt)
                self.assertEqual(dimensions in prompt, role in ("CLAIM_SECTION", "BIND_FOREST"))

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
