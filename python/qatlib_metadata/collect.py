"""Strict result collection, validation, ID allocation, and atomic acceptance."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .sources import load_json, write_json_atomic
from .tasks import connect
from .common import strict_json, DIMENSIONS
from .seed import def_validator
import re


class ResultValidationError(ValueError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_result(path: str | Path) -> dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8").strip()
    if not text:
        raise ResultValidationError("result is empty")
    try:
        result = strict_json(text)
    except ValueError as error:
        raise ResultValidationError(f"result is not strict JSON: {error}") from error
    if not isinstance(result, dict):
        raise ResultValidationError("result must be a JSON object")
    return result


def _contains_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, dict):
        return any(_contains_null(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_null(item) for item in value)
    return False


def _same_set(actual: Any, expected: list[str], label: str) -> None:
    if not isinstance(actual, list) or any(not isinstance(item, str) for item in actual):
        raise ResultValidationError(f"{label} must be a string array")
    if len(actual) != len(set(actual)):
        raise ResultValidationError(f"{label} contains duplicates")
    if set(actual) != set(expected):
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        raise ResultValidationError(f"{label} mismatch; missing={missing}, extra={extra}")


def _validate_bindings(result: dict[str, Any], expected_fqns: list[str]) -> None:
    bindings = result.get("bindings")
    if not isinstance(bindings, list):
        raise ResultValidationError("bindings must be an array")
    actual_fqns = [item.get("fqn") for item in bindings if isinstance(item, dict)]
    if any(fqn is None for fqn in actual_fqns) or len(bindings) != len(actual_fqns):
        raise ResultValidationError("every binding requires a string fqn")
    _same_set(actual_fqns, expected_fqns, "bindings FQN set")
    local_claims = {item.get("key") for item in (result.get("new_claims", []) + result.get("additional_claims", [])) if isinstance(item, dict)}
    local_supp = {item.get("key") for item in result.get("new_supplemental", []) if isinstance(item, dict)}
    if None in local_claims or None in local_supp:
        raise ResultValidationError("local claim/supplemental keys must be non-empty strings")
    if len(local_claims) != len(result.get("new_claims", []) + result.get("additional_claims", [])) or len(local_supp) != len(result.get("new_supplemental", [])):
        raise ResultValidationError("local claim/supplemental keys must be unique")
    for item in result.get("new_claims", []) + result.get("additional_claims", []):
        if not item.get("locator") or not item.get("statement") or not item.get("aspects"):
            raise ResultValidationError("new claims require locator, statement and aspects")
    for item in result.get("new_supplemental", []):
        if not item.get("statement") or not item.get("aspects"):
            raise ResultValidationError("new supplemental results require statement and aspects")
    for binding in bindings:
        claims = binding.get("claims")
        supp = binding.get("supp_ref")
        if not isinstance(claims, list) or any(not isinstance(item, str) or not item for item in claims):
            raise ResultValidationError("binding claims must be non-empty strings")
        if not claims and (not isinstance(supp, str) or not supp.strip()):
            raise ResultValidationError(f"empty binding claims require non-empty supp_ref: {binding.get('fqn')}")
        if claims and supp:
            raise ResultValidationError(f"binding cannot contain both claims and supp_ref: {binding.get('fqn')}")
        for claim in claims:
            if claim.startswith("new-c-") and claim not in local_claims:
                raise ResultValidationError(f"undefined local claim reference: {claim}")
        if supp and supp.startswith("new-s-") and supp not in local_supp:
            raise ResultValidationError(f"undefined local supplemental reference: {supp}")
def _validate_sections(result: dict[str, Any], expected: list[str]) -> None:
    _same_set(result.get("sections_read", []), expected, "sections_read")


def _validate_coverage(result: dict[str, Any], expected: list[str]) -> None:
    coverage = result.get("coverage", {})
    if expected and not isinstance(coverage, dict):
        raise ResultValidationError("coverage must be an object")
    _same_set(list(coverage.keys()), expected, "coverage dimensions")
    for dimension, value in coverage.items():
        if not isinstance(value, dict):
            raise ResultValidationError(f"coverage {dimension} must be an object")
        rank = value.get("rank")
        if rank == "not_applicable":
            if not value.get("reason"):
                raise ResultValidationError(f"not_applicable coverage requires reason: {dimension}")
        elif rank not in {"A+", "A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "D-"}:
            raise ResultValidationError(f"invalid rank for {dimension}: {rank!r}")
        if rank != "not_applicable" and (not value.get("target") or not value.get("boundary")):
            raise ResultValidationError(f"coverage {dimension} requires target and boundary")
        if rank not in {None, "not_applicable", "D", "D+", "D-"}:
            covered = value.get("covered_by")
            if not isinstance(covered, list) or not covered or any(not item for item in covered):
                raise ResultValidationError(f"coverage {dimension} requires evidence FQNs")


def _validate_fields(result: dict[str, Any], expected: list[str]) -> None:
    fields = result.get("fields", {})
    if not isinstance(fields, dict):
        raise ResultValidationError("fields must be an object")
    _same_set(list(fields.keys()), expected, "fields")
    for key, value in fields.items():
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ResultValidationError(f"field has null or empty value: {key}")


def _validate_units(result: dict[str, Any], expected: list[str]) -> None:
    if not expected and "units" not in result:
        return
    units = result.get("units")
    if not isinstance(units, list):
        raise ResultValidationError("units must be an array")
    actual = [item.get("id") for item in units if isinstance(item, dict)]
    _same_set(actual, expected, "unit IDs")
    for unit in units:
        if not unit.get("summary"):
            raise ResultValidationError(f"unit summary is required: {unit.get('id')}")
        domains = unit.get("domains")
        if not isinstance(domains, list) or any(not isinstance(item, str) or not item for item in domains):
            raise ResultValidationError(f"unit domains are invalid: {unit.get('id')}")
        if not domains and not unit.get("empty_domains_reason"):
            raise ResultValidationError(f"empty unit domains require reason: {unit.get('id')}")


def validate_task_result(task: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    if result.get("task_id") != task.get("task_id"):
        raise ResultValidationError("task_id mismatch")
    if result.get("input_sha256") != task.get("input_sha256"):
        raise ResultValidationError("input_sha256 mismatch")
    if result.get("status") != "ok":
        reason = result.get("reason", "result is not ok")
        raise ResultValidationError(f"worker status is {result.get('status')!r}: {reason}")
    if _contains_null(result):
        raise ResultValidationError("result contains null")
    expected_fqns = task.get("expected_fqns") or []
    if expected_fqns or "bindings" in result:
        _validate_bindings(result, expected_fqns)
    _validate_sections(result, task.get("sections_required") or [])
    _validate_coverage(result, task.get("dims_required") or [])
    _validate_fields(result, task.get("fields_required") or [])
    _validate_units(result, task.get("unit_ids_required") or [])
    return result


def validate_frozen_result(task: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Check the immutable production bundle before accepting any worker output."""
    task_dir = Path(task["task_dir"])
    frozen = load_json(task_dir / "task.json")
    from .tasks import verify_bundle_input
    names = frozen["input_files"]
    if len(set(names)) != len(names) or any(Path(name).name != name for name in names):
        raise ResultValidationError("invalid frozen input file names")
    if verify_bundle_input(task_dir,frozen) != frozen["input_sha256"]:
        raise ResultValidationError("frozen input digest changed")
    if frozen["task_id"] != task["task_id"] or frozen["input_sha256"] != task["input_sha256"]:
        raise ResultValidationError("queue/frozen task mismatch")
    validate_task_result(frozen,result)
    role = frozen["role"]
    envelope={"task_id","input_sha256","status"}
    role_fields={
       "PAPER_FILL":{"sections_read","claim_updates","new_claims","bindings","new_supplemental","coverage","errata_updates","fields"},
       "CLAIM_SECTION":{"sections_read","claim_updates","new_claims"},
       "BIND_FOREST":{"bindings","new_supplemental","additional_claims"},
       "PAPER_ASSESS":{"coverage","errata_updates","fields"},
       "UNIT_FILL":{"units"},
       "SOURCE_IDENTITY":{"fields"},
    }
    if role not in role_fields or set(result)-envelope-role_fields[role]:
        raise ResultValidationError("unexpected role output field")
    seed=load_json(task_dir/"seed.json") if (task_dir/"seed.json").is_file() else {}
    record=seed.get("record",seed)
    existing_claims={x["id"] for x in record.get("claims",[])}
    existing_supp={x["id"] for x in record.get("supplemental_results",[])}|set(seed.get("old_supplemental_candidates",{}))
    new_claims={}
    new_supp={}
    for field,prefix,kind,target in (("new_claims","new-c-","claim",new_claims),("additional_claims","new-c-","claim",new_claims),("new_supplemental","new-s-","supplemental-result",new_supp)):
        for value in result.get(field,[]):
            row=dict(value);key=row.pop("key",None)
            if not isinstance(key,str) or not re.fullmatch(prefix+r"\d{3,5}",key) or key in target:
                raise ResultValidationError("invalid/duplicate local key")
            row["id"]="c001" if kind=="claim" else "s001"
            if not def_validator(kind).is_valid(row):raise ResultValidationError("invalid "+kind+" shape "+key)
            target[key]=row
    updates=result.get("claim_updates",[])
    ids=[x.get("id") for x in updates]
    required=set(frozen.get("claim_updates_required",[]))
    if set(ids)-required or len(set(ids))!=len(ids) or (role=="PAPER_FILL" and set(ids)!=required):
        raise ResultValidationError("claim update identifiers differ from frozen missing set")
    if any(not def_validator("claim").is_valid(x) for x in updates):
        raise ResultValidationError("invalid claim update")
    for binding in result.get("bindings",[]):
        if set(binding)-{"fqn","claims","supp_ref","note"}:
            raise ResultValidationError("unexpected binding field")
        if len(set(binding["claims"]))!=len(binding["claims"]) or set(binding["claims"])-existing_claims-set(new_claims):
            raise ResultValidationError("unknown claim pointer")
        if binding.get("supp_ref") and binding["supp_ref"] not in existing_supp|set(new_supp):
            raise ResultValidationError("unknown supplemental pointer")
    allowed=set(frozen.get("allowed_evidence_fqns",[]))
    for grade in result.get("coverage",{}).values():
        if not def_validator("coverage-dimension").is_valid(grade):
            raise ResultValidationError("invalid coverage shape")
        if {x["fqn"] for x in grade.get("covered_by",[])}-allowed:
            raise ResultValidationError("coverage cites declaration outside verified task inventory")
    errata=result.get("errata_updates",[])
    _same_set([x["id"] for x in errata],frozen.get("errata_required",[]),"errata updates")
    for err in errata:
        if not def_validator("erratum").is_valid(err) or set(err["claims"])-existing_claims-set(new_claims):
            raise ResultValidationError("invalid erratum")
        if {x["fqn"] for x in err.get("lean_evidence",[])}-allowed:
            raise ResultValidationError("erratum cites declaration outside task registry")
    return result


