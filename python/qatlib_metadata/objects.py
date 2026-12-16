"""Versioned companion to the v4 theorem reader, derived only from compiled Lean artifacts.

Supply a checkout of the exact source revision, its verified artifact tree and the
corresponding Metadata tree. A changed module (including any changed compiled imports)
invalidates its cache entry. Render inputs are fixed for each cache record.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .declarations import _lean_environment, _resolve_commit, _validate_range, is_reusable_declaration
from .export import PRIVATE_PATH_RE, PRIVATE_REPOSITORY_RE
from .theorem_shards import load_index

EXPORTER = Path(__file__).with_name("lean") / "export_objects.lean"
FORMAT = "qatlib.objects.v1"
KINDS = {"def", "abbrev", "structure", "class", "inductive", "instance", "opaque", "theorem"}
EDGES = ("type_refs", "value_refs", "proof_refs")
OBJECTS = KINDS - {"theorem", "instance"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def hash_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def encode(row):
    return (json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def write(path, content):
    """Publish complete files, leaving unchanged bytes untouched."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == content:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(content)
        tmp = Path(f.name)
    os.replace(tmp, path)


def snapshot(row):
    return {k: row[k] for k in ("module", "path", "source_sha256", "compiled")}


def cache_id(row, exporter, toolchain):
    return digest(encode([FORMAT, exporter, toolchain, snapshot(row)]))


def checked_rows(lines, modules):
    """A module trailer is required even for modules with zero public objects."""
    expected = {m["module"]: m["path"] for m in modules}
    if len(expected) != len(modules):
        raise ValueError("duplicate module")
    completed, counts, seen = set(), Counter(), set()
    for line in lines:
        entry = json.loads(line)
        module = entry["module"]
        if module in completed or module not in expected or expected[module] != entry["file"]:
            raise ValueError(f"unexpected module or file {module}")
        if entry["kind"] == "module":
            if entry["declarations"] != counts[module]:
                raise ValueError(f"object count mismatch in {module}")
            completed.add(module)
            continue
        name = entry["fqn"]
        if (entry["kind"] != "declaration" or entry["declaration_kind"] not in KINDS or
                not name or (module, name) in seen or not entry["type"].strip() or name.startswith("_private.")):
            raise ValueError(f"unexpected or duplicate declaration {name}")
        for e in EDGES:
            refs = entry[e]
            if refs is None and e != "type_refs":
                continue
            if not isinstance(refs, list) or not all(isinstance(n, str) and n for n in refs):
                raise ValueError(f"invalid references for {name}")
        for key in ("range", "selection_range"):
            _validate_range(entry[key], name)
        counts[module] += 1
        seen.add((module, name))
        yield entry
    if completed != set(expected):
        raise ValueError("incomplete object inventory")


def from_artifacts(repo, lib, rows, paths, cache, size, run=subprocess.run):
    """Verify compiler inputs even on a hit. Never invoke a build or download dependencies."""
    env, tc = _lean_environment(repo, lib, paths)
    exporter = hash_file(EXPORTER)
    dirty = []
    hits = 0
    for row in rows:
        module = row["module"]
        if row["path"] != module.replace(".", "/") + ".lean" or not re.fullmatch(r"[\w.']+", module):
            raise ValueError(f"invalid module {module}")
        if hash_file(repo / row["path"]) != row["source_sha256"]:
            raise ValueError(f"source drift for {module}")
        for suffix in (".olean", ".olean.server", ".olean.private", ".ir", ".ir.sig"):
            asset = lib / (row["path"][:-5] + suffix)
            if asset.is_symlink() or hash_file(asset) != row["compiled"][suffix]:
                raise ValueError(f"artifact drift for {module}{suffix}")
        file = cache / (cache_id(row, exporter, tc) + ".jsonl")
        seal = file.with_suffix(".sha256")
        if file.exists() and seal.is_file() and hash_file(file) == seal.read_text().strip():
            with file.open("rb") as stream:
                yield from checked_rows(stream, [row])
            hits += 1
        else:
            dirty.append((row, file))
    for start in range(0, len(dirty), size):
        group = dirty[start:start+size]
        chunk = [r for r, _ in group]
        result = run(["lean", "--run", str(EXPORTER), str(lib), *(m["path"] for m in chunk)],
                     env=env, cwd=repo, capture_output=True, check=True, timeout=1800)
        by_module = defaultdict(list)
        for item in checked_rows(result.stdout.splitlines(), chunk):
            by_module[item["module"]].append(item)
        for row, file in group:
            items = by_module[row["module"]]
            trailer = dict(kind="module", module=row["module"], file=row["path"], declarations=len(items))
            content = b"".join(map(encode, [*items, trailer]))
            write(file, content)
            write(file.with_suffix(".sha256"), digest(content).encode())
            yield from items
    print(f"Cache hits {hits}, exported {len(dirty)}, Lean source builds 0")


