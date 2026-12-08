import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from qatlib_metadata.dispatch import (
    BULK_MODEL,
    BULK_NATIVE_MODEL,
    choose_model,
    collect_swarm_receipts,
    enqueue_bundle,
    group_swarm_tasks,
    read_status,
    request_drain,
    select_route,
    start_background,
)
from qatlib_metadata.tasks import create_queue, write_task_bundle


REPO = Path(__file__).resolve().parents[2]


def make_record(task_id, task_dir):
    return {
        "task_id": task_id,
        "role": "PAPER_FILL",
        "task_dir": str(task_dir),
        "input_sha256": "0" * 64,
        "critical": 1,
    }


def write_fake_runner(path):
    path.write_text(
        """#!/usr/bin/env python3
import argparse, json, pathlib, time
parser = argparse.ArgumentParser()
parser.add_argument('mode')
parser.add_argument('--cwd')
parser.add_argument('--output')
args, extra = parser.parse_known_args()
if args.mode == 'run':
    task_file = pathlib.Path(args.cwd) / 'task.json'
    task = json.loads(task_file.read_text())
    if (pathlib.Path(args.cwd).parent.parent / 'slow').exists():
        time.sleep(0.4)
    output = pathlib.Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({'task_id': task['task_id'], 'input_sha256': task['input_sha256'], 'status': 'ok'}))
""",
        encoding="utf-8",
    )
    path.chmod(0o755)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.run_root = self.root / "run"
        self.queue = self.run_root / "queue.db"
        self.task_dir = self.run_root / "tasks" / "task-1"
        self.task_dir.mkdir(parents=True)
        (self.run_root / "slow").write_text("yes", encoding="utf-8")
        self.record = write_task_bundle({"task_id":"task-1","role":"PAPER_FILL","input":{"seed":{"id":"Test"}}, "prompt":"fixture prompt"},self.run_root)
        create_queue([self.record], self.queue)
        self.fake = self.root / "fake-runner"
        write_fake_runner(self.fake)

    def tearDown(self):
        request_drain(self.queue)
        status = read_status(self.queue)
        for _ in range(100):
            if not status.get("supervisor", {}).get("alive"):
                break
            time.sleep(0.02)
            status = read_status(self.queue)
        self.temporary.cleanup()

    def test_route_grouping_and_model_allowlist(self):
        ready = [{"task_id": str(index)} for index in range(16)]
        self.assertEqual(select_route(ready, threshold=16, allow_direct_bulk=True), "swarm")
        self.assertEqual(select_route(ready[:15], threshold=16, allow_direct_bulk=True), "flexgate")
        self.assertEqual(select_route(ready, threshold=16, allow_direct_bulk=False), "flexgate")
        self.assertEqual([len(batch) for batch in group_swarm_tasks(ready, 7)], [7, 7, 2])
        with self.assertRaises(ValueError):
            group_swarm_tasks(ready, 1)
        with self.assertRaises(ValueError):
            group_swarm_tasks(ready, 129)
        for role in ("ENG_QUEUE", "PAPER_FILL", "ENG_SITE"):
            self.assertNotEqual(choose_model(role), "glm-flash")
        self.assertEqual(BULK_MODEL, "deepseek-flash")

    def test_start_returns_fast_and_survives_foreground_exit(self):
        command = [
            sys.executable,
            str(REPO / "scripts/v4/dispatch.py"),
            "start",
            "--queue",
            str(self.queue),
            "--skill-dir",
            str(self.root),
            "--allow-direct-bulk",
            "--runner",
            str(self.fake),
        ]
        started = time.monotonic()
        completed = subprocess.run(command, cwd=str(REPO), capture_output=True, text=True, timeout=3)
        elapsed = time.monotonic() - started
        receipt = json.loads(completed.stdout)
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(receipt["status"], "started")
        self.assertLess(elapsed, 1.5)
        pid = receipt["pid"]
        for _ in range(100):
            try:
                os.kill(pid, 0)
                break
            except ProcessLookupError:
                time.sleep(0.02)
        else:
            self.fail("supervisor did not survive foreground process")
        time.sleep(0.2)
        duplicate = start_background(
            self.queue,
            skill_dir=self.root,
            allow_direct_bulk=True,
            runner=self.fake,
        )
        self.assertTrue(duplicate["already_running"])
        for _ in range(500):
            status = read_status(self.queue)
            if status["counts"].get("accepted", 0) == 1:
                break
            time.sleep(0.02)
        self.assertEqual(status["counts"].get("accepted", 0), 1)
        self.assertEqual(status["status"], "running")

    def test_status_enqueue_and_drain_are_nonblocking(self):
        started = time.monotonic()
        status = read_status(self.queue)
        self.assertLess(time.monotonic() - started, 0.1)
        self.assertEqual(status["counts"]["ready"], 1)
        bundle = self.root / "bundle.json"
        bundle.write_text(json.dumps({"tasks": [self.record]}), encoding="utf-8")
        receipt = enqueue_bundle(self.queue, bundle)
        self.assertTrue(Path(receipt["inbox_path"]).exists())
        drain = request_drain(self.queue)
        self.assertTrue(Path(drain["control_file"]).exists())

    def test_native_receipt_requires_deepseek_profile_and_usage(self):
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary)
            task_ids = ["a", "b"]
            valid = {
                "native": {
                    "model": BULK_NATIVE_MODEL,
                    "items": task_ids,
                    "profiles": [{"task_id": item, "model": BULK_NATIVE_MODEL} for item in task_ids],
                    "usage": [{"task_id": item, "model": BULK_NATIVE_MODEL} for item in task_ids],
                }
            }
            (run_dir / "receipt.json").write_text(json.dumps(valid), encoding="utf-8")
            self.assertEqual(collect_swarm_receipts(run_dir,allow_fixture=True)["status"], "valid")
            invalid = json.loads(json.dumps(valid))
            invalid["native"]["usage"][0]["model"] = "glm-flash"
            (run_dir / "receipt.json").write_text(json.dumps(invalid), encoding="utf-8")
            self.assertEqual(collect_swarm_receipts(run_dir,allow_fixture=True)["status"], "invalid_model")


if __name__ == "__main__":
    unittest.main()