def _next_key(existing: set[str], prefix: str = "c", width: int = 3) -> str:
    number = 1
    while f"{prefix}{number:0{width}d}" in existing:
        number += 1
    return f"{prefix}{number:0{width}d}"


def allocate_ids(seed: dict[str, Any], accepted: list[dict[str, Any]]) -> dict[str, Any]:
    """Allocate stable final c/s IDs for all local keys in deterministic order."""

    claims = {item.get("id") for item in seed.get("claims", []) if isinstance(item, dict)}
    supplemental = {
        item.get("key") or item.get("id")
        for item in seed.get("supplemental_results", [])
        if isinstance(item, dict)
    }
    mapping: dict[str, str] = {}
    for result in sorted(accepted, key=lambda item: item.get("task_id", "")):
        for claim in result.get("new_claims", []):
            local = claim["key"]
            if local not in mapping:
                final = _next_key(claims)
                mapping[local] = final
                claims.add(final)
        for supplemental_item in result.get("new_supplemental", []):
            local = supplemental_item["key"]
            if local not in mapping:
                final = _next_key(supplemental, "s")
                mapping[local] = final
                supplemental.add(final)
    return {"claims": {key: value for key, value in mapping.items() if key.startswith("new-c-")},
            "supplemental": {key: value for key, value in mapping.items() if key.startswith("new-s-")}}


