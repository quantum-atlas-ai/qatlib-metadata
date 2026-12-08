"""Deterministic v4 task planning and persistent queue schema."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Iterable

from .sources import load_json, sha256_file, write_json_atomic


TASK_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY,
  role TEXT NOT NULL,
  task_dir TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 100,
  critical INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'ready',
  attempt INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 0,
  dependencies TEXT NOT NULL DEFAULT '[]',
  input_sha256 TEXT NOT NULL,
  expected_fqns TEXT NOT NULL DEFAULT '[]',
  sections_required TEXT NOT NULL DEFAULT '[]',
  dims_required TEXT NOT NULL DEFAULT '[]',
  fields_required TEXT NOT NULL DEFAULT '[]',
  unit_ids_required TEXT NOT NULL DEFAULT '[]',
  result_path TEXT,
  last_error TEXT,
  accepted_at TEXT,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT,
  batch_id TEXT,
  event TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS supervisor (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  run_id TEXT,
  pid INTEGER,
  process_identity TEXT,
  heartbeat TEXT,
  drain_requested INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'stopped',
  route_state TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS workers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  worker_id TEXT UNIQUE,
  task_id TEXT,
  batch_id TEXT,
  pid INTEGER,
  process_identity TEXT,
  command TEXT NOT NULL,
  input_sha256 TEXT,
  result_path TEXT,
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ended_at TEXT,
  returncode INTEGER
);
CREATE TABLE IF NOT EXISTS batches (
  batch_id TEXT PRIMARY KEY,
  items TEXT NOT NULL,
  model TEXT NOT NULL,
  run_dir TEXT NOT NULL,
  receipt_path TEXT,
  status TEXT NOT NULL DEFAULT 'running',
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ended_at TEXT,
  returncode INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, priority, task_id);
CREATE INDEX IF NOT EXISTS idx_workers_active ON workers(ended_at, id);
"""


def connect(queue: str | Path, *, readonly: bool = False) -> sqlite3.Connection:
    path = Path(queue)
    if readonly:
        if not path.exists():
            raise FileNotFoundError(path)
        uri = f"file:{path.resolve()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=2.0)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=30.0)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA busy_timeout=30000")
    connection.row_factory = sqlite3.Row
    return connection


