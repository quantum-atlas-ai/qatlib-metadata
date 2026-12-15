"""Build and read the versioned public Lean declaration JSONL registry.

Each output line contains ``fqn``, ``module``, ``file``, ``type`` (the
pretty-printed elaborated type), ``statement``, ``statement_sha256``,
``source_sha256``, ``range``, ``selection_range`` and the source ``note`` (optional docstring for legacy registries). Positions use Lean's
one-based lines and zero-based columns. The companion manifest records the
fixed source commit, toolchain, module/artifact digests and JSONL digest.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Sequence
from typing import Any


FORMAT_VERSION = "qatlib-metadata.declarations.v1"
EXPORTER = Path(__file__).with_name("lean") / "export_theorem_index.lean"
ARTIFACT_SUFFIXES = (".olean", ".olean.server", ".olean.private")
TEST_PATH_PARTS = frozenset({"test", "tests", "verification"})
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
NAMESPACE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*$")


class DeclarationError(RuntimeError):
    """Base error for an inconsistent declaration registry."""


class SnapshotError(DeclarationError):
    """The requested source snapshot does not match the requested commit."""


class ArtifactError(DeclarationError):
    """A source or compiled module artifact is missing."""


class ExportError(DeclarationError):
    """The Lean exporter failed or returned an incomplete module view."""


class DuplicateDeclarationError(DeclarationError):
    """Two declarations in one registry view have the same FQN."""


@dataclass(frozen=True)
class ModuleInput:
    source: str
    module: str


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def read_module_list(path: str | Path) -> list[str]:
    """Read a fixed JSON array or newline-delimited Lean source path list."""
    list_path = Path(path)
    text = list_path.read_text(encoding="utf-8")
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        value = [line.strip() for line in text.splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise DeclarationError(f"{list_path}: expected a JSON string array or source-path lines")
    return value


def _module_inputs(sources: Iterable[str | os.PathLike[str]], namespace: str) -> tuple[list[ModuleInput], list[dict[str, str]]]:
    if not NAMESPACE_RE.fullmatch(namespace):
        raise DeclarationError(f"invalid namespace: {namespace!r}")
    included: list[ModuleInput] = []
    excluded: list[dict[str, str]] = []
    seen: set[str] = set()
    namespace_parts = PurePosixPath(*namespace.split("."))
    for raw_source in sources:
        source_path = PurePosixPath(PurePosixPath(raw_source).as_posix())
        source = source_path.as_posix()
        if source_path.is_absolute() or ".." in source_path.parts or source_path.suffix != ".lean":
            raise DeclarationError(f"module source must be a relative .lean path: {source}")
        if source in seen:
            raise DeclarationError(f"duplicate module in fixed list: {source}")
        seen.add(source)
        module = ".".join(source_path.with_suffix("").parts)
        reason = None
        if any(part.casefold() in TEST_PATH_PARTS for part in source_path.parts):
            reason = "test_module"
        elif namespace_parts != source_path and namespace_parts not in source_path.parents:
            reason = "outside_namespace"
        if reason is not None:
            excluded.append({"file": source, "reason": reason})
            continue
        included.append(ModuleInput(source=source, module=module))
    return sorted(included, key=lambda item: item.source), sorted(excluded, key=lambda item: item["file"])


def _artifact_path(artifact_dir: Path, source: str, suffix: str) -> Path:
    return artifact_dir / f"{PurePosixPath(source).with_suffix('').as_posix()}{suffix}"


def _resolve_commit(repo_root: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        text=True, capture_output=True, check=False,
    )
    if result.returncode:
        raise SnapshotError(f"cannot resolve source commit in {repo_root}: {result.stderr.strip()}")
    return result.stdout.strip()


def _lean_environment(repo_root: Path, artifact_dir: Path,
                      extra_lean_paths: Sequence[Path]) -> tuple[dict[str, str], str]:
    toolchain_path = repo_root / "lean-toolchain"
    if not toolchain_path.is_file():
        raise SnapshotError(f"missing Lean toolchain pin: {toolchain_path}")
    toolchain = toolchain_path.read_text(encoding="utf-8").strip()
    if not toolchain:
        raise SnapshotError(f"empty Lean toolchain pin: {toolchain_path}")
    search_paths = [artifact_dir, *extra_lean_paths]
    env = dict(os.environ)
    env["ELAN_TOOLCHAIN"] = toolchain
    env["LEAN_PATH"] = os.pathsep.join(
        [str(path) for path in search_paths]
    )
    return env, toolchain


def _run_export(repo_root: Path, artifact_dir: Path, batch: Sequence[ModuleInput],
                env: dict[str, str], use_lake: bool, timeout: float,
                runner: Callable[..., Any]) -> str:
    # Only import pinned compiled artifacts; never invoke Lake compilation or package setup.
    lean_command = ["lean"]
    command = [*lean_command, "--run", str(EXPORTER), str(artifact_dir),
               *(module.source for module in batch)]
    try:
        result = runner(command, cwd=repo_root, env=env, text=True,
                        capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ExportError(f"Lean exporter timed out after {timeout:g}s for {batch[0].source}") from error
    except OSError as error:
        raise ExportError(f"cannot execute Lean exporter: {error}") from error
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise ExportError(f"Lean exporter failed for {batch[0].source}: {detail}")
    return result.stdout


def _required_string(row: dict[str, Any], key: str, context: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise ExportError(f"{context}: missing non-empty string field {key!r}")
    return value


def _validate_range(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ExportError(f"{context}: missing declaration range")
    result = {}
    for endpoint in ("start", "end"):
        position = value.get(endpoint)
        if not isinstance(position, dict):
            raise ExportError(f"{context}: missing range endpoint {endpoint!r}")
        line, column = position.get("line"), position.get("column")
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            raise ExportError(f"{context}: invalid source line")
        if not isinstance(column, int) or isinstance(column, bool) or column < 0:
            raise ExportError(f"{context}: invalid source column")
        result[endpoint] = {"line": line, "column": column}
        if "char_utf16" in position:
            char_utf16 = position["char_utf16"]
            if not isinstance(char_utf16, int) or isinstance(char_utf16, bool) or char_utf16 < 0:
                raise ExportError(f"{context}: invalid UTF-16 source column")
            result[endpoint]["char_utf16"] = char_utf16
    return result


def _statement(fqn: str, elaborated_type: str) -> str:
    return f"theorem {fqn.rsplit('.', 1)[-1]} : {elaborated_type}"


def _declaration(row: dict[str, Any], expected: ModuleInput, namespace: str,
                 source_sha256: str) -> dict[str, Any]:
    context = f"{expected.source} declaration"
    fqn = _required_string(row, "fqn", context)
    # Ownership follows the compiled module, not spelling of a namespace.
    # Public libraries may extend namespaces (e.g. CBMD).
    if any(ch.isspace() for ch in fqn):
        raise ExportError(f"{context}: whitespace in FQN {fqn!r}")
    if any(part.startswith("_") for part in fqn.split(".")):
        raise ExportError(f"{context}: private/internal FQN was exported: {fqn}")
    if _required_string(row, "module", context) != expected.module:
        raise ExportError(f"{context}: exporter module mismatch")
    if _required_string(row, "file", context) != expected.source:
        raise ExportError(f"{context}: exporter source path mismatch")
    elaborated_type = _required_string(row, "type", context)
    statement = _statement(fqn, elaborated_type)
    note = row.get("note")
    if note is not None and not isinstance(note, str):
        raise ExportError(f"{context}: invalid declaration docstring")
    return {
        "fqn": fqn,
        "module": expected.module,
        "file": expected.source,
        "type": elaborated_type,
        "statement": statement,
        "note": note.strip() if isinstance(note, str) else "",
        "statement_sha256": _sha256(statement.encode("utf-8")),
        "source_sha256": source_sha256,
        "range": _validate_range(row.get("range"), context),
        "selection_range": _validate_range(row.get("selection_range"), context),
    }


def is_reusable_declaration(row: dict[str, Any], source_text: str) -> bool:
    """A public theorem is not a file-local instance generated by elaboration.

    Lean may expose a Prop-valued local instance's constant in a public module
    part under a synthesized, non-unique name.  The compiled declaration range
    identifies its source command; such local instances are not importable
    named theorems and must not be indexed as such.
    """
    start = row["range"]["start"]["line"]
    selected = row["selection_range"]["end"]["line"]
    lines = source_text.splitlines()
    # The end of the selection range is normally the declaration name (or the
    # instance token for an anonymous instance), before the proof body.
    header = "\n".join(lines[max(0, start - 1):max(start, selected)])
    # Optional declaration attributes and modifiers can precede the command.
    return re.search(r"(?m)^\s*(?:@\[[^\n]*\]\s*)?(?:local|private)\s+(?:noncomputable\s+)?instance\b", header) is None


def _parse_export(output: str, batch: Sequence[ModuleInput], namespace: str,
                  source_digests: dict[str, str], source_texts: dict[str, str] | None = None) -> list[dict[str, Any]]:
    expected = {module.source: module for module in batch}
    completed: dict[str, int] = {}
    declarations: list[dict[str, Any]] = []
    declaration_counts: dict[str, int] = {source: 0 for source in expected}
    for line_number, line in enumerate(output.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise ExportError(f"exporter line {line_number}: invalid JSON: {error.msg}") from error
        if not isinstance(row, dict):
            raise ExportError(f"exporter line {line_number}: expected a JSON object")
        kind = row.get("kind")
        source = row.get("file")
        if source not in expected:
            raise ExportError(f"exporter line {line_number}: unexpected module source {source!r}")
        module = expected[source]
        if row.get("module") != module.module:
            raise ExportError(f"exporter line {line_number}: module name mismatch for {source}")
        if kind == "module":
            if source in completed:
                raise ExportError(f"duplicate module completion record: {source}")
            count = row.get("declarations")
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise ExportError(f"invalid declaration count for module: {source}")
            completed[source] = count
        elif kind == "declaration":
            if source in completed:
                raise ExportError(f"declaration follows module completion record: {source}")
            declaration = _declaration(row, module, namespace, source_digests[source])
            if source_texts is None or is_reusable_declaration(declaration, source_texts[source]):
                declarations.append(declaration)
            declaration_counts[source] += 1
        else:
            raise ExportError(f"exporter line {line_number}: unknown record kind {kind!r}")
    missing = sorted(set(expected) - set(completed))
    if missing:
        raise ExportError(f"Lean exporter did not complete modules: {', '.join(missing)}")
    for source, count in completed.items():
        if declaration_counts[source] != count:
            raise ExportError(f"declaration count mismatch for module: {source}")
    return declarations


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    os.replace(temporary, path)


def _render_batches(path: Path, inputs: list[ModuleInput], size: int) -> list[list[ModuleInput]]:
    """Require a partition of exactly the requested sources. No extra imports or type text."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise DeclarationError("expected a nonempty array of rendering batches")
    by_source = {item.source: item for item in inputs}
    result = []
    for batch in data:
        if not isinstance(batch, list) or not 1 <= len(batch) <= size:
            raise DeclarationError("invalid rendering batch size")
        group = []
        for source in batch:
            if not isinstance(source, str) or source not in by_source:
                raise DeclarationError(f"unknown or repeated rendering input: {source!r}")
            group.append(by_source.pop(source))
        result.append(group)
    if by_source:
        raise DeclarationError(f"rendering plan omits {len(by_source)} requested sources")
    return result


