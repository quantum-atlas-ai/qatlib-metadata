"""Foreground queue control and deterministic model routing for Metadata v4."""

from __future__ import annotations

import argparse
import fcntl
import re
import html
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

from .sources import write_json_atomic
from .tasks import TASK_SCHEMA, connect


PACKAGE_PYTHON = Path(__file__).resolve().parents[1]
BULK_MODEL = "deepseek-flash"
BULK_NATIVE_MODEL = "deepseek-official/deepseek-flash"
ORDINARY_MODELS = ("glm-5.3", "glm-5.4", "k3.1-pro", "MiniMax-M4")


def _queue_root(queue: str | Path) -> Path:
    return Path(queue).resolve().parent


def _process_identity(pid):
    try:
        parts=Path(f"/proc/{pid}/stat").read_text().split(") ",1)[1].split()
        return None if parts[0]=="Z" else parts[19]
    except (OSError,IndexError):
        return None

def _process_alive(pid: int | None, identity=None) -> bool:
    if not pid or pid <= 1:return False
    actual=_process_identity(pid)
    return actual is not None and (identity is None or actual==identity)


def _acquire_supervisor_lock(root: Path) -> int | None:
    lock_path = root / "supervisor.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return descriptor
    except BlockingIOError:
        os.close(descriptor)
        return None


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _ensure_database(queue: str | Path) -> None:
    connection = connect(queue)
    try:
        with connection:
            connection.executescript(TASK_SCHEMA)
            connection.execute(
                "INSERT OR IGNORE INTO supervisor(id, status, drain_requested) VALUES (1, 'stopped', 0)"
            )
    finally:
        connection.close()


def _runner_command(runner: str | Path, arguments: list[str]) -> list[str]:
    path = Path(runner)
    if path.suffix == ".py" or not os.access(path, os.X_OK):
        return [sys.executable, str(path), *arguments]
    return [str(path), *arguments]


def start_background(
    queue: str | Path,
    *,
    skill_dir: str | Path,
    rate: str = "normal",
    bulk_model: str = BULK_MODEL,
    bulk_threshold: int = 16,
    swarm_items: int = 128,
    allow_direct_bulk: bool = False,
    runner: str | Path | None = None,
) -> dict[str, Any]:
    """Start a detached, project-local supervisor and return immediately."""

    if bulk_model != BULK_MODEL:
        raise ValueError(f"bulk route is authorized only for {BULK_MODEL}")
    if not 2 <= swarm_items <= 128:
        raise ValueError("swarm batch size must be between 2 and 128")

    queue_path = Path(queue).resolve()
    root = _queue_root(queue_path)
    root.mkdir(parents=True, exist_ok=True)
    if not queue_path.exists():
        raise FileNotFoundError(f"queue does not exist: {queue_path}")
    lock = _acquire_supervisor_lock(root)
    if lock is None:
        metadata = _read_json(root / "supervisor.json")
        if _process_alive(metadata.get("pid"),metadata.get("process_identity")):
            return {
                "status": "already_running",
                "run_id": metadata.get("run_id"),
                "pid": metadata.get("pid"),
                "queue": str(queue_path),
                "already_running": True,
            }
        return {"status": "stale_lock", "queue": str(queue_path), "already_running": False}

    try:
        run_id = str(uuid.uuid4())
        logs = root / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        log_path = logs / "supervisor.log"
        log_file = log_path.open("a", encoding="utf-8")
        command = [
            sys.executable,
            "-m",
            "qatlib_metadata.supervisor",
            "--run-id",
            run_id,
            "--lock-fd", str(lock),
            "--queue",
            str(queue_path),
            "--skill-dir",
            str(Path(skill_dir).resolve()),
            "--rate",
            rate,
            "--bulk-model",
            bulk_model,
            "--bulk-threshold",
            str(bulk_threshold),
            "--swarm-items",
            str(swarm_items),
        ]
        if allow_direct_bulk:
            command.append("--allow-direct-bulk")
        if runner:
            command.extend(["--runner", str(Path(runner).resolve())])
        environment = os.environ.copy()
        python_path = str(PACKAGE_PYTHON)
        if environment.get("PYTHONPATH"):
            python_path = f"{python_path}{os.pathsep}{environment['PYTHONPATH']}"
        environment["PYTHONPATH"] = python_path
        process = subprocess.Popen(
            command,
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
            pass_fds=(lock,),
            env=environment,
        )
        log_file.close()
        metadata = {
            "run_id": run_id,
            "pid": process.pid,
            "process_identity": _process_identity(process.pid),
            "queue": str(queue_path),
            "started_at": time.time(),
            "command": command,
            "background": True,
        }
        write_json_atomic(root / "supervisor.json", metadata)
        return {
            "status": "started",
            "run_id": run_id,
            "pid": process.pid,
            "queue": str(queue_path),
            "log": str(log_path),
            "already_running": False,
        }
    finally:
        # The inherited file description keeps the lock in the child.
        os.close(lock)