def create_queue(tasks: Iterable[dict[str, Any]], queue: str | Path) -> Path:
    """Create or extend a deterministic task ledger with duplicate task rejection."""

    connection = connect(queue)
    try:
        with connection:
            connection.executescript(TASK_SCHEMA)
            for task in tasks:
                connection.execute(
                    """
                    INSERT INTO tasks(
                      task_id, role, task_dir, priority, critical, status, max_attempts,
                      dependencies, input_sha256, expected_fqns, sections_required,
                      dims_required, fields_required, unit_ids_required
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task["task_id"],
                        task["role"],
                        task["task_dir"],
                        int(task.get("priority", 100)),
                        int(task.get("critical", 1)),
                        "ready",
                        int(task.get("max_attempts", 0)),
                        json.dumps(task.get("dependencies", []), sort_keys=True),
                        task["input_sha256"],
                        json.dumps(task.get("expected_fqns", []), sort_keys=True),
                        json.dumps(task.get("sections_required", []), sort_keys=True),
                        json.dumps(task.get("dims_required", []), sort_keys=True),
                        json.dumps(task.get("fields_required", []), sort_keys=True),
                        json.dumps(task.get("unit_ids_required", []), sort_keys=True),
                    ),
                )
    finally:
        connection.close()
    return Path(queue)


def split_sections(text: str, limit: int = 12000) -> list[dict[str, str]]:
    """Split text into stable, lossless chunks with deterministic section IDs."""

    if limit <= 0:
        raise ValueError("section limit must be positive")
    paragraphs = text.split("\n\n")
    chunks: list[str] = []
    for paragraph in paragraphs:
        if not paragraph.strip():
            continue
        if chunks and len(chunks[-1]) + len(paragraph) + 2 <= limit:
            chunks[-1] = f"{chunks[-1]}\n\n{paragraph}"
        elif len(paragraph) <= limit:
            chunks.append(paragraph)
        else:
            chunks.extend(paragraph[i : i + limit] for i in range(0, len(paragraph), limit))
    return [
        {"id": f"section-{index:03d}", "text": chunk}
        for index, chunk in enumerate(chunks, start=1)
    ]


def split_fqns(fqns: Iterable[str], limit: int = 128) -> list[list[str]]:
    if limit <= 0:
        raise ValueError("FQN limit must be positive")
    unique = sorted(set(fqns))
    return [unique[index : index + limit] for index in range(0, len(unique), limit)]


def _required_fields(seed: dict[str, Any]) -> list[str]:
    return sorted(seed.get("fields_required", seed.get("missing_fields", [])))


def plan_paper_tasks(seed: dict[str, Any], registry: dict[str, Any], source: dict[str, Any]) -> list[dict[str, Any]]:
    """Build only tasks whose complete immutable inputs are available now."""
    pid=seed["id"];remaining=sorted(set(seed.get("missing_fqns",seed.get("expected_fqns",[]))))
    fields=_required_fields(seed);dims=seed.get("dims_required",[]);errata=seed.get("errata_required",[])
    claim_complete=seed.get("claim_complete",False)
    # Historical test fixture may be a completed simple seed without wrapper.
    if "record" not in seed and not remaining and not fields and not dims:return []
    if not source.get("text"):return []
    from .common import registry_map
    if isinstance(registry.get("declarations"),dict):declarations=registry["declarations"]
    else:declarations,_=registry_map(registry)
    if set(remaining)-set(declarations):raise ValueError(f"{pid}: required FQN absent from registry")
    def task(role,number,fqns,*,ds=(),fs=(),es=(),text=None,sections=()):
        selected=sorted(set(fqns))
        evidence=set(selected)
        if role in {"PAPER_FILL","PAPER_ASSESS"}:
            evidence.update(seed.get("expected_fqns",[]))
            for grade in seed.get("old_coverage_candidates",{}).values():
                evidence.update(x["fqn"] for x in grade.get("covered_by",[]) if x.get("fqn") in declarations)
            for erratum in seed.get("old_errata_candidates",{}).values():
                evidence.update(x["fqn"] for x in erratum.get("lean_evidence",[]) if x.get("fqn") in declarations)
        if evidence-set(declarations):raise ValueError(f"{pid}: relevant actual declaration absent")
        return {"task_id":f"{pid}-{role.lower()}-{number:03d}","paper_id":pid,"role":role,"priority":100,
          "input":{"seed":seed,"registry":{"declarations":[declarations[fqn] for fqn in sorted(evidence)]},"source":{"text":source["text"] if text is None else text}},
          "source_sha256":source.get("source",{}).get("sha256",""),
          "source_text_sha256":source.get("text_sha256",""),
          "allowed_evidence_fqns":sorted(evidence),
          "expected_fqns":selected,"sections_required":list(sections),"dims_required":list(ds),"fields_required":list(fs),
          "errata_required":list(es),"claim_updates_required":seed.get("claim_updates_required",[]),
          "claim_reuse":claim_complete,"critical":1,"max_attempts":4}
    text=source["text"];large=len(text)>100000 or len(remaining)>60
    if not claim_complete and large:
        # These tasks must be collected and their c-key table frozen before
        # any BIND_FOREST task is materialized.
        return [task("CLAIM_SECTION",i,[],text=x["text"],sections=[x["id"]])
                for i,x in enumerate(split_sections(text,100000),1)]
    if claim_complete and large and remaining:
        # PAPER_ASSESS is enqueued after these outputs have been merged.
        return [task("BIND_FOREST",i,chunk) for i,chunk in enumerate(split_fqns(remaining,60),1)]
    if not remaining and not fields and not dims and not errata and claim_complete:return []
    if not remaining and claim_complete:
        return [task("PAPER_ASSESS",1,[],ds=dims,fs=fields,es=errata)]
    sections=["whole-paper"] if not claim_complete else ["whole-paper"]
    return [task("PAPER_FILL",1,remaining,ds=dims,fs=fields,es=errata,sections=sections)]


def plan_unit_tasks(units: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for unit in sorted(units, key=lambda item: item["id"]):
        missing = _required_fields(unit)
        if not missing:
            continue
        tasks.append(
            {
                "task_id": f"unit-{unit['id']}-001",
                "unit_id": unit["id"],
                "role": "UNIT_FILL",
                "priority": 200,
                "input": {"seed": unit},
                "unit_ids_required": [unit["id"]],
                "fields_required": missing,
            }
        )
    return tasks


def _input_digest(paths: list[Path],task=None,schema_paths=None) -> str:
    digest = hashlib.sha256()
    if task:
        contract={k:v for k,v in task.items() if k not in {"attempt","result_path","output_file","input_sha256"}}
        digest.update(json.dumps(contract,sort_keys=True,ensure_ascii=False).encode())
        from .schema import schema_directory
        for schema in sorted(schema_paths if schema_paths is not None else schema_directory().glob("*.json")):
            digest.update(schema.read_bytes())
    for path in sorted(paths):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256_file(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def verify_bundle_input(task_dir: Path, task: dict[str, Any]) -> str:
    """Recompute the immutable contract using its exact archived schema version."""
    names=task["input_files"]
    if len(set(names))!=len(names) or any(Path(n).name!=n for n in names):
        raise ValueError("invalid frozen file inventory")
    paths=[task_dir/n for n in names]
    if "schema_sha256" in task:
        schemas=sorted((task_dir/"schemas").glob("*.json"))
        actual={f.name:sha256_file(f) for f in schemas}
        if actual!=task["schema_sha256"]:raise ValueError("frozen schema snapshot changed")
        return _input_digest(paths,task,schemas)
    # Pre-snapshot migration bundles can be checked against a retained exact
    # schema revision. The original cryptographic digest must still match.
    candidates=[None]
    history=task_dir.parent.parent/"schema-history"
    if history.is_dir():candidates.extend(sorted(p.glob("*.json")) for p in history.iterdir() if p.is_dir())
    for schemas in candidates:
        value=_input_digest(paths,task,schemas)
        if value==task["input_sha256"]:return value
    raise ValueError("frozen contract has no matching schema version")


def make_prompt(task: dict[str, Any]) -> str:
    role=task["role"]
    files={"PAPER_FILL":"paper.txt","CLAIM_SECTION":"claim-section.txt","BIND_FOREST":"bind.txt","PAPER_ASSESS":"assessment.txt","UNIT_FILL":"unit.txt","SOURCE_IDENTITY":"source-identity.txt"}
    root=Path(__file__).with_name("prompts")
    if not root.is_dir():root=Path(__file__).resolve().parents[2]/"docs/metadata-v4/worker-prompts"
    return (root/"00-common-data.txt").read_text()+"\n"+(root/files[role]).read_text()+"""
只处理 task.json 中的固定输入清单与 expected 集合。实际声明来自已编译 declarations.jsonl；其中可能同时包含已锁定的证据，不得重复输出不在 expected_fqns 中的绑定。评级/errata 只引用 allowed_evidence_fqns 中存在的真实 FQN。aspects 只能是 math/asymptotic/circuit/resource（多个可以，但禁止自定义枚举），不要把额外字段写入结果。旧 c/s 键必须来自 seed，局部新键只可用 new-c-### / new-s-###。空任务数组必须明确返回；若从完整原文确认不适用，不要编造。
不得提供可操作攻击、漏洞利用或危险实验步骤；只整理抽象数学声明。
"""


def write_task_bundle(task: dict[str, Any], out: str | Path) -> dict[str, Any]:
    """Write an isolated, atomic task bundle and return its ledger record."""

    root = Path(out)
    task_dir = root / "tasks" / task["task_id"]
    task_dir.mkdir(parents=True, exist_ok=True)
    task_data = {key: value for key, value in task.items() if key != "input"}
    task_data["attempt"] = 1
    input_data = task.get("input", {})
    input_paths: list[Path] = []
    if "seed" in input_data:
        path = task_dir / "seed.json"
        write_json_atomic(path, input_data["seed"])
        input_paths.append(path)
        if task["role"]=="BIND_FOREST":
            claims_path=task_dir/"claims.json"
            write_json_atomic(claims_path,input_data["seed"].get("record",input_data["seed"]).get("claims",[]))
            input_paths.append(claims_path)
        elif task["role"]=="PAPER_ASSESS":
            core_path=task_dir/"paper-core.json"
            write_json_atomic(core_path,input_data["seed"].get("record",input_data["seed"]))
            input_paths.append(core_path)
    if "registry" in input_data:
        path = task_dir / "declarations.jsonl"
        path.write_text(
            "\n".join(json.dumps(item, sort_keys=True) for item in input_data["registry"].get("declarations", [])),
            encoding="utf-8",
        )
        input_paths.append(path)
    if "source" in input_data:
        path = task_dir / "source.txt"
        path.write_text(input_data["source"].get("text", ""), encoding="utf-8")
        input_paths.append(path)
    prompt = task_dir / "prompt.txt"
    prompt.write_text(task.get("prompt", make_prompt(task)), encoding="utf-8")
    input_paths.append(prompt)
    (task_dir / "attempts/1").mkdir(parents=True,exist_ok=True)
    task_data["result_path"] = str(task_dir / "attempts/1/result.json")
    task_data["output_file"]="attempts/1/result.json"
    task_data["input_files"]=[path.name for path in input_paths]
    from .schema import schema_directory
    schema_dir=task_dir/"schemas";schema_dir.mkdir(exist_ok=True)
    schemas=[]
    for source in sorted(schema_directory().glob("*.json")):
        target=schema_dir/source.name;target.write_bytes(source.read_bytes());schemas.append(target)
    task_data["schema_sha256"]={f.name:sha256_file(f) for f in schemas}
    task_data["input_sha256"] = _input_digest(input_paths,task_data,schemas)
    write_json_atomic(task_dir / "task.json", task_data)
    return {
        "task_id": task["task_id"],
        "role": task["role"],
        "task_dir": str(task_dir),
        "priority": int(task.get("priority", 100)),
        "critical": int(task.get("critical", 1)),
        "max_attempts": int(task.get("max_attempts", 0)),
        "dependencies": task.get("dependencies", []),
        "input_sha256": task_data["input_sha256"],
        "expected_fqns": task.get("expected_fqns", []),
        "sections_required": task.get("sections_required", []),
        "dims_required": task.get("dims_required", []),
        "fields_required": task.get("fields_required", []),
        "unit_ids_required": task.get("unit_ids_required", []),
    }


def build_tasks(seeds: str | Path, declarations: str | Path, source_index: str | Path, out: str | Path) -> list[dict[str, Any]]:
    seed_data = load_json(seeds)
    registry = {"declarations": [json.loads(line) for line in Path(declarations).read_text(encoding="utf-8").splitlines() if line]}
    sources = load_json(source_index)
    source_rows=sources.get("records",sources.get("papers",{}))
    tasks: list[dict[str, Any]] = []
    papers=seed_data["papers"]
    for paper_id in sorted(papers):
        source=dict(source_rows.get(paper_id,{}))
        if source.get("status")!="text_ready":continue
        if source.get("source",{}).get("kind")=="software" and not source["source"].get("url"):continue
        text_path=Path(source.get("text_file",source.get("path","")))
        if not text_path.is_file():continue
        source["text"]=text_path.read_text(encoding="utf-8")
        tasks.extend(plan_paper_tasks(papers[paper_id],registry,source))
    units=seed_data.get("units",{})
    tasks.extend(plan_unit_tasks(units.values() if isinstance(units,dict) else units))
    records = [write_task_bundle(task, out) for task in tasks]
    create_queue(records, Path(out) / "queue.db")
    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", required=True)
    parser.add_argument("--decls", required=True)
    parser.add_argument("--sources", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    records = build_tasks(args.seeds, args.decls, args.sources, args.out)
    print(json.dumps({"tasks": len(records), "queue": str(Path(args.out) / "queue.db")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