def object_row(entry, lines):
    """A compiled name plus a source selection distinguishes author names from deriving output."""
    name = entry["fqn"]
    kind = entry["declaration_kind"]
    selection = entry["selection_range"]
    start, end = selection["start"], selection["end"]
    line = start["line"]
    if not 1 <= line <= len(lines):
        raise ValueError(f"invalid source position for {name}")
    # Local instance names can collide across files. Check the original command
    # before assigning global ownership, exactly as the theorem exporter does.
    # Do not split the entire module for every declaration.
    header = lines[entry["range"]["start"]["line"]-1:end["line"]]
    if any("instance" in part for part in header):
        command = {"range": {"start": {"line": 1}},
                   "selection_range": {"end": {"line": len(header)}}}
        if not is_reusable_declaration(command, "\n".join(header)):
            return None
    selected = lines[line-1][start["column"]:end["column"]].strip("«»")
    named = (line == end["line"] and bool(selected) and
             (name == selected or name.endswith("." + selected)))
    if kind in OBJECTS and not named:
        return None
    note = entry["note"] or ""
    if PRIVATE_PATH_RE.search(note) or PRIVATE_REPOSITORY_RE.search(note):
        note = ""
    record = {"fqn": name, "kind": kind, "module": entry["module"], "line": line,
              "last": entry["range"]["end"]["line"], "type": entry["type"], "note": note,
              "fields": entry["fields"], "constructors": entry["constructors"]}
    if kind == "instance":
        record["generated"] = not named
    for e in EDGES:
        record[e] = entry[e]
    return record


def owners(root):
    meta = root / "metadata"
    lookup = {}
    for path in sorted((meta / "units").glob("*/*.json")):
        unit = json.loads(path.read_bytes())
        for m in unit["modules"]:
            if m["module"] in lookup:
                raise ValueError("duplicate Unit module ownership")
            lookup[m["module"]] = "unit/" + unit["id"]
    for key, paper in json.loads((meta / "papers.json").read_bytes()).items():
        for module in paper["modules"]:
            if module in lookup and lookup[module] != "paper/" + key:
                raise ValueError(f"duplicate module ownership {module}")
            lookup[module] = "paper/" + key
    return lookup