def read_status(queue: str | Path) -> dict[str, Any]:
    """Return an immediate read-only queue snapshot without waiting for workers."""

    queue_path = Path(queue).resolve()
    root = _queue_root(queue_path)
    if not queue_path.exists():
        return {"status": "missing_queue", "queue": str(queue_path), "counts": {}}
    connection = connect(queue_path, readonly=True)
    try:
        counts = {
            row["status"]: row["quantity"]
            for row in connection.execute("SELECT status, COUNT(*) AS quantity FROM tasks GROUP BY status")
        }
        supervisor_row = connection.execute("SELECT * FROM supervisor WHERE id=1").fetchone()
        workers = connection.execute(
            "SELECT worker_id, task_id, batch_id, pid, command, started_at FROM workers WHERE ended_at IS NULL ORDER BY id"
        ).fetchall()
        batches = connection.execute(
            "SELECT batch_id, model, status, run_dir FROM batches WHERE status='running' ORDER BY started_at"
        ).fetchall()
        errors = connection.execute(
            "SELECT task_id, event, payload FROM events WHERE event IN ('retry', 'blocked', 'error') ORDER BY id DESC LIMIT 10"
        ).fetchall()
    finally:
        connection.close()
    metadata = _read_json(root / "supervisor.json")
    heartbeat = _read_json(root / "heartbeat.json")
    drain = (root / "stop-drain.json").exists()
    alive = _process_alive(metadata.get("pid"),metadata.get("process_identity"))
    return {
        "status": "running" if alive else ("draining" if drain else "stopped"),
        "run_id": metadata.get("run_id"),
        "supervisor": {"pid": metadata.get("pid"), "alive": alive, "heartbeat": heartbeat.get("heartbeat")},
        "counts": {key: counts.get(key, 0) for key in ("ready", "running", "accepted", "retry", "blocked")},
        "workers": [dict(row) for row in workers],
        "swarm_batches": [dict(row) for row in batches],
        "drain_requested": drain,
        "route_state": json.loads(supervisor_row["route_state"]) if supervisor_row and supervisor_row["route_state"] else {},
        "recent_events": [dict(row) for row in errors],
        "queue": str(queue_path),
    }


def enqueue_bundle(queue: str | Path, bundle: str | Path) -> dict[str, Any]:
    """Submit a prepared task bundle through an atomic foreground inbox."""

    queue_path = Path(queue).resolve()
    inbox = _queue_root(queue_path) / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    bundle_path = Path(bundle)
    data = json.loads(bundle_path.read_text(encoding="utf-8")) if bundle_path.exists() else {"path": str(bundle_path.resolve())}
    descriptor, temporary = tempfile.mkstemp(prefix="bundle-", suffix=".json", dir=str(inbox))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        final = inbox / f"{time.time_ns()}-{Path(bundle).name}.json"
        os.replace(temporary, final)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {"status": "queued", "inbox_path": str(final), "queue": str(queue_path)}


def resume_background(
    queue: str | Path,
    *,
    skill_dir: str | Path,
    rate: str = "normal",
    bulk_model: str = BULK_MODEL,
    bulk_threshold: int = 16,
    swarm_items: int = 128,
    allow_direct_bulk: bool = False,
    runner: str | Path | None = None,
) -> dict[str, Any]:
    result = start_background(
        queue,
        skill_dir=skill_dir,
        rate=rate,
        bulk_model=bulk_model,
        bulk_threshold=bulk_threshold,
        swarm_items=swarm_items,
        allow_direct_bulk=allow_direct_bulk,
        runner=runner,
    )
    result["action"] = "resume"
    return result


def request_drain(queue: str | Path) -> dict[str, Any]:
    """Request graceful drain; never terminate an in-flight task by default."""

    root = _queue_root(queue)
    root.mkdir(parents=True, exist_ok=True)
    path = root / "stop-drain.json"
    write_json_atomic(path, {"requested_at": time.time(), "mode": "drain"})
    return {"status": "drain_requested", "control_file": str(path)}


def select_route(ready: list[dict[str, Any]], *, threshold: int = 16, allow_direct_bulk: bool = False) -> str:
    if len(ready) >= max(2, threshold) and allow_direct_bulk:
        return "swarm"
    return "flexgate"


