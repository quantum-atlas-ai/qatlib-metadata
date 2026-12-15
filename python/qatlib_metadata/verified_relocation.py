"""Verify a change of module paths independently of a proposed review scope.

Only the ordinary header of a leaf may change. The aggregate has one sorted
import per leaf. Compiled evidence is re-extracted by the bundled comparator,
never accepted as a success flag from the proposal or the release receipt.
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
import subprocess
import tomllib
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from .common import digest_bytes, digest_json, strict_json
from .navigation import MODULE, evidence, navigation, source
from .relocation import read_moves, relocate_note
from .schema import schema_directory

COMPARATOR = Path(__file__).parent / "lean/CompareRelocation.lean"
CACHE_EXE = {"name": "cache", "srcDir": "scripts", "root": "QatlibCache"}
PARTS = (".olean", ".olean.server", ".olean.private")
LOCAL = re.compile(rb"Qatlib(?:\.[A-Za-z_0-9]+)+")
TOKEN = re.compile(rb"[^\s]+")


def _same(left, right, message):
    if left != right:
        raise ValueError(message)


def _skip_spaces(data: bytes, i: int) -> int:
    while i < len(data):
        if data[i] in b" \r\n\t":
            i += 1
        elif data.startswith(b"--", i):
            i = data.find(b"\n", i)
            if i < 0:
                return len(data)
        elif data.startswith(b"/-", i):
            depth = 1
            i += 2
            while depth:
                left, right = data.find(b"/-", i), data.find(b"-/", i)
                if right < 0:
                    raise ValueError("incomplete comment in the module header")
                if 0 <= left < right:
                    i = left + 2
                    depth += 1
                else:
                    i = right + 2
                    depth -= 1
        else:
            break
    return i


def map_header(data: bytes, moves: dict[str, str]) -> bytes:
    """Replace only entire import-name tokens, preserving every other byte."""
    i = 3 if data.startswith(b"\xef\xbb\xbf") else 0

    def take():
        nonlocal i
        i = _skip_spaces(data, i)
        match = TOKEN.match(data, i)
        if not match:
            return b""
        i = match.end()
        return match[0]

    value = take()
    for word in (b"module", b"prelude"):
        if value == word:
            value = take()
    out = bytearray()
    cursor = 0
    while True:
        for word in (b"public", b"meta"):
            if value == word:
                value = take()
        if value != b"import":
            break
        value = take()
        if value == b"all":
            value = take()
        if LOCAL.fullmatch(value) and (name := value.decode()) in moves:
            out.extend(data[cursor : i - len(value)])
            out.extend(moves[name].encode())
            cursor = i
        value = take()
    return bytes(out) + data[cursor:]


def _config(before: bytes, after: bytes) -> None:
    """Only package version metadata and one standalone cache client may be new."""
    a, b = (tomllib.loads(data.decode("utf-8")) for data in (before, after))
    if "version" in b and "version" not in a:
        v = b.pop("version")
        if not isinstance(v, str) or not re.fullmatch(
            r"(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", v
        ):
            raise ValueError("invalid package version")
    old_exe = a.get("lean_exe", [])
    new_exe = b.get("lean_exe", [])
    if (
        old_exe != new_exe
        and not any(r.get("name") == "cache" for r in old_exe)
        and new_exe.count(CACHE_EXE) == 1
    ):
        new_exe.remove(CACHE_EXE)
        if not new_exe and "lean_exe" not in a:
            b.pop("lean_exe")
    # A Boolean and an integer with the same Python value are different TOML options.
    _same(digest_json(a), digest_json(b), "package configuration changed beyond the cache client or version")


def _tracked(snapshot, relative: str) -> bytes:
    path = snapshot.source_root / relative
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"expected a tracked regular file: {relative}")
    data = subprocess.check_output(
        ["git", "-C", snapshot.source_root, "show", f"{snapshot.commit}:{relative}"]
    )
    _same(data, path.read_bytes(), f"working copy differs from the commit: {relative}")
    return data


def _aggregate(data: bytes, mods: set[str]) -> bytes:
    section = b"".join(b"public import " + m.encode() + b"\n" for m in sorted(mods))
    if not section or data.count(section) != 1:
        raise ValueError("aggregate imports are incomplete or not sorted")
    left, right = data.split(section)
    if re.search(rb"\bimport\b", left + right):
        raise ValueError("additional imports in the aggregate")
    return left + b"\x00" + right


def _sources(old, new, moves):
    _same(old.toolchain, new.toolchain, "toolchain mismatch")
    _same(old.dependency_digest, new.dependency_digest, "dependency or compilation options changed")
    for path in ("lean-toolchain", "lake-manifest.json"):
        _same(_tracked(old, path), _tracked(new, path), f"changed dependency input: {path}")
    for snapshot in (old, new):
        if (snapshot.source_root / "lakefile.lean").exists():
            raise ValueError("path-only verification requires lakefile.toml")
    _config(_tracked(old, "lakefile.toml"), _tracked(new, "lakefile.toml"))
    _same(
        _aggregate(_tracked(old, "Qatlib.lean"), set(old.module_source)),
        _aggregate(_tracked(new, "Qatlib.lean"), set(new.module_source)),
        "aggregate body changed",
    )
    shared = {m for m in old.module_source if m.startswith(("Qatlib.Concepts.", "Qatlib.Foundations."))}
    _same(shared, set(moves), "expected the complete shared module inventory")
    if any(not MODULE.fullmatch(n) or m.split(".")[1] != n.split(".")[1] for m, n in moves.items()):
        raise ValueError("invalid layer or target")
    mapping = {m: moves.get(m, m) for m in old.module_source}
    _same(set(mapping.values()), set(new.module_source), "module inventory drift")
    if len(mapping) != len({m.casefold() for m in mapping.values()}):
        raise ValueError("expected a bijection, including case-insensitive paths")
    for old_name, new_name in mapping.items():
        before, after = old.module_source[old_name], new.module_source[new_name]
        raw = (old.source_root / source(old_name)).read_bytes()
        _same(digest_bytes(raw), before, f"stale source: {old_name}")
        _same(
            digest_bytes(map_header(raw, moves)), after, f"source changed beyond import targets: {old_name}"
        )
    return mapping


def _registries(old, new, mapping):
    before = old.registry["declarations"]
    after = new.registry["declarations"]
    _same(set(before), set(after), "registered declaration drift")
    for fqn, left in before.items():
        right = after[fqn]
        target = mapping[left["module"]]
        _same(right["module"], target, f"incorrect declaration owner: {fqn}")
        _same(right["file"], source(target), f"incorrect declaration source: {fqn}")
        # The header substitution cannot move a declaration to another line
        # or alter its selection range. Keep source links and any new fields
        # exact. Source hashes were already checked for both snapshots.
        _same(set(left), set(right), f"changed declaration fields: {fqn}")
        for key in left.keys() - {"file", "module", "source_sha256"}:
            _same(left[key], right[key], f"changed {key} in {fqn}")


def _catalogue(store, old_units, new_units, changes, moves, new):
    _same(set(old_units), set(new_units), "unit inventory changed")
    domains = changes.get("domains", store.domains())

    def without_topics(d):
        return {k: v for k, v in d.items() if k != "topics"}

    _same(without_topics(store.domains()), without_topics(domains), "research domains changed")
    if not domains.get("topics"):
        raise ValueError("a classification with topics is required")
    if store.domains().get("topics"):
        raise ValueError("this verifier requires an unclassified baseline")
    source_modules = []
    for key, original in old_units.items():
        current = new_units[key]

        def without_navigation(d):
            return {k: v for k, v in d.items() if k not in ("topic", "modules")}

        _same(without_navigation(original), without_navigation(current), f"unit changed: {key}")
        for module in original["modules"]:
            if set(module) != {"module", "file"} or module["file"] != source(module["module"]):
                raise ValueError(f"unexpected baseline module data: {key}")
            source_modules.append(module["module"])
        expected = sorted((moves[m["module"]], source(moves[m["module"]])) for m in original["modules"])
        _same(
            expected,
            sorted((m["module"], m["file"]) for m in current["modules"]),
            f"unit ownership changed: {key}",
        )
        if any(set(m) - {"module", "file", "capabilities"} for m in current["modules"]):
            raise ValueError(f"unexpected module data: {key}")
    _same(sorted(source_modules), sorted(moves), "unit coverage differs from the move inventory")
    navigation(new_units, new.registry["declarations"], domains["topics"], {})


def relocate_papers(original, old, moves):
    """Compute the sole allowed Paper edits, from the old record and verified ownership."""
    paths = {source(m): source(n) for m, n in moves.items()}
    result = copy.deepcopy(original)
    for pid, paper in result.items():
        for ref in evidence(paper):
            if ref.get("file") in paths:
                _same(
                    old.registry["declarations"][ref["fqn"]]["file"],
                    ref["file"],
                    f"wrong evidence source: {pid}",
                )
                ref["file"] = paths[ref["file"]]
        prose = [ref for ref in evidence(paper) if "note" in ref]
        prose.extend(row["assessment"] for row in paper["errata"] if "assessment" in row)
        for item in prose:
            for field in ("note", "basis"):
                if field in item:
                    item[field] = relocate_note(item[field], paths)
    return result


KINDS = ("definitions", "opaque", "axiom", "inductive", "constructor", "quotient", "recursor", "theorem")
COUNTS = ("public", "private", "instances", "constants", *KINDS)


def _parse_comparison(output: str, batch: list[tuple[str, str]]) -> list[dict]:
    rows = []
    for line in output.splitlines():
        row = strict_json(line)
        if not isinstance(row, dict) or row.get("mismatches") != []:
            raise ValueError("unverified compiled declarations in comparison output")
        expected = {"old", "new", *COUNTS, "mismatches", "codegen", "extensions"}
        _same(set(row), expected, "unexpected or missing compiler output fields")
        _same(row["extensions"], None, "unexpected extension reporting mode")
        deltas = row["codegen"]
        if type(deltas) is not list:
            raise ValueError("missing compiler IR comparison")
        levels = set()
        for delta in deltas:
            if (
                not isinstance(delta, list)
                or len(delta) != 2
                or type(delta[0]) is not int
                or delta[0] not in (0, 1, 2)
                or delta[0] in levels
                or not isinstance(delta[1], list)
                or len(delta[1]) != 2
                or any(type(n) is not int or n < 0 for n in delta[1])
            ):
                raise ValueError("invalid compiler IR comparison")
            levels.add(delta[0])
        if any(type(row.get(k)) is not int or row[k] < 0 for k in COUNTS):
            raise ValueError("missing or invalid compiled declaration counts")
        _same(row["constants"], sum(row[k] for k in KINDS), "inconsistent declaration kinds")
        _same(row["constants"], row["public"] + row["private"], "inconsistent visibility counts")
        rows.append(row)
    _same([(r.get("old"), r.get("new")) for r in rows], batch, "incomplete or stale comparison output")
    return rows


def _files(root, record):
    base = root / record["file"][:-5]
    parts = []
    for suffix in PARTS:
        path = Path(str(base) + suffix)
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError(f"invalid compiled module part: {path}")
        before = _identity(path)
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        _same(before, _identity(path), f"compiled artifact changed while hashing: {path}")
        _same(record["artifacts"][suffix], digest, f"mismatching compiled artifact: {path}")
        parts.append(path)
    return parts


def _identity(path):
    stat = path.stat(follow_symlinks=False)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


# A pin is a hash of one reviewed, complete machine transcript. An operator
# cannot choose the trusted digest in the proposal, CLI, environment or receipt.
RECORDED_COMPARISONS: frozenset[str] = frozenset(
    {
        # 14,914 module pairs, 89,484 compiled parts, 423,644 constants.
        "540d944a84ca44a5f814c6dd18894654e0f9a873072e7bda524a721e4da0026e",
        # Two changed modules. Both 96-module batches compared again against compiled inputs.
        "15d5fed4429c0c408f196e943c8a1415d260629b4bf0e24bbe7b28088174b415",
    }
)
BATCH_SIZE = 96
COMMAND = ["lean", "-j1", "-M2800", "--run", "CompareRelocation.lean", "pairs.tsv", "moves.tsv"]
FORMAT = "qatlib.compiled-relocation.v1"


def _inputs(old, new, mapping: dict, table: bytes, program: bytes) -> dict:
    """Commit the full mathematical inputs, not review, release or package metadata."""

    def inventory(snapshot):
        manifest = snapshot.registry["manifest"]
        records = []
        for row in manifest["modules"]:
            records.append(
                {k: row[k] for k in ("module", "file", "source_sha256", "artifacts", "declaration_count")}
            )
        return {
            "toolchain": snapshot.toolchain,
            "dependencies_sha256": snapshot.dependency_digest,
            "aggregate_sha256": digest_bytes(_tracked(snapshot, "Qatlib.lean")),
            "declarations_sha256": manifest["declarations_sha256"],
            "modules": sorted(records, key=lambda r: r["module"]),
        }

    return {
        "comparator_sha256": digest_bytes(program),
        "moves_sha256": digest_bytes(table),
        "mapping_sha256": digest_json(mapping),
        "base_lakefile_sha256": digest_bytes(_tracked(old, "lakefile.toml")),
        "batch_size": BATCH_SIZE,
        "command": COMMAND,
        "old": inventory(old),
        "candidate": inventory(new),
    }


def _summary(rows, inputs):
    expected = {r["module"]: r for r in inputs["old"]["modules"]}
    totals = Counter()
    digest = hashlib.sha256()
    codegen = {}
    for row in sorted(rows, key=lambda r: r["old"]):
        if row["theorem"] < expected[row["old"]]["declaration_count"]:
            raise ValueError("compiled theorem count below registry count")
        if row["codegen"]:
            codegen[row["old"]] = row["codegen"]
        totals.update({k: row[k] for k in COUNTS})
        digest.update(bytes.fromhex(digest_json(row)))
    return {
        "comparator_sha256": inputs["comparator_sha256"],
        "inputs_sha256": digest_json(inputs),
        "comparisons_sha256": digest.hexdigest(),
        "modules": len(rows),
        "counts": dict(totals),
        "codegen": codegen,
    }


def _transcript(record, inputs, mapping):
    """Replay all raw batch outputs, recomputing the same proof as a fresh run."""
    _same(set(record), {"format", "inputs", "machine_sha256", "batches"}, "unexpected recording fields")
    _same(record["format"], FORMAT, "unknown comparison format")
    if not re.fullmatch("[0-9a-f]{64}", record["machine_sha256"]):
        raise ValueError("missing machine transcript digest")
    _same(digest_json(record["inputs"]), digest_json(inputs), "changed comparison inputs")
    rows = []
    for i, batch in enumerate(record["batches"]):
        _same(set(batch), {"old", "stdout"}, "unexpected batch fields")
        modules = batch["old"]
        if (
            not isinstance(modules, list)
            or not modules
            or len(modules) != min(BATCH_SIZE, len(mapping) - i * BATCH_SIZE)
        ):
            raise ValueError("incorrect comparison batch size")
        if any(m not in mapping for m in modules):
            raise ValueError("unexpected module in comparison")
        rows.extend(_parse_comparison(batch["stdout"], [(m, mapping[m]) for m in modules]))
    _same(sorted(r["old"] for r in rows), sorted(mapping), "incomplete or duplicate comparison")
    return _summary(rows, inputs)


def _replay(path, inputs, mapping):
    if not isinstance(path, str) or not Path(path).is_absolute() or Path(path).is_symlink():
        raise ValueError("expected a local comparison transcript")
    payload = Path(path).read_bytes()
    if digest_bytes(payload) not in RECORDED_COMPARISONS:
        raise ValueError("unapproved comparison transcript. Run the two-root verification instead")
    return _transcript(strict_json(payload), inputs, mapping)


def _compiled(old, new, mapping, table, options):
    """Verify all actual artifacts or replay a byte-pinned full run against both snapshots."""
    if not COMPARATOR.is_file() or COMPARATOR.is_symlink():
        raise ValueError("missing relocation comparator")
    program = COMPARATOR.read_bytes()
    inputs = _inputs(old, new, mapping, table, program)
    if isinstance(options, dict) and set(options) == {"comparison"}:
        return _replay(options["comparison"], inputs, mapping)
    if not isinstance(options, dict) or set(options) != {"old_artifacts", "candidate_artifacts"}:
        raise ValueError("supply the two local artifact roots for verified module relocation")
    roots = []
    for k in ("old_artifacts", "candidate_artifacts"):
        if not isinstance(options[k], str) or not Path(options[k]).is_absolute():
            raise ValueError("expected an absolute artifact directory")
        roots.append(Path(options[k]).resolve(strict=True))
    module_rows = [
        {row["module"]: row for row in snap.registry["manifest"]["modules"]} for snap in (old, new)
    ]
    env = {**os.environ, "ELAN_TOOLCHAIN": old.toolchain}
    env.pop("REPORT_EXTENSIONS", None)
    pairs = sorted(mapping.items())
    rows = []
    with TemporaryDirectory(prefix="verify-relocation-") as d:
        directory = Path(d)
        verifier = directory / "CompareRelocation.lean"
        verifier.write_bytes(program)
        moves_file = directory / "moves.tsv"
        moves_file.write_bytes(table)
        pair_file = directory / "pairs.tsv"
        for offset in range(0, len(pairs), BATCH_SIZE):
            batch = pairs[offset : offset + BATCH_SIZE]
            files = {}
            lines = []
            for old_name, new_name in batch:
                entries = [old_name, new_name]
                for i, m in enumerate((old_name, new_name)):
                    record = module_rows[i][m]
                    parts = _files(roots[i], record)
                    entries.append(str(parts[0]))
                    files.update({p: _identity(p) for p in parts})
                if any(re.search(r"[\t\n\r]", v) for v in entries):
                    raise ValueError("invalid comparison path")
                lines.append("\t".join(entries) + "\n")
            pair_file.write_text("".join(lines), encoding="utf-8")
            process = subprocess.run(
                [*COMMAND[:4], str(verifier), str(pair_file), str(moves_file)],
                cwd=directory,
                env=env,
                capture_output=True,
                check=False,
                text=True,
                timeout=3600,
            )
            if process.returncode:
                raise ValueError(
                    f"compiled relocation verification failed in batch {offset}: "
                    + (process.stderr or process.stdout)[-1400:]
                )
            if any(_identity(p) != stamp for p, stamp in files.items()):
                raise ValueError("compiled artifacts changed while checking relocation")
            rows.extend(_parse_comparison(process.stdout, batch))
    return _summary(rows, inputs)


def schema_inventory(directory):
    """Identify each schema with the exact bytes checked by validate_tree."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("expected a v4 schema directory")
    files = {}
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file() or not path.name.endswith(".schema.json"):
            raise ValueError("unexpected schema entry")
        files[path.name] = digest_bytes(path.read_bytes())
    if not files:
        raise ValueError("empty schema inventory")
    return files


