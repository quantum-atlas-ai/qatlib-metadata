"""Prepare paired mathematical navigation or a detached relocation proposal.

Only the regular verified transition workflow can change a release pin.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from .common import atomic_write, digest_bytes, read_json, safe_path
from .indexes import read_records, write_indexes
from .navigation import evidence, navigation, source
from .store import MetadataStore
from .web_reader import generate


def stage(papers, units, domains, declarations, moves, vocabulary):
    """Attach non-executable destinations without modifying any released binding."""
    if set(vocabulary["owners"]) != set(units):
        raise ValueError("classification must cover exactly the Unit inventory")
    domains["topics"] = vocabulary["topics"]
    modules = {}
    for uid, unit in units.items():
        unit["topic"] = vocabulary["owners"][uid]
        for item in unit["modules"]:
            mod = item["module"]
            if mod in modules or mod not in moves:
                raise ValueError(f"ambiguous or missing relocation for {mod}")
            item["next_module"] = moves[mod]
            modules[mod] = item
    if set(modules) != set(moves):
        raise ValueError("move inventory differs from shared source inventory")
    for fqn, paths in vocabulary["capabilities"].items():
        module = declarations[fqn]["module"]
        modules[module].setdefault("capabilities", {})[fqn] = paths
    files = {source(old): source(new) for old, new in moves.items()}
    for paper in papers.values():
        for ref in evidence(paper):
            if ref.get("file") in files:
                if declarations[ref["fqn"]]["file"] != ref["file"]:
                    raise ValueError(f"evidence file mismatch for {ref['fqn']}")
                ref["next_file"] = files[ref["file"]]
    navigation(units, declarations, domains["topics"], papers)


def check_sources(moves, checkout):
    expected = {source(module) for module in moves.values()}
    actual = {p.relative_to(checkout).as_posix() for layer in ("Concepts", "Foundations")
              for p in (checkout / "Qatlib" / layer).rglob("*.lean") if p.is_file() and not p.is_symlink()}
    if expected != actual:
        raise ValueError("shared module inventory differs from relocated sources")


def read_moves(checkout):
    lines = (checkout / "docs/module-moves.tsv").read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "old_module\tnew_module":
        raise ValueError("unknown relocation table header")
    moves = dict(line.split("\t") for line in lines[1:])
    if not moves or len(moves) != len(lines)-1 or len(set(moves.values())) != len(moves):
        raise ValueError("expected a one-to-one relocation")
    check_sources(moves, checkout)
    return moves


# Only local file tokens. A blob URL includes the source revision and must
# keep the path valid at that revision, even after the library has moved.
LOCAL_SOURCE = re.compile(r"(?<![\w/])Qatlib/(?:Concepts|Foundations)/[\w/]+\.lean(?![\w/])")


def relocate_note(text, files):
    return LOCAL_SOURCE.sub(lambda m: files.get(m[0], m[0]), text)


def relocate(papers, units, moves):
    """Create normal transition inputs. Assessment history and FQNs never change."""
    files = {source(k): source(v) for k, v in moves.items()}
    changes = {"papers": {}, "units": {}}
    for uid, unit in units.items():
        for item in unit["modules"]:
            mod = item.pop("next_module")
            if moves[item["module"]] != mod:
                raise ValueError("destination differs from the recorded move")
            item.update(module=mod, file=source(mod))
            changes["units"][uid] = unit
    for pid, paper in papers.items():
        for ref in evidence(paper):
            if "next_file" in ref:
                if ref["next_file"] != files[ref["file"]]:
                    raise ValueError(f"mismatched relocation of {ref['fqn']}")
                ref["file"] = ref.pop("next_file")
                changes["papers"][pid] = paper
        # A few evidence notes cite source paths in prose. Do not rewrite
        # statements, quoted claims, versions or Lean declaration names.
        prose = [ref for ref in evidence(paper) if "note" in ref]
        prose.extend(e["assessment"] for e in paper["errata"] if "assessment" in e)
        for row in prose:
            for key in ("note", "basis"):
                if key not in row:
                    continue
                text = relocate_note(row[key], files)
                if text != row[key]:
                    row[key] = text
                    changes["papers"][pid] = paper
    return changes


def verify_bindings(released, moved, moves):
    if set(released) != set(moved):
        raise ValueError("FQN inventory drift")
    for fqn, old in released.items():
        row = moved[fqn]
        target = moves.get(old["module"], old["module"])
        if row["module"] != target or row["file"] != source(target):
            raise ValueError(f"wrong declaration destination for {fqn}")
        for key in ("statement", "statement_sha256", "paper_links", "note", "note_source"):
            if old[key] != row[key]:
                raise ValueError(f"changed {key} for {fqn}")


def paper_inventory(index, excluded, declarations, checkout):
    """Include compiled sources whose bibliographic records are explicitly deferred."""
    modules = {m for row in index.values() for m in row["modules"]}
    for row in declarations.values():
        name = row["module"]
        parts = name.split(".")
        if len(parts) >= 3 and parts[:2] == ["Qatlib", "Papers"] and parts[2] in excluded:
            modules.add(name)
    actual = {p.relative_to(checkout).with_suffix("").as_posix().replace("/", ".")
              for p in (checkout / "Qatlib/Papers").rglob("*.lean")
              if p.is_file() and not p.is_symlink()}
    if actual != modules:
        raise ValueError("paper module inventory differs from the paired snapshot")
    return modules


def prepare(root, checkout, output, *, vocabulary=None, registry=None):
    root, checkout, output = (Path(p).resolve() for p in (root, checkout, output))
    if output.exists() or output.is_relative_to(root) or output.is_relative_to(checkout):
        raise ValueError("choose a fresh output outside the input trees")
    if vocabulary and registry:
        raise ValueError("compiled registry verification applies to the relocated tree")
    store = MetadataStore.open(root)
    papers, units = read_records(root)
    domains = store.domains()
    released = store.theorems_index()
    moves = read_moves(checkout)
    changes = None
    if vocabulary:
        stage(papers, units, domains, released, moves, read_json(vocabulary))
    else:
        navigation(units, released, domains["topics"], papers)
        recorded = {m["module"]: m["next_module"] for u in units.values() for m in u["modules"]}
        if moves != recorded:
            raise ValueError("move table disagrees with Unit destinations")
        changes = relocate(papers, units, moves)
        # The release base can predate the vocabulary, including its empty Units.
        changes.update(domains=domains, units=units)
    counts = Counter(units=len(units), papers=len(papers), declarations=len(released),
                     modules=len(moves), topics=len(domains["topics"]),
                     areas=len({t.split(".")[0] for t in domains["topics"]}),
                     empty_units=sum(not u["modules"] for u in units.values()),
                     shared_declarations=sum(d["module"] in moves for d in released.values()),
                     claims=sum(len(p["claims"]) for p in papers.values()),
                     bindings=sum(len(p["theorem_bindings"]) for p in papers.values()))
    files = {source(m if vocabulary else n) for m, n in moves.items()}
    counts["evidence"] = sum(ref.get("file") in files for p in papers.values() for ref in evidence(p))
    counts["evidence_papers"] = sum(any(r.get("file") in files for r in evidence(p)) for p in papers.values())
    paper_modules = paper_inventory(store.papers_index(), store.manifest().get("excluded_papers", {}),
                                    released, checkout)
    if registry:
        from .declarations import load_verified_registry
        inventory = load_verified_registry(registry, checkout)
        if set(inventory["modules"]) - {"Qatlib"} != set(moves.values()) | paper_modules:
            raise ValueError("verified module inventory differs from expected modules")
    else:
        expected = {}
        for fqn, row in released.items():
            mod = row["module"] if vocabulary else moves.get(row["module"], row["module"])
            expected[fqn] = {**row, "module": mod, "file": source(mod)}
        inventory = {"declarations": expected, "modules": sorted(paper_modules | set(
            moves if vocabulary else moves.values()))}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory) / "result"
        meta = work / "metadata"
        shutil.copytree(store.metadata_root, meta)
        atomic_write(meta / "domains.json", domains)
        for uid, unit in units.items():
            atomic_write(safe_path(meta, f"units/{unit['level']}/{uid}.json"), unit)
        for pid, paper in papers.items():
            dest = safe_path(meta, f"papers/{pid}.json")
            if read_json(dest) != paper:
                atomic_write(dest, paper)
        indexes = write_indexes(work, inventory)
        verify_bindings(released, indexes["theorems.json"], {} if vocabulary else moves)
        if indexes["papers.json"] != store.papers_index():
            raise ValueError("Paper index drift")
        counts["capabilities"] = sum("math_paths" in r for r in indexes["theorems.json"].values())
        generate(work)
        if changes is not None:
            # A detached proposal must never pass for a pinned release.
            (meta / "manifest.json").rename(work / "base-manifest.json")
            atomic_write(work / "changes.json", changes)
            atomic_write(work / "relocation.json", {
                "counts": dict(counts), "verified_registry": bool(registry),
                "moves_sha256": digest_bytes((checkout / "docs/module-moves.tsv").read_bytes()),
            })
        work.rename(output)
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--vocabulary", type=Path, help="attach topic and target data to the paired tree")
    group.add_argument("--registry", type=Path, help="verify a compiled export against all target bindings")
    args = parser.parse_args()
    print(json.dumps(prepare(**vars(args)), sort_keys=True))


if __name__ == "__main__":
    main()