def group_swarm_tasks(ready: list[dict[str, Any]], batch_size: int = 128) -> list[list[dict[str, Any]]]:
    if not 2 <= batch_size <= 128:
        raise ValueError("Swarm batch size must be between 2 and 128")
    return [ready[index : index + batch_size] for index in range(0, len(ready), batch_size)]


def choose_model(role: str, *, plan: str = "normal") -> str:
    role = role.upper()
    if role in {"ENG_CORE", "ENG_DEV"}:
        return "glm-5.4" if plan == "normal" else "glm-5.3"
    if role in {"ENG_INDEX", "ENG_QUEUE"}:
        return "glm-5.3" if plan == "normal" else "k3.1-pro"
    if role in {"ENG_SITE", "ENG_EXPORT"}:
        return "glm-5.3" if plan == "normal" else "MiniMax-M4"
    return "glm-5.4"


def refresh_slots(skill_dir: str | Path, *, rate: str = "normal", timeout: float = 15.0) -> dict[str, Any]:
    """Refresh the fixed FlexGate quota panel; never expose credentials."""

    script = Path(skill_dir) / "scripts" / "quota_panel.py"
    if not script.exists():
        return {"status": "unavailable", "reason": "quota panel is not present", "available_slots": 0}
    completed = subprocess.run(
        [sys.executable, str(script), rate, "--json"],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError:
        data = {"status": "invalid", "stdout": completed.stdout, "returncode": completed.returncode}
    data["returncode"] = completed.returncode
    data["stderr"] = completed.stderr
    return data


def launch_worker(
    task: dict[str, Any],
    *,
    runner: str | Path,
    model: str,
    output: str | Path,
    rate: str = "normal",
    log_path: str | Path | None = None,
) -> subprocess.Popen:
    command = _runner_command(
        Path(runner).resolve(),
        [
        "run",
        "--rate",
        rate,
        "--model",
        model,
        "--cwd",
        str(Path(task["task_dir"]).resolve()),
        "--output",
        str(Path(output).resolve()),
        "-",
        ],
    )
    log_file = Path(log_path).open("ab") if log_path else None
    prompt_file = (Path(task["task_dir"]) / "prompt.txt").open("rb")
    try:
        return subprocess.Popen(
            command,
            stdin=prompt_file,
            stdout=log_file or subprocess.PIPE,
            stderr=subprocess.STDOUT if log_file else subprocess.PIPE,
            start_new_session=True,
        )
    finally:
        prompt_file.close()
        if log_file is not None:log_file.close()


def launch_swarm(
    tasks: list[dict[str, Any]],
    *,
    runner: str | Path,
    items_file: str | Path,
    template_file: str | Path,
    run_dir: str | Path,
    model: str = BULK_MODEL,
    cwd: str | Path | None = None,
    log_path: str | Path | None = None,
) -> subprocess.Popen:
    resolved_items = [str(Path(item["task_dir"]).resolve()) for item in tasks]
    if len(resolved_items) != len(set(resolved_items)):
        raise ValueError("Swarm batch contains duplicate task directories")
    if not resolved_items:
        raise ValueError("Swarm batch is empty")
    root = Path(cwd).resolve() if cwd else _queue_root(items_file)
    for item in resolved_items:
        try:
            Path(item).relative_to(root)
        except ValueError as error:
            raise ValueError(f"Swarm item escapes the run root: {item}") from error
        if not Path(item, "task.json").is_file():
            raise ValueError(f"Swarm item has no task.json: {item}")
    command = _runner_command(
        Path(runner).resolve(),
        [
        "swarm",
        "--model",
        model,
        "--allow-direct",
        "--cwd",
        str(Path(cwd).resolve() if cwd else _queue_root(items_file)),
        "--items-file",
        str(Path(items_file).resolve()),
        "--prompt-template-file",
        str(Path(template_file).resolve()),
        "--run-dir",
        str(Path(run_dir).resolve()),
        ],
    )
    log_file = Path(log_path).open("ab") if log_path else None
    try:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log_file or subprocess.PIPE,
            stderr=subprocess.STDOUT if log_file else subprocess.PIPE,
        )
    finally:
        if log_file is not None:
            log_file.close()