def publish(records, root, repo, output, *, code, metadata, receipt_hash, namespace, modules):
    meta = root / "metadata"
    authoritative = load_index(meta)
    owners_by_module = owners(root)
    declarations, skipped, theorems = {}, Counter(), set()
    last = None
    for entry in records:
        if entry["file"] != last:
            last = entry["file"]
            lines = (repo / last).read_text(encoding="utf-8").split("\n")
        row = object_row(entry, lines)
        if row is None:
            skipped[entry["declaration_kind"]] += 1
            continue
        name, mod = row["fqn"], row["module"]
        if name in declarations:
            raise ValueError(f"duplicate declaration {name}")
        if entry["proof_refs"] is not None:
            witness = authoritative.get(name, {})
            if witness.get("module") != mod or witness.get("file") != entry["file"]:
                raise ValueError(f"theorem location mismatch {name}")
            theorems.add(name)
        owner = owners_by_module.get(mod)
        if owner is None:
            # Compatibility code in core for transferred papers has no current core Paper.
            owner = "retained/" + mod.split(".")[2] if ".Papers." in mod else "module/" + mod
        if not re.fullmatch(r"(?:unit|paper|retained|module)/[\w.']+", owner):
            raise ValueError(f"unsafe owner {owner}")
        row["owner"] = owner
        declarations[name] = row
    if theorems != {n for n, x in authoritative.items() if x["module"].startswith(namespace + ".")}:
        raise ValueError("incomplete theorem parity with Metadata")
    by_owner = defaultdict(list)
    reverse = defaultdict(lambda: defaultdict(list))
    for name, row in sorted(declarations.items()):
        by_owner[row["owner"]].append(row)
        for e in EDGES:
            if row[e] is None:
                continue
            row[e] = sorted({d for d in row[e] if d in declarations and d != name})
            for target in row[e]:
                reverse[target][e].append(name)
    index = dict(format=FORMAT, code=code, metadata=metadata, namespace=namespace,
                 receipt_sha256=receipt_hash, exporter_sha256=hash_file(EXPORTER),
                 modules=len(modules), counts=dict(Counter(x["kind"] for x in declarations.values())),
                 non_author_selections=dict(skipped), owners={})
    directory = []
    for owner in sorted(by_owner):
        rows = by_owner[owner]
        for row in rows:
            row["used_by"] = dict(reverse.get(row["fqn"], {}))
            if row["kind"] != "theorem":
                directory.append([row["fqn"], row["kind"], owner, row["module"], row["line"]])
        payload = encode(dict(code=code, metadata=metadata, owner=owner, declarations=rows))
        # Timestamp-free, independent small downloads. The digest covers the decoded bytes.
        compressed = gzip.compress(payload, compresslevel=6, mtime=0)
        write(output / (owner + ".json.gz"), compressed)
        index["owners"][owner] = dict(sha256=digest(payload),
            definitions=sum(x["kind"] in OBJECTS for x in rows), declarations=len(rows))
    payload = encode(sorted(directory))
    write(output / "names.json.gz", gzip.compress(payload, compresslevel=6, mtime=0))
    index["names_sha256"] = digest(payload)
    routes = encode({name: [r["owner"], r["kind"], r["module"], r["line"]]
                     for name, r in declarations.items()})
    write(output / "routes.json.gz", gzip.compress(routes, compresslevel=6, mtime=0))
    index["routes_sha256"] = digest(routes)
    write(output / "index.json", encode(index))
    return index


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("metadata", "repo", "artifacts", "receipt", "cache", "output"):
        p.add_argument("--" + key, required=True, type=Path)
    p.add_argument("--namespace", default="Qatlib")
    p.add_argument("--receipt-sha256", required=True)
    p.add_argument("--lean-path", type=Path, action="append", default=[])
    p.add_argument("--batch-size", type=int, default=96)
    a = p.parse_args()
    if a.batch_size < 1 or a.batch_size > 512 or hash_file(a.receipt) != a.receipt_sha256:
        p.error("invalid batch size or verified receipt digest")
    meta, repo = a.metadata.resolve(), a.repo.resolve()
    manifest = json.loads((meta / "metadata/manifest.json").read_bytes())
    lib, = [r for r in manifest["libraries"] if r["namespace"] == a.namespace]
    if _resolve_commit(repo) != lib["commit"]:
        p.error("source commit differs from the Metadata library pin")
    if subprocess.check_output(["git", "-C", meta, "status", "--porcelain", "--", "metadata"]):
        p.error("Metadata input must be committed")
    rows = [r for r in json.loads(a.receipt.read_bytes())["module_evidence"] if r["module"] != a.namespace]
    expected = {f.relative_to(repo).as_posix() for f in (repo/a.namespace).rglob("*.lean")}
    if {r["path"] for r in rows} != expected or len(rows) != len(expected):
        p.error("incomplete module evidence")
    records = from_artifacts(repo, a.artifacts.resolve(), rows, [f.resolve() for f in a.lean_path],
                             a.cache.resolve(), a.batch_size)
    result = publish(records, meta, repo, a.output, code=lib["commit"], metadata=_resolve_commit(meta),
                     receipt_hash=a.receipt_sha256, namespace=a.namespace, modules=rows)
    print(json.dumps(result["counts"], sort_keys=True))


if __name__ == "__main__":
    main()