def build_declaration_registry(
    code_snapshot: str | Path,
    artifacts: str | Path,
    modules: Iterable[str | os.PathLike[str]],
    *,
    namespace: str,
    commit: str,
    out: str | Path,
    manifest_path: str | Path | None = None,
    batch_size: int = 32,
    render_batches: str | Path | None = None,
    timeout: float = 300,
    extra_lean_paths: Sequence[str | Path] = (),
    runner: Callable[..., Any] = subprocess.run,
    commit_resolver: Callable[[Path], str] = _resolve_commit,
    previous_registry: str | Path | None = None,
    previous_snapshot: str | Path | None = None,
    previous_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Export actual public theorems from fixed compiled Lean module artifacts."""
    repo_root = Path(code_snapshot).resolve()
    artifact_dir = Path(artifacts).resolve()
    output_path = Path(out)
    sidecar = Path(manifest_path) if manifest_path is not None else output_path.with_name(
        f"{output_path.stem}.manifest.json")
    if output_path.resolve() == sidecar.resolve():
        raise DeclarationError("JSONL output and manifest paths must be different")
    if not COMMIT_RE.fullmatch(commit):
        raise SnapshotError("commit must be a full lowercase 40-character SHA")
    if commit_resolver(repo_root) != commit:
        raise SnapshotError(f"source snapshot HEAD does not match requested commit {commit}")
    if not 1 <= batch_size <= 256:
        raise DeclarationError("batch_size must be between 1 and 256")
    if timeout <= 0:
        raise DeclarationError("timeout must be positive")
    reuse_args = (previous_registry, previous_snapshot, previous_manifest_sha256)
    if any(v is not None for v in reuse_args) and not all(v is not None for v in reuse_args):
        raise SnapshotError("registry reuse requires an independently trusted manifest digest and previous source checkout")
    previous = None
    if previous_registry is not None:
        previous_registry = Path(previous_registry)
        previous_manifest = previous_registry.with_suffix(".manifest.json")
        if _file_sha256(previous_manifest) != previous_manifest_sha256:
            raise SnapshotError("previous manifest does not match the trusted digest")
        previous = load_verified_registry(previous_registry, previous_snapshot)

    requested_modules = list(modules)
    module_inputs, excluded = _module_inputs(requested_modules, namespace)
    requested_sources = sorted(PurePosixPath(source).as_posix() for source in requested_modules)
    planned = None
    if render_batches is not None:
        if previous_registry is not None:
            raise DeclarationError("explicit rendering batches require a fresh full export")
        planned = _render_batches(Path(render_batches), module_inputs, batch_size)

    source_digests: dict[str, str] = {}
    module_manifest: list[dict[str, Any]] = []
    missing: list[str] = []
    for module in module_inputs:
        source_path = repo_root / module.source
        if not source_path.is_file():
            missing.append(str(source_path))
            continue
        source_digests[module.source] = _file_sha256(source_path)
        artifact_records = {}
        for suffix in ARTIFACT_SUFFIXES:
            artifact = _artifact_path(artifact_dir, module.source, suffix)
            if not artifact.is_file():
                missing.append(str(artifact))
                continue
            artifact_records[suffix] = _file_sha256(artifact)
        trace_path = _artifact_path(artifact_dir, module.source, ".trace")
        try:
            dep_hash = json.loads(trace_path.read_text(encoding="utf-8")).get("depHash")
        except (OSError, ValueError, AttributeError):
            dep_hash = None
        if not isinstance(dep_hash, str) or not re.fullmatch(r"[0-9a-f]{16}", dep_hash):
            dep_hash = None
        module_manifest.append({
            "dep_hash": dep_hash,
            "module": module.module,
            "file": module.source,
            "source_sha256": source_digests[module.source],
            "artifacts": artifact_records,
        })
    if missing:
        raise ArtifactError("missing fixed source/compiled artifacts:\n  " + "\n  ".join(sorted(missing)))

    env, toolchain = _lean_environment(
        repo_root, artifact_dir, [Path(path).resolve() for path in extra_lean_paths]
    )
    use_lake = False
    lock = repo_root / "lake-manifest.json"
    reuse_identity = {
        "namespace": namespace, "toolchain": toolchain,
        "lock_sha256": _file_sha256(lock) if lock.is_file() else None,
        "exporter_sha256": _file_sha256(EXPORTER),
        "driver_sha256": _file_sha256(Path(__file__)),
    }
    declarations: list[dict[str, Any]] = []
    reused: set[str] = set()
    if (previous is not None and previous["manifest"].get("render_batches_sha256") is None
        and reuse_identity["lock_sha256"] is not None and all(
        previous["manifest"].get(k) == value for k, value in reuse_identity.items()
    )):
        # Only compiled artifact identity (including the transitive Lake hash),
        # source bytes and the exact exporter/lock permit reuse. Old/partial
        # registries without these fields are never treated as hits.
        old_modules = {m["file"]: m for m in previous["manifest"]["modules"]}
        old_rows = {}
        for row in previous["declarations"].values():
            old_rows.setdefault(row["file"], []).append(row)
        for current in module_manifest:
            old = old_modules.get(current["file"])
            rows = old_rows.get(current["file"], [])
            if (current["dep_hash"] is not None and old is not None
                and all(old.get(k) == value for k, value in current.items())
                and old.get("declaration_count") == len(rows)):
                declarations.extend(rows)
                reused.add(current["file"])
    pending = [m for m in module_inputs if m.source not in reused]
    batches = planned if planned is not None else [
        pending[offset:offset + batch_size] for offset in range(0, len(pending), batch_size)]
    for batch in batches:
        output = _run_export(repo_root, artifact_dir, batch, env, use_lake, timeout, runner)
        declarations.extend(_parse_export(output, batch, namespace, source_digests,
                                          {m.source: (repo_root / m.source).read_text() for m in batch}))

    declarations.sort(key=lambda record: (record["fqn"], record["module"], record["file"]))
    origins: dict[str, str] = {}
    for declaration in declarations:
        fqn = declaration["fqn"]
        if fqn in origins:
            raise DuplicateDeclarationError(
                f"duplicate declaration FQN {fqn}: {origins[fqn]} and {declaration['file']}"
            )
        origins[fqn] = declaration["file"]
    payload = b"".join(_json_bytes(declaration) + b"\n" for declaration in declarations)
    counts = {}
    for row in declarations:
        counts[row["file"]] = counts.get(row["file"], 0) + 1
    for module in module_manifest:
        module["declaration_count"] = counts.get(module["file"], 0)
    manifest = {
        **reuse_identity,
        "reused_module_count": len(reused),
        "exported_module_count": len(pending),
        "format": FORMAT_VERSION,
        "namespace": namespace,
        "commit": commit,
        "toolchain": toolchain,
        "declaration_count": len(declarations),
        "declarations_file": output_path.name,
        "declarations_sha256": _sha256(payload),
        "exporter_sha256": _file_sha256(EXPORTER),
        "module_list_sha256": _sha256(_json_bytes(requested_sources)),
        "modules": module_manifest,
        "excluded_modules": excluded,
    }
    if planned is not None:
        groups = [[item.source for item in batch] for batch in planned]
        manifest["render_batches_sha256"] = _sha256(_json_bytes(groups))
        manifest["render_batch_count"] = len(groups)
    _atomic_write(output_path, payload)
    _atomic_write(sidecar, json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                      indent=2).encode("utf-8") + b"\n")
    return manifest


def load_declarations(path: str | Path) -> list[dict[str, Any]]:
    """Read registry JSONL and reject malformed rows, stale digests and duplicate FQNs."""
    registry_path = Path(path)
    declarations: list[dict[str, Any]] = []
    origins: dict[str, str] = {}
    required = {"fqn", "module", "file", "type", "statement", "statement_sha256",
                "source_sha256", "range", "selection_range"}
    for line_number, line in enumerate(registry_path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise DeclarationError(f"{registry_path}:{line_number}: invalid JSON") from error
        if not isinstance(row, dict) or not required.issubset(row):
            raise DeclarationError(f"{registry_path}:{line_number}: incomplete declaration")
        if "note" in row and not isinstance(row["note"], str):
            raise DeclarationError(f"{registry_path}:{line_number}: invalid declaration note")
        if row["statement"] != _statement(row["fqn"], row["type"]):
            raise DeclarationError(f"{registry_path}:{line_number}: statement/type mismatch")
        if row["statement_sha256"] != _sha256(row["statement"].encode("utf-8")):
            raise DeclarationError(f"{registry_path}:{line_number}: statement digest mismatch")
        if not isinstance(row["source_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", row["source_sha256"]):
            raise DeclarationError(f"{registry_path}:{line_number}: invalid source digest")
        if row["fqn"] in origins:
            raise DuplicateDeclarationError(
                f"duplicate declaration FQN {row['fqn']}: {origins[row['fqn']]} and {row['file']}"
            )
        origins[row["fqn"]] = row["file"]
        declarations.append(row)
    return declarations


def load_verified_registry(path: str | Path, code_snapshot: str | Path, *,
                           manifest_path: str | Path | None = None) -> dict[str, Any]:
    """Verify the exact source commit, JSONL digest, and source inventory of an export.

    A declaration cannot become trusted merely by appearing in a task payload.
    The registry and its exporter sidecar are evidence from the pinned compiled
    snapshot. Check every row against its manifest module and Git source.
    """
    path = Path(path)
    root = Path(code_snapshot).resolve()
    sidecar = Path(manifest_path) if manifest_path else path.with_suffix(".manifest.json")
    manifest = json.loads(sidecar.read_text(encoding="utf-8"))
    if (manifest.get("format") != FORMAT_VERSION or
        manifest.get("commit") != _resolve_commit(root) or
        manifest.get("toolchain") != (root / "lean-toolchain").read_text().strip() or
        manifest.get("declarations_file") != path.name or
        manifest.get("declarations_sha256") != _file_sha256(path)):
        raise SnapshotError("registry sidecar does not match the fixed snapshot")
    namespace = manifest.get("namespace")
    if not isinstance(namespace, str) or not NAMESPACE_RE.fullmatch(namespace):
        raise SnapshotError("invalid registry library namespace")
    tracked = set(subprocess.check_output(["git", "-C", str(root), "ls-files"], text=True).splitlines())
    changed = set(subprocess.check_output(["git", "-C", str(root), "diff", "--name-only", "HEAD"], text=True).splitlines())
    modules = {}
    for entry in manifest["modules"]:
        file = entry["file"]
        source = root / file
        if (file in modules or file not in tracked or file in changed or
            not file.startswith(namespace.replace(".", "/") + "/") or not source.resolve().is_relative_to(root) or
            not source.is_file() or _file_sha256(source) != entry["source_sha256"] or
            entry["module"] != ".".join(PurePosixPath(file).with_suffix("").parts) or
            set(entry.get("artifacts", {})) != set(ARTIFACT_SUFFIXES) or
            any(not re.fullmatch(r"[0-9a-f]{64}", value)
                for value in entry["artifacts"].values())):
            raise SnapshotError(f"invalid or changed registry source {file}")
        modules[file] = entry
    rows = load_declarations(path)
    if len(rows) != manifest["declaration_count"]:
        raise SnapshotError("registry declaration count mismatch")
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["file"]] = counts.get(row["file"], 0) + 1
        entry = modules.get(row["file"])
        if (entry is None or row["module"] != entry["module"] or
            row["source_sha256"] != entry["source_sha256"]):
            raise SnapshotError(f"declaration/module evidence mismatch: {row['fqn']}")
    for file, entry in modules.items():
        if "declaration_count" in entry and entry["declaration_count"] != counts.get(file, 0):
            raise SnapshotError(f"registry module declaration count mismatch: {file}")
    return {"declarations": {row["fqn"]: row for row in rows},
            "modules": [entry["module"] for entry in modules.values()],
            "manifest": manifest}


def combine_verified_registries(*registries: dict[str, Any]) -> dict[str, Any]:
    """Combine exact compiled namespace exports without duplicate ownership."""
    declarations = {}
    modules = set()
    manifests = []
    for registry in registries:
        overlap = declarations.keys() & registry["declarations"].keys()
        if overlap:
            raise DuplicateDeclarationError("duplicate FQN across registries: " + ", ".join(sorted(overlap)[:5]))
        if modules.intersection(registry["modules"]):
            raise DuplicateDeclarationError("duplicate module across registries")
        declarations.update(registry["declarations"])
        modules.update(registry["modules"])
        manifests.append(registry["manifest"])
    return {"declarations": declarations, "modules": sorted(modules), "manifests": manifests}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, required=True, help="Fixed Dev/Staging/Public source checkout")
    parser.add_argument("--commit", required=True, help="Required full source commit SHA")
    parser.add_argument("--artifact-dir", type=Path,
                        help="Compiled module root (default: REPO_ROOT/.lake/build/lib/lean)")
    parser.add_argument("--modules", "--module-list", dest="modules", type=Path, required=True,
                        help="Fixed JSON array or newline-delimited list of Lean source paths")
    parser.add_argument("--namespace", required=True, help="Library namespace, for example Qatlib or QatlibDev")
    parser.add_argument("--out", type=Path, required=True, help="Output declarations.jsonl path")
    parser.add_argument("--manifest", type=Path, help="Manifest path (default: OUT stem + .manifest.json)")
    parser.add_argument("--lean-path", type=Path, action="append", default=[],
                        help="Additional fixed dependency artifact root; repeatable")
    parser.add_argument("--previous-registry", type=Path,
                        help="Registry from independently verified prior CI")
    parser.add_argument("--previous-snapshot", type=Path,
                        help="Exact Git checkout for the prior registry")
    parser.add_argument("--previous-manifest-sha256",
                        help="Independently trusted prior manifest digest (not a file-supplied value)")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--render-batches", type=Path,
                        help="JSON partition of included Lean files for a full export with stable notation")
    parser.add_argument("--timeout", type=float, default=300, help="Per-batch timeout in seconds")
    args = parser.parse_args(argv)
    artifacts = args.artifact_dir or args.repo_root / ".lake/build/lib/lean"
    try:
        manifest = build_declaration_registry(
            args.repo_root, artifacts, read_module_list(args.modules),
            namespace=args.namespace, commit=args.commit, out=args.out,
            manifest_path=args.manifest, batch_size=args.batch_size, timeout=args.timeout,
            render_batches=args.render_batches,
            extra_lean_paths=args.lean_path,
            previous_registry=args.previous_registry,
            previous_snapshot=args.previous_snapshot,
            previous_manifest_sha256=args.previous_manifest_sha256,
        )
    except DeclarationError as error:
        parser.exit(1, f"error: {error}\n")
    print(json.dumps({
        "declarations": str(args.out),
        "declaration_count": manifest["declaration_count"],
        "reused_module_count": manifest["reused_module_count"],
        "exported_module_count": manifest["exported_module_count"],
        "declarations_sha256": manifest["declarations_sha256"],
    }, sort_keys=True))
    return 0


__all__ = [
    "ArtifactError", "DeclarationError", "DuplicateDeclarationError", "ExportError",
    "FORMAT_VERSION", "ModuleInput", "SnapshotError", "build_declaration_registry",
    "load_declarations", "load_verified_registry", "combine_verified_registries", "is_reusable_declaration", "main", "read_module_list",
]