def _rewrite_local(value: Any, key_map: dict[str, dict[str, str]]) -> Any:
    if isinstance(value, str):
        for field in ("claims", "supplemental"):
            if value in key_map[field]:
                return key_map[field][value]
        return value
    if isinstance(value, list):
        return [_rewrite_local(item, key_map) for item in value]
    if isinstance(value, dict):
        return {key: _rewrite_local(item, key_map) for key, item in value.items()}
    return value


def merge_paper(seed: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge role results without reusing local IDs between distinct tasks."""
    paper=json.loads(json.dumps(seed.get("record",seed)))
    claims={x["id"]:x for x in paper.get("claims",[])}
    supplements={x["id"]:x for x in paper.get("supplemental_results",[])}
    bindings={x["fqn"]:x for x in paper.get("theorem_bindings",[])}
    errata={x["id"]:x for x in paper.get("errata",[])}
    coverage=dict(paper.get("coverage_claims",{}))
    old_supp=seed.get("old_supplemental_candidates",{})
    locked_claims={x["id"] for x in seed.get("locked_claims",[])}
    max_c=max((int(x[1:]) for x in claims if re.fullmatch(r"c\d+",x)),default=0)
    max_s=max((int(x[1:]) for x in set(supplements)|set(old_supp) if re.fullmatch(r"s\d+",x)),default=0)
    for result in sorted(results,key=lambda x:x["task_id"]):
        local={}
        for row in result.get("claim_updates",[]):
            cid=row["id"]
            if cid not in claims or cid in locked_claims:raise ResultValidationError(f"unexpected/locked claim update {cid}")
            def_validator("claim").validate(row);claims[cid]=row
        for row in result.get("new_claims",[])+result.get("additional_claims",[]):
            key=row["key"]
            same=next((c["id"] for c in claims.values() if c.get("statement")==row["statement"] and c.get("locator")==row["locator"]),None)
            if same:local[key]=same;continue
            max_c+=1;cid=f"c{max_c:03d}";local[key]=cid
            record={k:v for k,v in row.items() if k!="key"};record["id"]=cid
            def_validator("claim").validate(record);claims[cid]=record
        for row in result.get("new_supplemental",[]):
            max_s+=1;sid=f"s{max_s:03d}";local[row["key"]]=sid
            record={k:v for k,v in row.items() if k!="key"};record["id"]=sid
            def_validator("supplemental-result").validate(record);supplements[sid]=record
        for row in result.get("bindings",[]):
            fqn=row["fqn"]
            if fqn in bindings:raise ResultValidationError(f"duplicate or locked binding {fqn}")
            cs=[local.get(c,c) for c in row["claims"]]
            if set(cs)-set(claims):raise ResultValidationError("undefined claim binding")
            record={"fqn":fqn,"claims":sorted(set(cs))}
            if not cs:
                ref=row.get("supp_ref",row.get("supplemental"))
                sid=local.get(ref,ref)
                if sid not in supplements:
                    if sid not in old_supp:raise ResultValidationError("undefined supplemental reference")
                    supplements[sid]=old_supp[sid]
                record["supplemental"]=sid
            if row.get("note"):record["note"]=row["note"]
            def_validator("theorem-binding").validate(record);bindings[fqn]=record
        for dim,row in result.get("coverage",{}).items():
            if dim in coverage:raise ResultValidationError(f"duplicate or locked coverage {dim}")
            if dim not in DIMENSIONS:raise ResultValidationError("invalid coverage dimension")
            def_validator("coverage-dimension").validate(row);coverage[dim]=row
        for row in result.get("errata_updates",[]):
            if row["id"] in errata:raise ResultValidationError("duplicate/locked erratum update")
            row={**row,"claims":sorted(set(local.get(c,c) for c in row["claims"]))}
            def_validator("erratum").validate(row);errata[row["id"]]=row
        for key,value in result.get("fields",{}).items():
            if key not in seed.get("fields_required",result.get("fields",{})):raise ResultValidationError("unrequested fields")
            paper[key]=value
    paper["claims"]=list(claims.values())
    paper["theorem_bindings"]=list(bindings.values())
    # A supplemental result is by definition backed by at least one real
    # theorem. Unused worker suggestions remain in the raw accepted receipt,
    # not in the public record. No actual binding is discarded.
    used_supp={b["supplemental"] for b in bindings.values() if "supplemental" in b}
    paper["supplemental_results"]=[s for sid,s in supplements.items() if sid in used_supp]
    paper["coverage_claims"]=coverage
    paper["errata"]=list(errata.values())
    return paper


def residual_tasks(report: dict[str, Any]) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for item in report.get("errors", []):
        tasks.append(
            {
                "task_id": f"{item['task_id']}-retry",
                "role": item.get("role", "PAPER_FILL"),
                "dependencies": [],
                "reason": item["error"],
            }
        )
    return tasks


def accept_result(
    task: dict[str, Any],
    result_path: str | Path,
    results_dir: str | Path,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    result = parse_result(result_path)
    if task.get("task_dir") and (Path(task["task_dir"])/"task.json").is_file():
        validate_frozen_result(task,result)
    else:
        validate_task_result(task, result)
    destination = Path(results_dir) / f"{task['task_id']}.json"
    write_json_atomic(destination, result)
    if connection is not None:
        with connection:
            connection.execute(
                "UPDATE tasks SET status='accepted', result_path=?, accepted_at=?, updated_at=? WHERE task_id=?",
                (str(destination), utc_now(), utc_now(), task["task_id"]),
            )
            connection.execute(
                "INSERT INTO events(task_id, event, payload) VALUES (?, 'accepted', ?)",
                (task["task_id"], json.dumps({"result_path": str(destination)}, sort_keys=True)),
            )
    return {"task_id": task["task_id"], "status": "accepted", "result_path": str(destination)}


def load_task(connection: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if row is None:
        raise KeyError(task_id)
    task = dict(row)
    for key in ("dependencies", "expected_fqns", "sections_required", "dims_required", "fields_required", "unit_ids_required"):
        task[key] = json.loads(task[key])
    return task


def collect_stopped(queue: str | Path, task_id: str, result_path: str | Path, results_dir: str | Path) -> dict[str, Any]:
    connection = connect(queue, readonly=True)
    try:
        task = load_task(connection, task_id)
    finally:
        connection.close()
    return accept_result(task, result_path, results_dir, connect(queue))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--results-dir", required=True)
    args = parser.parse_args(argv)
    try:
        receipt = collect_stopped(args.queue, args.task, args.result, args.results_dir)
    except (ResultValidationError, KeyError, OSError, sqlite3.Error) as error:
        print(json.dumps({"status": "rejected", "error": str(error)}, sort_keys=True))
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