def _schemas(store):
    root = store.metadata_root / "schemas/v4"
    base = schema_inventory(root)
    for path, digest in base.items():
        blob = subprocess.check_output(["git", "-C", store.root, "show", f"HEAD:metadata/schemas/v4/{path}"])
        _same(digest_bytes(blob), digest, "changed source schema")
    candidate = schema_inventory(schema_directory())
    _same(set(base), set(candidate), "unexpected schema inventory change")
    return {"base": base, "candidate": candidate}


def stage_schemas(directory, evidence):
    """Upgrade the isolated candidate only. The formal base remains unchanged."""
    _same(schema_inventory(directory), evidence["base"], "base schemas changed after planning")
    source_dir = schema_directory()
    installed = schema_inventory(source_dir)
    _same(installed, evidence["candidate"], "tool schema mismatch")
    _same(set(installed), set(evidence["base"]), "unexpected schema inventory change")
    for name in installed:
        (directory / name).write_bytes((source_dir / name).read_bytes())
    _same(schema_inventory(directory), installed, "failed to stage exact release schemas")


def verify(store, old, new, old_units, units, changes, original, options):
    """Return the exact path-only Paper projection and a deterministic proof summary."""
    for snapshot in (old, new):
        if snapshot.source_root is None:
            raise ValueError("relocation requires a complete checkout-backed compiled snapshot")
    table = _tracked(new, "docs/module-moves.tsv")
    if (new.source_root / "docs/module-splits.tsv").exists():
        raise ValueError("a split is not a pure module relocation")
    moves = read_moves(new.source_root)
    mapping = _sources(old, new, moves)
    _registries(old, new, mapping)
    _catalogue(store, old_units, units, changes, moves, new)
    projected = relocate_papers(original, old, moves)
    proof = _compiled(old, new, mapping, table, options)
    for snapshot in (old, new):
        head = subprocess.check_output(
            ["git", "-C", snapshot.source_root, "rev-parse", "HEAD"], text=True
        ).strip()
        _same(head, snapshot.commit, "compiled snapshot changed during relocation verification")
    proof.update(
        schemas=_schemas(store),
        moves_sha256=digest_bytes(table),
        moved_modules=len(moves),
        declarations=len(old.registry["declarations"]),
        projected_paper_sha256=digest_json(projected),
    )
    return projected, proof