def collect_swarm_receipts(run_dir: str | Path, *, allow_fixture=False) -> dict[str, Any]:
    """Verify actual Kimi skill output; never use process success alone."""
    root=Path(run_dir);summary_path=root/"summary.json"
    if summary_path.is_file():
        from .native_receipt import audit_native_swarm
        approval=root/"parent-readonly-inspection.json"
        approved=_read_json(approval).get("parent_extra_calls_sha256") if approval.is_file() else None
        partial=root/"native-dispatch-partial-review.json"
        approved_mismatch=_read_json(partial).get("item_mismatch_sha256") if partial.is_file() else None
        try:
            audit=audit_native_swarm(root,approved_parent_calls_sha256=approved,approved_item_mismatch_sha256=approved_mismatch)
        except (ValueError,OSError,KeyError,TypeError) as exc:
            return {"status":"invalid_native_evidence","reason":str(exc),"receipt_path":str(summary_path)}
        return {"status":"valid","receipt_path":str(root/"native-audit.json"),"native_model":BULK_NATIVE_MODEL,
                "eligible_items":list(audit["eligible_items"]),"items":list(audit["eligible_items"])+list(audit["failures"]),
                "completed":audit["verified_completed"]}
    if not allow_fixture:return {"status":"missing_receipt","receipt_path":str(summary_path)}
    # Explicit fake fixtures used by isolated Supervisor tests only.
    path = Path(run_dir) / "receipt.json"
    if not path.exists():
        return {"status": "missing_receipt", "receipt_path": str(path)}
    receipt = json.loads(path.read_text(encoding="utf-8"))
    native = receipt.get("native", {})
    model_ok = native.get("model") == BULK_NATIVE_MODEL
    profiles = native.get("profiles", [])
    usage = native.get("usage", [])
    models = {item.get("model") for item in profiles + usage}
    profile_ids = {item.get("task_id") for item in profiles}
    usage_ids = {item.get("task_id") for item in usage}
    item_ids = set(native.get("items", []))
    counts_match = not item_ids or (profile_ids == item_ids and usage_ids == item_ids)
    model_bound = bool(profiles) and bool(usage) and models == {BULK_NATIVE_MODEL} and counts_match
    return {
        "status": "valid" if model_ok and model_bound else "invalid_model",
        "receipt_path": str(path),
        "native_model": native.get("model"),
        "profile_count": len(profiles),
        "usage_count": len(usage),
        "bound_models": sorted(models),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def background_parser(name: str) -> argparse.ArgumentParser:
        child = subparsers.add_parser(name)
        child.add_argument("--queue", required=True)
        child.add_argument("--skill-dir", default=".")
        child.add_argument("--rate", default="normal")
        child.add_argument("--bulk-model", default=BULK_MODEL)
        child.add_argument("--bulk-threshold", type=int, default=16)
        child.add_argument("--swarm-items", type=int, default=128)
        child.add_argument("--allow-direct-bulk", action="store_true")
        child.add_argument("--runner", help="test-only fake runner; no model is called")
        child.set_defaults(action=name)
        return child

    background_parser("start")
    background_parser("resume")

    status_parser = subparsers.add_parser("status")
    status_parser.add_argument("--queue", required=True)
    status_parser.add_argument("--json", action="store_true")
    status_parser.set_defaults(action="status")

    enqueue_parser = subparsers.add_parser("enqueue")
    enqueue_parser.add_argument("--queue", required=True)
    enqueue_parser.add_argument("--bundle", required=True)
    enqueue_parser.set_defaults(action="enqueue")

    stop_parser = subparsers.add_parser("stop")
    stop_parser.add_argument("--queue", required=True)
    stop_parser.add_argument("--drain", action="store_true")
    stop_parser.set_defaults(action="stop")

    args = parser.parse_args(argv)
    if args.action == "status":
        result = read_status(args.queue)
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.action == "enqueue":
        result = enqueue_bundle(args.queue, args.bundle)
    elif args.action == "stop":
        if not args.drain:
            raise SystemExit("refusing non-drain stop; use --drain to finish active work")
        result = request_drain(args.queue)
    elif args.action == "resume":
        result = resume_background(
            args.queue,
            skill_dir=args.skill_dir,
            rate=args.rate,
            bulk_model=args.bulk_model,
            bulk_threshold=args.bulk_threshold,
            swarm_items=args.swarm_items,
            allow_direct_bulk=args.allow_direct_bulk,
            runner=args.runner,
        )
    else:
        result = start_background(
            args.queue,
            skill_dir=args.skill_dir,
            rate=args.rate,
            bulk_model=args.bulk_model,
            bulk_threshold=args.bulk_threshold,
            swarm_items=args.swarm_items,
            allow_direct_bulk=args.allow_direct_bulk,
            runner=args.runner,
        )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
