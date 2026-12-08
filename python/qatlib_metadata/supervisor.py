"""Persistent, single-writer Metadata v4 background supervisor."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .collect import ResultValidationError, accept_result, load_task, parse_result, validate_task_result
from .dispatch import (
    BULK_MODEL,
    BULK_NATIVE_MODEL,
    choose_model,
    collect_swarm_receipts,
    group_swarm_tasks,
    launch_swarm,
    launch_worker,
    select_route,
)
from .sources import sha256_file, write_json_atomic
from .tasks import TASK_SCHEMA, _input_digest, connect, verify_bundle_input


SWARM_TEMPLATE = """你是 Kimi AgentSwarm 原生调度的一个 deepseek-flash 子任务。{{item}} 是唯一分配的隔离任务目录。读取该目录 task.json、prompt.txt 及其明确列出的内容。严格执行 prompt.txt 的共同规则与角色任务，只处理该 task_id；不得读取其他任务目录、改源材料或 seed、修改仓库、触发其他 Agent 或主动访问其他外部服务。输出传输覆盖 prompt.txt 中的最终回答输出 JSON：把符合角色合同的单个严格 JSON 对象写入 task.json 指定的本任务 attempts/<attempt>/result.json 文件；不得写入其他路径。完成后最终回答仅简要报告本任务 result 文件已写入或具体阻塞，不在话术里重复 JSON。主 Collector 负责验收、分配正式 ID 和合并。\n"""


@dataclass
class WorkerJob:
    worker_id: str
    task: dict[str, Any]
    process: subprocess.Popen
    result_path: Path
    command: list[str]
    log_path: Path
    batch_id: str | None = None


@dataclass
class SwarmJob:
    batch_id: str
    tasks: list[dict[str, Any]]
    process: subprocess.Popen
    run_dir: Path
    items_file: Path
    command: list[str]
    log_path: Path


def _process_identity(pid: int) -> str:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return stat.rsplit(")", 1)[-1].strip()
    except OSError:
        return "unknown"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _decode_output(process: subprocess.Popen) -> tuple[bytes, bytes]:
    try:
        stdout, stderr = process.communicate(timeout=0.1)
        return stdout or b"", stderr or b""
    except subprocess.TimeoutExpired:
        return b"", b""


class Supervisor:
    def __init__(
        self,
        queue: str | Path,
        *,
        skill_dir: str | Path,
        rate: str = "normal",
        bulk_model: str = BULK_MODEL,
        bulk_threshold: int = 16,
        swarm_items: int = 128,
        allow_direct_bulk: bool = False,
        runner: str | Path | None = None,
        run_id: str | None = None,
        lock_fd: int | None = None,
    ) -> None:
        self.queue_path = Path(queue).resolve()
        self.root = self.queue_path.parent
        self.skill_dir = Path(skill_dir).resolve()
        self.rate = rate
        self.bulk_model = bulk_model
        self.bulk_threshold = bulk_threshold
        self.swarm_items = swarm_items
        self.allow_direct_bulk = allow_direct_bulk
        self.runner = Path(runner).resolve() if runner else self.skill_dir / "scripts" / "dispatch.py"
        self.run_id = run_id or str(uuid.uuid4())
        self.connection = connect(self.queue_path)
        self.jobs: list[WorkerJob | SwarmJob] = []
        self.lock_descriptor: int | None = lock_fd
        self.route_state: dict[str, Any] = {}
        self.stopping = False
        self.quota_last_refresh = 0.0
        self.results_dir = self.root / "results"
        self.logs_dir = self.root / "logs"
        self.swarm_dir = self.root / "swarm"
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.swarm_dir.mkdir(parents=True, exist_ok=True)
        with self.connection:
            self.connection.executescript(TASK_SCHEMA)
            self.connection.execute(
                "INSERT OR IGNORE INTO supervisor(id, status, drain_requested) VALUES (1, 'stopped', 0)"
            )
            row = self.connection.execute("SELECT route_state FROM supervisor WHERE id=1").fetchone()
            if row and row["route_state"]:
                self.route_state = json.loads(row["route_state"])

    def acquire_lock(self) -> bool:
        if self.lock_descriptor is not None:return True
        lock_path = self.root / "supervisor.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.lock_descriptor = descriptor
            return True
        except BlockingIOError:
            os.close(descriptor)
            return False

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
        if self.lock_descriptor is not None:
            fcntl.flock(self.lock_descriptor, fcntl.LOCK_UN)
            os.close(self.lock_descriptor)
            self.lock_descriptor = None

    def _heartbeat(self, status: str = "running") -> None:
        timestamp = time.time()
        write_json_atomic(self.root / "heartbeat.json", {"pid": os.getpid(), "heartbeat": timestamp, "status": status})
        with self.connection:
            self.connection.execute(
                """
                UPDATE supervisor
                SET run_id=?, pid=?, process_identity=?, heartbeat=?, status=?, route_state=?
                WHERE id=1
                """,
                (
                    self.run_id,
                    os.getpid(),
                    _process_identity(os.getpid()),
                    _now(),
                    status,
                    json.dumps(self.route_state, sort_keys=True),
                ),
            )

    def _event(self, event: str, task_id: str | None = None, batch_id: str | None = None, payload: dict[str, Any] | None = None) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO events(task_id, batch_id, event, payload) VALUES (?, ?, ?, ?)",
                (task_id, batch_id, event, json.dumps(payload or {}, sort_keys=True)),
            )

    def _set_task_status(self, task: dict[str, Any], status: str, error: str | None = None) -> None:
        with self.connection:
            self.connection.execute(
                "UPDATE tasks SET status=?, last_error=?, updated_at=? WHERE task_id=?",
                (status, error, _now(), task["task_id"]),
            )

    def _record_worker(self, worker_id: str, task: dict[str, Any], process: subprocess.Popen, command: list[str], result_path: Path) -> None:
        with self.connection:
            self.connection.execute(
                """
                INSERT OR REPLACE INTO workers(
                  worker_id, task_id, pid, process_identity, command, input_sha256, result_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    worker_id,
                    task["task_id"],
                    process.pid,
                    _process_identity(process.pid),
                    json.dumps(command, sort_keys=True),
                    task["input_sha256"],
                    str(result_path),
                ),
            )

    def _record_batch(self, job: SwarmJob) -> None:
        with self.connection:
            self.connection.execute(
                """
                INSERT OR REPLACE INTO batches(
                  batch_id, items, model, run_dir, receipt_path, status
                ) VALUES (?, ?, ?, ?, ?, 'running')
                """,
                (
                    job.batch_id,
                    json.dumps([task["task_id"] for task in job.tasks], sort_keys=True),
                    self.bulk_model,
                    str(job.run_dir),
                    str(job.run_dir / "receipt.json"),
                ),
            )

    def _mark_worker_end(self, job: WorkerJob, returncode: int) -> None:
        with self.connection:
            self.connection.execute(
                "UPDATE workers SET ended_at=?, returncode=? WHERE worker_id=?",
                (_now(), returncode, job.worker_id),
            )

    def _mark_batch_end(self, job: SwarmJob, returncode: int, status: str) -> None:
        with self.connection:
            self.connection.execute(
                "UPDATE batches SET ended_at=?, returncode=?, status=? WHERE batch_id=?",
                (_now(), returncode, status, job.batch_id),
            )

    def _ready_tasks(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """
            SELECT * FROM tasks
            WHERE status IN ('ready', 'retry')
            ORDER BY priority ASC, task_id ASC
            """
        ).fetchall()
        tasks = []
        for row in rows:
            task = dict(row)
            for key in ("dependencies", "expected_fqns", "sections_required", "dims_required", "fields_required", "unit_ids_required"):
                task[key] = json.loads(task[key])
            dependencies = task["dependencies"]
            if dependencies:
                placeholders = ",".join("?" for _ in dependencies)
                pending = self.connection.execute(
                    f"SELECT COUNT(*) FROM tasks WHERE task_id IN ({placeholders}) AND status != 'accepted'",
                    dependencies,
                ).fetchone()[0]
                if pending:
                    continue
            if task["max_attempts"] and task["attempt"] >= task["max_attempts"]:
                self._set_task_status(task, "blocked", "maximum attempts reached")
                continue
            tasks.append(task)
        return tasks

    def _launch_normal(self, task: dict[str, Any]) -> None:
        attempt = int(task["attempt"]) + 1
        result_path = Path(task["task_dir"]) / "attempts" / str(attempt) / "result.json"
        result_path.parent.mkdir(parents=True, exist_ok=True)
        task_file = Path(task["task_dir"]) / "task.json"
        task_data = json.loads(task_file.read_text(encoding="utf-8"))
        task_data["attempt"] = attempt
        task_data["result_path"] = str(result_path)
        task_data["output_file"] = f"attempts/{attempt}/result.json"
        write_json_atomic(task_file, task_data)
        model = choose_model(task["role"], plan=self.rate)
        worker_id = f"{task['task_id']}:attempt-{attempt}"
        with self.connection:
            self.connection.execute(
                "UPDATE tasks SET status='running', attempt=?, result_path=?, updated_at=? WHERE task_id=?",
                (attempt, str(result_path), _now(), task["task_id"]),
            )
        process = launch_worker(
            task,
            runner=self.runner,
            model=model,
            output=result_path,
            rate=self.rate,
            log_path=self.logs_dir / f"{worker_id.replace(':', '-')}.log",
        )
        task["attempt"] = attempt
        task["result_path"] = str(result_path)
        log_path = self.logs_dir / f"{worker_id.replace(':', '-')}.log"
        job = WorkerJob(worker_id, task, process, result_path, process.args, log_path)
        self.jobs.append(job)
        self._record_worker(worker_id, task, process, process.args, result_path)
        self._event("launch", task["task_id"], payload={"worker_id": worker_id, "pid": process.pid, "route": "flexgate"})

    def _launch_swarm_batch(self, tasks: list[dict[str, Any]]) -> None:
        batch_id = f"swarm-{time.time_ns()}"
        batch_dir = self.swarm_dir / batch_id
        batch_dir.mkdir(parents=True, exist_ok=True)
        run_dir = batch_dir / "native"
        items_file = batch_dir / "items.json"
        template_file = batch_dir / "swarm-wrapper.txt"
        write_json_atomic(items_file, [task["task_dir"] for task in tasks])
        template_file.write_text(SWARM_TEMPLATE, encoding="utf-8")
        for task in tasks:
            attempt = int(task["attempt"]) + 1
            result_path = Path(task["task_dir"]) / "attempts" / str(attempt) / "result.json"
            task_file = Path(task["task_dir"]) / "task.json"
            task_data = json.loads(task_file.read_text(encoding="utf-8"))
            task_data["attempt"] = attempt
            task_data["result_path"] = str(result_path)
            task_data["output_file"] = f"attempts/{attempt}/result.json"
            result_path.parent.mkdir(parents=True,exist_ok=True)
            write_json_atomic(task_file, task_data)
            with self.connection:
                self.connection.execute(
                    "UPDATE tasks SET status='running', attempt=?, result_path=?, updated_at=? WHERE task_id=?",
                    (attempt, str(result_path), _now(), task["task_id"]),
                )
            task["attempt"] = attempt
            task["result_path"] = str(result_path)
        process = launch_swarm(
            tasks,
            runner=self.runner,
            items_file=items_file,
            template_file=template_file,
            run_dir=run_dir,
            model=self.bulk_model,
            cwd=self.root,
            log_path=self.logs_dir / f"{batch_id}.log",
        )
        job = SwarmJob(batch_id, tasks, process, run_dir, items_file, process.args, self.logs_dir / f"{batch_id}.log")
        self.jobs.append(job)
        self._record_batch(job)
        self._event("launch", batch_id=batch_id, payload={"pid": process.pid, "items": len(tasks)})

    def _accept(self, task: dict[str, Any], result_path: Path) -> bool:
        if not result_path.exists():
            self._set_task_status(task, "retry", f"missing result: {result_path}")
            self._event("retry", task["task_id"], payload={"reason": "missing result"})
            return False
        try:
            result = parse_result(result_path)
            validate_task_result(task, result)
        except (ResultValidationError, OSError) as error:
            self._set_task_status(task, "retry", str(error))
            self._event("retry", task["task_id"], payload={"reason": str(error)})
            return False
        try:
            accept_result(task, result_path, self.results_dir, self.connection)
        except (ValueError,OSError,KeyError,TypeError) as error:
            self._set_task_status(task,"retry",str(error))
            self._event("retry",task["task_id"],payload={"reason":str(error)})
            return False
        return True

    def _poll_normal(self, job: WorkerJob) -> bool:
        returncode = job.process.poll()
        if returncode is None:
            return False
        stdout, stderr = _decode_output(job.process)
        self._mark_worker_end(job, returncode)
        self.quota_last_refresh = 0.0
        if returncode == 3:
            self.route_state["flexgate"] = {
                "paused": True,
                "reason": (stderr or stdout).decode("utf-8", "replace").strip() or "quota or service limit",
            }
            self._set_task_status(job.task, "retry", "route paused")
        elif returncode == 2:
            self._set_task_status(job.task, "blocked", (stderr or stdout).decode("utf-8", "replace").strip() or "configuration error")
            self._event("blocked", job.task["task_id"], payload={"returncode": 2})
        elif returncode == 1:
            if not self._accept(job.task, job.result_path):
                self._event("retry", job.task["task_id"], payload={"returncode": 1})
        elif returncode == 0:
            if not self._accept(job.task, job.result_path):
                self._event("retry", job.task["task_id"], payload={"returncode": 0})
        else:
            self._set_task_status(job.task, "retry", f"worker exited {returncode}")
        return True

    def _poll_swarm(self, job: SwarmJob) -> bool:
        returncode = job.process.poll()
        if returncode is None:
            return False
        stdout, stderr = _decode_output(job.process)
        receipt = collect_swarm_receipts(job.run_dir, allow_fixture=self.runner.name!="dispatch.py")
        native_valid = receipt["status"] == "valid"
        if returncode == 3:
            self.route_state["swarm"] = {
                "paused": True,
                "reason": (stderr or stdout).decode("utf-8", "replace").strip() or "service limit",
            }
            eligible=set(receipt.get("eligible_items",[])) if native_valid else set()
            for task in job.tasks:
                if str(Path(task["task_dir"]).resolve()) in eligible:
                    self._accept(task,Path(task["result_path"]))
                else:self._set_task_status(task, "retry", "swarm route paused")
            self._mark_batch_end(job,returncode,"paused")
        elif not native_valid:
            for task in job.tasks:
                self._set_task_status(task, "blocked", f"invalid native receipt: {receipt['status']}")
            self._mark_batch_end(job, returncode, "blocked")
            self._event("blocked", batch_id=job.batch_id, payload=receipt)
        else:
            accepted = 0
            eligible=receipt.get("eligible_items")
            for task in job.tasks:
                if eligible is not None and str(Path(task["task_dir"]).resolve()) not in eligible:
                    self._set_task_status(task,"retry","native item not completed or unverified")
                    continue
                if self._accept(task, Path(task["result_path"])):
                    accepted += 1
            self._mark_batch_end(job, returncode, "completed")
            self._event("swarm_collected", batch_id=job.batch_id, payload={"accepted": accepted, "total": len(job.tasks)})
        return True

    def poll_workers(self) -> list[dict[str, Any]]:
        completed = []
        remaining = []
        for job in self.jobs:
            if isinstance(job, WorkerJob):
                if self._poll_normal(job):
                    completed.append({"worker_id": job.worker_id, "batch_id": None})
                else:
                    remaining.append(job)
            elif self._poll_swarm(job):
                completed.append({"worker_id": job.batch_id, "batch_id": job.batch_id})
            else:
                remaining.append(job)
        self.jobs = remaining
        return completed

    def _ingest_bundle(self, path: Path) -> None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            self._event("inbox_error", payload={"path": str(path), "error": str(error)})
            return
        if isinstance(data.get("path"), str):
            bundle_root = Path(data["path"])
            if bundle_root.is_file():
                task_files = [bundle_root]
            else:
                task_files = sorted((bundle_root / "tasks").glob("*/task.json"))
            records = [json.loads(task_file.read_text(encoding="utf-8")) for task_file in task_files]
        elif isinstance(data.get("tasks"), list):
            records = data["tasks"]
        else:
            records = [data]
        for record in records:
            if not isinstance(record, dict) or not record.get("task_id"):
                self._event("inbox_error", payload={"path": str(path), "error": "invalid task record"})
                continue
            task_dir = Path(record.get("task_dir", Path(path).parent / "tasks" / record["task_id"]))
            task_file = task_dir / "task.json"
            if not task_file.exists():
                self._event("inbox_error", record["task_id"], payload={"error": "task.json is missing"})
                continue
            frozen = json.loads(task_file.read_text(encoding="utf-8"))
            if frozen.get("input_sha256") != record.get("input_sha256"):
                self._event("inbox_error", record["task_id"], payload={"error": "input digest mismatch"})
                continue
            input_paths = [task_dir / name for name in frozen.get("input_files",("seed.json", "declarations.jsonl", "source.txt", "prompt.txt"))]
            existing = [item for item in input_paths if item.exists()]
            digest = verify_bundle_input(task_dir,frozen) if "input_files" in frozen else _input_digest(existing)
            if digest != record.get("input_sha256"):
                self._event("inbox_error", record["task_id"], payload={"error": "task input changed"})
                continue
            with self.connection:
                self.connection.execute(
                    """
                    INSERT OR IGNORE INTO tasks(
                      task_id, role, task_dir, priority, critical, status, max_attempts,
                      dependencies, input_sha256, expected_fqns, sections_required,
                      dims_required, fields_required, unit_ids_required
                    ) VALUES (?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        frozen["task_id"],
                        frozen.get("role", "PAPER_FILL"),
                        str(task_dir),
                        int(frozen.get("priority", 100)),
                        int(frozen.get("critical", 1)),
                        int(frozen.get("max_attempts", 0)),
                        json.dumps(frozen.get("dependencies", []), sort_keys=True),
                        frozen["input_sha256"],
                        json.dumps(frozen.get("expected_fqns", []), sort_keys=True),
                        json.dumps(frozen.get("sections_required", []), sort_keys=True),
                        json.dumps(frozen.get("dims_required", []), sort_keys=True),
                        json.dumps(frozen.get("fields_required", []), sort_keys=True),
                        json.dumps(frozen.get("unit_ids_required", []), sort_keys=True),
                    ),
                )
        path.unlink()

    def ingest_inbox(self) -> int:
        inbox = self.root / "inbox"
        if not inbox.exists():
            return 0
        count = 0
        for path in sorted(inbox.glob("*.json")):
            self._ingest_bundle(path)
            count += 1
        return count

    def resume_queue(self) -> None:
        rows = self.connection.execute("SELECT task_id, result_path FROM tasks WHERE status='running'").fetchall()
        for row in rows:
            task = load_task(self.connection, row["task_id"])
            result_path = Path(row["result_path"]) if row["result_path"] else None
            if result_path and result_path.exists():
                if self._accept(task, result_path):
                    continue
            self._set_task_status(task, "retry", "supervisor resumed without active worker")
        with self.connection:
            self.connection.execute("UPDATE workers SET ended_at=? WHERE ended_at IS NULL", (_now(),))
            self.connection.execute("UPDATE batches SET status='interrupted', ended_at=? WHERE status='running'", (_now(),))

    def pause_route(self, route: str, reason: str = "manual pause") -> None:
        self.route_state[route] = {"paused": True, "reason": reason}
        self._heartbeat()

    def resume_route(self, route: str) -> None:
        self.route_state.pop(route, None)
        self._heartbeat()

    def _admit(self) -> None:
        self._refresh_quota()
        ready = self._ready_tasks()
        if not ready:
            return
        route = select_route(ready, threshold=self.bulk_threshold, allow_direct_bulk=self.allow_direct_bulk)
        if route == "swarm":
            if self.route_state.get("swarm", {}).get("paused"):
                return
            for batch in group_swarm_tasks(ready, self.swarm_items):
                self._launch_swarm_batch(batch)
            return
        if self.route_state.get("flexgate", {}).get("paused"):
            return
        available = max(0, int(self.route_state.get("flexgate", {}).get("available_slots", 2)))
        for task in ready[:available]:
            self._launch_normal(task)
            self.route_state.setdefault("flexgate", {})["available_slots"] = max(0, available - 1)
            available -= 1

    def _refresh_quota(self) -> None:
        panel_script = self.skill_dir / "scripts" / "quota_panel.py"
        if not panel_script.exists():
            self.route_state.setdefault("flexgate", {}).setdefault("available_slots", 2)
            return
        if time.monotonic() - self.quota_last_refresh < 300:
            return
        self.quota_last_refresh = time.monotonic()
        try:
            from .dispatch import refresh_slots
            panel = refresh_slots(self.skill_dir, rate=self.rate)
            if panel.get("returncode") == 3:
                self.route_state["flexgate"] = {"paused": True, "reason": "quota panel returned exit 3"}
            elif panel.get("returncode") == 2:
                self.route_state["flexgate"] = {"paused": True, "reason": "quota panel configuration error"}
            else:
                self.route_state["flexgate"] = {
                    "available_slots": max(0, int(panel.get("available_slots", 0))),
                    "refreshed_at": _now(),
                }
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            self.route_state["flexgate"] = {"paused": True, "reason": f"quota refresh failed: {error}"}

    def run_once(self) -> bool:
        self.ingest_inbox()
        self.poll_workers()
        drain_file = self.root / "stop-drain.json"
        if drain_file.exists():
            self.stopping = True
            with self.connection:
                self.connection.execute("UPDATE supervisor SET drain_requested=1 WHERE id=1")
        if not self.stopping:
            self._admit()
        self._heartbeat("draining" if self.stopping else "running")
        return not (self.stopping and not self.jobs)

    def run(self, *, idle_sleep: float = 0.05, max_cycles: int | None = None) -> None:
        if not self.acquire_lock():
            raise RuntimeError("another supervisor owns this queue")
        try:
            self.resume_queue()
            self._heartbeat("running")
            cycles = 0
            while True:
                if not self.run_once():
                    break
                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    break
                # Poll background handles without spinning while agents run.
                time.sleep(idle_sleep)
            self._heartbeat("stopped")
        finally:
            self.close()


def supervise(
    queue: str | Path,
    *,
    skill_dir: str | Path,
    rate: str = "normal",
    bulk_model: str = BULK_MODEL,
    bulk_threshold: int = 16,
    swarm_items: int = 128,
    allow_direct_bulk: bool = False,
    runner: str | Path | None = None,
    run_id: str | None = None,
    lock_fd: int | None = None,
) -> None:
    Supervisor(
        queue,
        skill_dir=skill_dir,
        rate=rate,
        bulk_model=bulk_model,
        bulk_threshold=bulk_threshold,
        swarm_items=swarm_items,
        allow_direct_bulk=allow_direct_bulk,
        runner=runner,
        run_id=run_id,
        lock_fd=lock_fd,
    ).run()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", required=True)
    parser.add_argument("--skill-dir", default=".")
    parser.add_argument("--rate", default="normal")
    parser.add_argument("--bulk-model", default=BULK_MODEL)
    parser.add_argument("--bulk-threshold", type=int, default=16)
    parser.add_argument("--swarm-items", type=int, default=128)
    parser.add_argument("--allow-direct-bulk", action="store_true")
    parser.add_argument("--runner", help="test-only fake runner; production uses the fixed skill entry")
    parser.add_argument("--run-id")
    parser.add_argument("--lock-fd",type=int)
    args = parser.parse_args(argv)
    supervise(
        args.queue,
        skill_dir=args.skill_dir,
        rate=args.rate,
        bulk_model=args.bulk_model,
        bulk_threshold=args.bulk_threshold,
        swarm_items=args.swarm_items,
        allow_direct_bulk=args.allow_direct_bulk,
        runner=args.runner,
        run_id=args.run_id,
        lock_fd=args.lock_fd,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
