import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from qatlib_metadata.dispatch import enqueue_bundle
from qatlib_metadata.supervisor import Supervisor
from qatlib_metadata.tasks import connect, create_queue, write_task_bundle


def make_task(index, root):
    task = {
        "task_id": f"task-{index:02d}",
        "role": "PAPER_FILL",
        "input": {"seed": {"id": f"task-{index:02d}"}},
        "priority": 100,
        "critical": 1,
        "fields_required": [],
    }
    return write_task_bundle(task, root)


def write_fake_runner(path):
    path.write_text(
        """#!/usr/bin/env python3
import argparse, json, pathlib, time
parser = argparse.ArgumentParser()
parser.add_argument('mode')
parser.add_argument('--cwd')
parser.add_argument('--items-file')
parser.add_argument('--run-dir')
args, extra = parser.parse_known_args()
root = pathlib.Path(args.cwd).resolve()
def result(task):
    return {'task_id': task['task_id'], 'input_sha256': task['input_sha256'], 'status': 'ok'}
if args.mode == 'run':
    task = json.loads((pathlib.Path(args.cwd) / 'task.json').read_text())
    if (root.parent / 'slow-normal').exists():
        time.sleep(0.2)
    output = root / 'attempts' / str(task['attempt']) / 'result.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result(task)))
elif args.mode == 'swarm':
    items = json.loads(pathlib.Path(args.items_file).read_text())
    tasks = [json.loads((pathlib.Path(item) / 'task.json').read_text()) for item in items]
    if (root / 'limit-swarm').exists():
        raise SystemExit(3)
    for index, (item, task) in enumerate(zip(items, tasks)):
        if (root / 'partial-failure').exists() and index >= len(tasks) - 2:
            continue
        output = pathlib.Path(item) / 'attempts' / str(task['attempt']) / 'result.json'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result(task)))
    model = 'deepseek-official/deepseek-flash'
    receipt = {'native': {
        'model': model,
        'items': [task['task_id'] for task in tasks],
        'profiles': [{'task_id': task['task_id'], 'model': model} for task in tasks],
        'usage': [{'task_id': task['task_id'], 'model': model} for task in tasks],
    }}
    pathlib.Path(args.run_dir).mkdir(parents=True, exist_ok=True)
    (pathlib.Path(args.run_dir) / 'receipt.json').write_text(json.dumps(receipt))
""",
        encoding="utf-8",
    )
    path.chmod(0o755)


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.run_root = self.root / "run"
        self.queue = self.run_root / "queue.db"
        self.fake = self.root / "fake-runner"
        write_fake_runner(self.fake)

    def tearDown(self):
        self.temporary.cleanup()

    def make_supervisor(self, **overrides):
        arguments = {
            "skill_dir": self.root,
            "allow_direct_bulk": True,
            "runner": self.fake,
            "bulk_threshold": 16,
            "swarm_items": 128,
        }
        arguments.update(overrides)
        return Supervisor(self.queue, **arguments)

    def test_sixteen_ready_tasks_route_to_one_swarm_batch(self):
        records = [make_task(index, self.run_root) for index in range(16)]
        create_queue(records, self.queue)
        supervisor = self.make_supervisor()
        supervisor.run(max_cycles=20)
        connection = connect(self.queue, readonly=True)
        accepted = connection.execute("SELECT COUNT(*) FROM tasks WHERE status='accepted'").fetchone()[0]
        batches = connection.execute("SELECT batch_id, model, items FROM batches").fetchall()
        connection.close()
        self.assertEqual(accepted, 16)
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["model"], "deepseek-flash")
        self.assertEqual(len(json.loads(batches[0]["items"])), 16)

    def test_partial_swarm_failure_retries_only_missing_items(self):
        records = [make_task(index, self.run_root) for index in range(20)]
        create_queue(records, self.queue)
        (self.run_root / "partial-failure").write_text("yes", encoding="utf-8")
        supervisor = self.make_supervisor()
        supervisor.run(max_cycles=30)
        connection = connect(self.queue, readonly=True)
        accepted = connection.execute("SELECT COUNT(*) FROM tasks WHERE status='accepted'").fetchone()[0]
        attempts = connection.execute("SELECT task_id, attempt FROM tasks WHERE task_id IN ('task-18','task-19')").fetchall()
        connection.close()
        self.assertEqual(accepted, 20)
        self.assertTrue(all(row["attempt"] >= 2 for row in attempts))

    def test_service_limit_pauses_and_resume_continues(self):
        records = [make_task(index, self.run_root) for index in range(16)]
        create_queue(records, self.queue)
        (self.run_root / "limit-swarm").write_text("yes", encoding="utf-8")
        supervisor = self.make_supervisor()
        self.assertTrue(supervisor.acquire_lock())
        try:
            supervisor.run_once()
            deadline = time.monotonic() + 2
            while supervisor.jobs and time.monotonic() < deadline:
                supervisor.poll_workers()
                time.sleep(0.01)
            self.assertIn("swarm", supervisor.route_state)
            self.assertTrue(supervisor.route_state["swarm"]["paused"])
        finally:
            supervisor.close()
        (self.run_root / "limit-swarm").unlink()
        resumed = self.make_supervisor()
        resumed.resume_route("swarm")
        resumed.run(max_cycles=20)
        connection = connect(self.queue, readonly=True)
        accepted = connection.execute("SELECT COUNT(*) FROM tasks WHERE status='accepted'").fetchone()[0]
        connection.close()
        self.assertEqual(accepted, 16)

    def test_parallel_independent_normal_workers(self):
        records = [make_task(index, self.run_root) for index in range(2)]
        create_queue(records, self.queue)
        (self.run_root / "slow-normal").write_text("yes", encoding="utf-8")
        supervisor = self.make_supervisor(allow_direct_bulk=False)
        self.assertTrue(supervisor.acquire_lock())
        try:
            supervisor.run_once()
            self.assertEqual(len(supervisor.jobs), 2)
            self.assertNotEqual(supervisor.jobs[0].process.pid, supervisor.jobs[1].process.pid)
            deadline = time.monotonic() + 3
            while supervisor.jobs and time.monotonic() < deadline:
                supervisor.run_once()
        finally:
            supervisor.close()
        connection = connect(self.queue, readonly=True)
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM tasks WHERE status='accepted'").fetchone()[0], 2)
        connection.close()

    def test_inbox_append_and_duplicate_lock(self):
        first = self.make_supervisor()
        self.assertTrue(first.acquire_lock())
        try:
            second = self.make_supervisor()
            self.assertFalse(second.acquire_lock())
            second.close()
            record = make_task(1, self.run_root)
            bundle = self.root / "bundle.json"
            bundle.write_text(json.dumps({"tasks": [record]}), encoding="utf-8")
            enqueue_bundle(self.queue, bundle)
            self.assertEqual(first.ingest_inbox(), 1)
            connection = connect(self.queue, readonly=True)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            connection.close()
            self.assertEqual(list((self.run_root / "inbox").glob("*.json")), [])
        finally:
            first.close()

    def test_graceful_drain_and_recovery_accepts_existing_result(self):
        record = make_task(1, self.run_root)
        create_queue([record], self.queue)
        supervisor = self.make_supervisor()
        self.assertTrue(supervisor.acquire_lock())
        try:
            supervisor.run_once()
            deadline = time.monotonic() + 2
            while supervisor.jobs and time.monotonic() < deadline:
                supervisor.run_once()
            supervisor.stopping = True
            self.assertFalse(supervisor.run_once())
        finally:
            supervisor.close()
        connection = connect(self.queue)
        with connection:
            connection.execute("UPDATE tasks SET status='running', result_path=?", (str(self.run_root / "results/task-01.json"),))
        connection.close()
        result = self.run_root / "results/task-01.json"
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text(json.dumps({"task_id": "task-01", "input_sha256": record["input_sha256"], "status": "ok"}), encoding="utf-8")
        recovered = self.make_supervisor()
        recovered.resume_queue()
        recovered.close()
        connection = connect(self.queue, readonly=True)
        self.assertEqual(connection.execute("SELECT status FROM tasks WHERE task_id='task-01'").fetchone()["status"], "accepted")
        connection.close()


if __name__ == "__main__":
    unittest.main()
