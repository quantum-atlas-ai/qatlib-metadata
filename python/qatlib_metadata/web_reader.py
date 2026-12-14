"""Deterministic owner-scoped read indexes for the public browser.

The per-Paper/Unit JSON and compiled FQN registry remain the only authority.
These generated projections let the browser fetch one small owner-specific
file rather than downloading every hashed theorem shard.
"""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
from typing import Any
import argparse
import json
from .store import MetadataStore
from .common import atomic_write


def project(store: MetadataStore):
    papers = {key: store.paper(key) for key in sorted(store.papers_index())}
    units = {key: store.unit(key) for key in sorted(store.units_index())}
    by_paper: dict[str, set[str]] = defaultdict(set)
    by_module: dict[str, set[str]] = defaultdict(set)
    registry = store.theorems_index()
    for fqn, row in registry.items():
        by_module[row["module"]].add(fqn)
        for link in row["paper_links"]:
            by_paper[link["paper_id"]].add(fqn)

    def rows(keys):
        return [{"fqn": key, **registry[key]} for key in sorted(keys)]

    catalog = [{"id": key, "grades": {dim: item["rank"] for dim, item in row["coverage_claims"].items()}}
               for key, row in papers.items()]
    index = {"schema_version": 4, "papers": catalog}
    if any("topic" in unit for unit in units.values()):
        index["topics"] = store.domains()["topics"]
        index["units"] = {uid: unit["topic"] for uid, unit in units.items() if unit["modules"]}
    yield "catalog.json", index
    for key, paper in papers.items():
        relevant = by_paper[key] | {item["fqn"] for item in paper["theorem_bindings"]}
        relevant |= {item["fqn"] for grade in paper["coverage_claims"].values() for item in grade.get("covered_by", [])}
        relevant |= {item["fqn"] for err in paper.get("errata", []) for item in err.get("lean_evidence", [])}
        yield f"papers/{key}.json", {"id": key, "theorems": rows(relevant)}
    for key, unit in units.items():
        relevant = {fqn for mod in unit["modules"] for fqn in by_module[mod["module"]]}
        entry = {"id": key, "theorems": rows(relevant)}
        if "topic" in unit:
            entry.update(topic=unit["topic"], modules=unit["modules"])
        yield f"units/{key}.json", entry


def generate(root: Path, *, check: bool = False) -> dict[str, int]:
    store = MetadataStore.open(root)
    destination = store.metadata_root / "reader"
    seen = set()
    size = 0
    for relative, data in project(store):
        path = destination / relative
        seen.add(path)
        raw = (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
        if check:
            if not path.is_file() or path.read_bytes() != raw:
                raise ValueError(f"missing or stale browser index {relative}")
        else:
            atomic_write(path, raw, raw=True)
        size += len(raw)
    if set(destination.rglob("*.json")) != seen:
        raise ValueError("unexpected stale browser index files; remove retired generated indexes explicitly")
    return {"files": len(seen), "bytes": size}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    print(json.dumps(generate(args.root, check=args.check)))


if __name__ == "__main__":
    main()
