"""Deterministic Metadata v4 public projection and external pairing receipt.

This module owns the public allowlist and release-candidate audit. It reads an
immutable Metadata commit through Git, delegates Metadata semantics to the
shared store/schema/index modules, and never publishes or mutates a checkout.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .reader_view import make_reader_view, complete_reader_view, bibliography_view

SCHEMA_VERSION = 4
# The initial v4 release predates incremental transitions. Only its exact,
# immutable published pairing may be replayed without a transition receipt.
HISTORICAL_PAIRS = {
    ("280cf94692e2d5906c9701c56a3ab0b8adc40e50",
     "724710d0eb110c0f5c28c9e1efa3a9e8f2c251d7"),
}
SHA_RE = re.compile(r"[0-9a-f]{40}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
FQN_RE = re.compile(r"[^\s]+")
PRIVATE_PATH_RE = re.compile(
    # Match a local absolute path at a prose/token boundary, not an HTTP URL
    # such as https://university.example/home/author or a mathematical ratio.
    r"""(?:^|[\s"'(`=\[])\s*(?:/(?:home|Users|root|tmp|var/tmp|private)(?:/|$)|[A-Za-z]:/(?![/\s])|[A-Za-z]:\\(?:[^\\\s{}]+\\|[^\\\s{}]+\.[A-Za-z0-9]+\b))|file:///(?:home|Users|root|tmp|var/tmp|private)(?:/|$)""",
    re.IGNORECASE,
)
PRIVATE_REPOSITORY_RE = re.compile(
    r"https?://(?:github\.com/quantum-atlas-ai/(?:qatlib-dev|qatlib-staging)(?:[/#?]|$)|git\.chenzhaoyun\.com(?:[/#?]|$))",
    re.IGNORECASE,
)
PRIVATE_KEYS = frozenset(
    {
        "api_key",
        "audit",
        "audits",
        "credential",
        "credentials",
        "internal",
        "ledger",
        "local_path",
        "log",
        "logs",
        "open_question",
        "open_questions",
        "openquestions",
        "password",
        "private",
        "private_path",
        "secret",
        "task",
        "tasks",
        "temporary",
        "token",
    }
)
PRIVATE_SUFFIXES = (
    "_audit",
    "_credentials",
    "_ledger",
    "_log",
    "_private",
    "_secret",
    "_task",
    "_token",
)
PUBLIC_DATA_PATHS = (
    "metadata/manifest.json",
    "metadata/domains.json",
    "metadata/papers.json",
    "metadata/theorems.json",
    "metadata/theorem_notes.json",
    "metadata/theorems/*.json",
    "metadata/references.bib",
    "metadata/reader/catalog.json",
    "metadata/reader/papers/*.json",
    "metadata/reader/units/*.json",
    "metadata/units.json",
    "metadata/papers/*.json",
    "metadata/units/Concepts/*.json",
    "metadata/units/Foundations/*.json",
    "metadata/schemas/v4/*.json",
)
CANDIDATE_TREE_PATHS = (
    "LICENSE",
    "NOTICE",
    "README.md",
    "README.en.md",
    ".gitignore",
    "pyproject.toml",
    ".github/workflows/metadata-pages.yml",
    ".github/workflows/metadata-validation.yml",
    "docs/conf.py",
    "docs/index.rst",
    "docs/requirements.txt",
    "docs/en/*.rst",
    "docs/zh/*.rst",
    "docs/_static/*",
    "docs/metadata-format.md",
    "docs/reader.md",
    "metadata/manifest.json",
    "metadata/domains.json",
    "metadata/papers.json",
    "metadata/theorems.json",
    "metadata/theorem_notes.json",
    "metadata/theorems/*.json",
    "metadata/references.bib",
    "metadata/reader/catalog.json",
    "metadata/reader/papers/*.json",
    "metadata/reader/units/*.json",
    "metadata/units.json",
    "metadata/papers/*.json",
    "metadata/units/Concepts/*.json",
    "metadata/units/Foundations/*.json",
    "metadata/schemas/v4/*.json",
    "python/qatlib_metadata/**",
    "scripts/export_public.py",
    "scripts/v4/**",
    "tests/v4/**",
)
FORBIDDEN_CANDIDATE_PARTS = frozenset(
    {
        ".git",
        ".github",
        "TASK",
        "archive",
        "attempts",
        "cache",
        "logs",
        "metadata-v3",
        "openquestions",
        "OpenQuestions",
        "provenance",
        "queue",
        "sources",
        "tmp",
    }
)
FORBIDDEN_CANDIDATE_MARKERS = (
    "audit",
    "claim-audit",
    "openquestion",
    "source-original",
    "source_original",
    "task-ledger",
    "task_ledger",
)


class ExportError(ValueError):
    """A public export or candidate audit failed its integrity gate."""


def canonical_bytes(value: Any) -> bytes:
    """Return stable UTF-8 JSON bytes without insignificant whitespace."""

    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require_sha(value: str, label: str) -> str:
    if not isinstance(value, str) or not SHA_RE.fullmatch(value):
        raise ExportError(f"{label} must be a full lowercase Git commit SHA")
    return value


def _git(repo: Path, *arguments: str, text: bool = False) -> Any:
    try:
        return subprocess.check_output(
            ["git", "-C", os.fspath(repo), *arguments],
            stderr=subprocess.PIPE,
            text=text,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        detail = getattr(error, "stderr", None) or str(error)
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", "replace")
        raise ExportError(f"git {' '.join(arguments)} failed: {detail.strip()}") from error


def _commit(repo: Path, revision: str, label: str) -> str:
    revision = _require_sha(revision, label)
    actual = _git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}", text=True).strip()
    if actual != revision:
        raise ExportError(f"{label} does not name the exact commit {revision}")
    return revision


def _tree_paths(repo: Path, revision: str) -> list[str]:
    output = _git(repo, "ls-tree", "-r", "-z", "--name-only", revision)
    return sorted(path for path in output.decode("utf-8").split("\0") if path)


def _read_blob(repo: Path, revision: str, path: str) -> bytes:
    return _git(repo, "show", f"{revision}:{path}")


def _matches(path: str, patterns: Iterable[str]) -> bool:
    candidate = PurePosixPath(path)
    return any((candidate.is_relative_to(PurePosixPath(pattern[:-3])) if pattern.endswith("/**") else candidate.match(pattern)) for pattern in patterns)


def _load_json_bytes(data: bytes, path: str) -> Any:
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ExportError(f"{path} is not strict UTF-8 JSON") from error


def _private_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return normalized in PRIVATE_KEYS or normalized.endswith(PRIVATE_SUFFIXES)


def _walk(value: Any, path: str) -> Iterator[tuple[str, str, Any]]:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ExportError(f"{path} contains a non-string object key")
            child_path = f"{path}.{key}"
            yield child_path, key, child
            yield from _walk(child, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk(child, f"{path}[{index}]")


def _reject_private_data(value: Any, path: str) -> None:
    # A theorem index is keyed by public Lean identities rather than by
    # metadata field names. "source_ledger" is a perfectly valid mathematical
    # theorem suffix. The exact registry and index schema validate these keys;
    # still inspect every nested field/value for private or process data.
    theorem_map = path == "metadata/theorems.json" or bool(
        re.fullmatch(r"metadata/theorems/[0-9a-f]\.json", path)
    )
    if theorem_map and isinstance(value, Mapping) and all(
        isinstance(k, str) and FQN_RE.fullmatch(k) and isinstance(v, Mapping)
        and isinstance(v.get("module"), str) and v["module"].startswith("Qatlib.")
        and {"file", "statement", "statement_sha256", "paper_links"} <= set(v)
        for k, v in value.items()
    ):
        for fqn, row in value.items():
            _reject_private_data(row, f"{path}.{fqn}")
        return
    if path == "metadata/theorem_notes.json" and isinstance(value, Mapping):
        # Keys are exact declaration names and are separately validated against
        # the registry by the shared index builder.
        for fqn, row in value.items():
            _reject_private_data(row, f"{path}.{fqn}")
        return
    for location, key, child in _walk(value, path):
        if _private_key(key):
            raise ExportError(f"private or process field is not public: {location}")
        if isinstance(child, str) and PRIVATE_PATH_RE.search(child):
            raise ExportError(f"private machine path is not public: {location}")
        if isinstance(child, str) and PRIVATE_REPOSITORY_RE.search(child):
            raise ExportError(f"private repository link is not public: {location}")
        if isinstance(child, str) and any(
            marker in child.lower()
            for marker in ("-----begin private key-----", "authorization:", "bearer ")
        ):
            raise ExportError(f"credential material is not public: {location}")


def _fqns(value: Any) -> Iterator[str]:
    for location, key, child in _walk(value, "metadata"):
        if key == "fqn" and isinstance(child, str):
            yield child
        elif key in {"theorems", "theorem_index"} and isinstance(child, Mapping):
            for fqn in child:
                if isinstance(fqn, str) and FQN_RE.fullmatch(fqn):
                    yield fqn


def load_declarations(path: Path, public_commit: str) -> dict[str, dict[str, Any]]:
    """Load the declaration registry exported from one exact Public commit."""

    declarations: dict[str, dict[str, Any]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise ExportError(f"cannot read declaration registry: {path}") from error
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        record = _load_json_bytes(line.encode("utf-8"), f"{path}:{number}")
        if not isinstance(record, dict) or not isinstance(record.get("fqn"), str):
            raise ExportError(f"declaration registry line {number} requires a string fqn")
        if record.get("commit", public_commit) != public_commit:
            raise ExportError(f"declaration registry line {number} belongs to another commit")
        fqn = record["fqn"]
        if not FQN_RE.fullmatch(fqn) or fqn.startswith("QatlibDev."):
            raise ExportError(f"declaration registry contains a non-public FQN: {fqn}")
        if fqn in declarations:
            raise ExportError(f"declaration registry contains a duplicate FQN: {fqn}")
        declarations[fqn] = record
    if not declarations:
        raise ExportError("declaration registry is empty")
    return declarations


def _verify_declaration_files(
    public_repo: Path, public_commit: str, declarations: Mapping[str, Mapping[str, Any]]
) -> None:
    tree = set(_tree_paths(public_repo, public_commit))
    for fqn, declaration in declarations.items():
        source = declaration.get("file")
        if source is None:
            continue
        if not isinstance(source, str) or source not in tree:
            raise ExportError(f"declaration {fqn} is absent from the pinned Public tree")
        if not source.startswith("Qatlib/") or not source.endswith(".lean"):
            raise ExportError(f"declaration {fqn} has a non-public source file")


def _shared_modules() -> tuple[Any, Any, Any]:
    try:
        store = importlib.import_module("qatlib_metadata.store")
        schema = importlib.import_module("qatlib_metadata.schema")
        indexes = importlib.import_module("qatlib_metadata.indexes")
    except ImportError as error:
        raise ExportError("shared qatlib_metadata store/schema/indexes modules are required") from error
    return store, schema, indexes


def _built_index(built: Any, names: Sequence[str]) -> Mapping[str, Any]:
    if not isinstance(built, Mapping):
        raise ExportError("shared indexes.build_indexes must return a mapping")
    result: dict[str, Any] = {}
    for name in names:
        for candidate in (name, f"metadata/{name}", name.removesuffix(".json")):
            if candidate in built:
                result[name] = built[candidate]
                break
    return result


def _validate_shared_tree(
    root: Path,
    public_commit: str,
    declarations: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    store_module, schema_module, indexes_module = _shared_modules()
    expected = {"schema_version": SCHEMA_VERSION, "public_commit": public_commit}
    registry = declarations
    try:
        findings = schema_module.validate_tree(root, expected, registry)
        if findings:
            raise ExportError("shared validation failed: " + "; ".join(map(str, findings[:10])))
        store = store_module.MetadataStore.open(root, public_commit)
        built = indexes_module.build_indexes(root, registry)
    except ExportError:
        raise
    except Exception as error:
        raise ExportError(f"shared Metadata validation failed: {error}") from error

    committed = {
        name: value for name,value in (("papers.json",store.papers_index()),("units.json",store.units_index()),("theorems.json",store.theorems_index()))
    }
    rebuilt = _built_index(built, tuple(committed))
    if set(rebuilt) != set(committed):
        raise ExportError("shared indexes did not return papers, units and theorems indexes")
    for name, value in committed.items():
        if canonical_bytes(rebuilt[name]) != canonical_bytes(value):
            raise ExportError(f"committed {name} differs from the shared index build")
    return complete_reader_view(make_reader_view(store), root)


def _manifest_libraries(manifest: Any) -> list[Mapping[str, Any]]:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise ExportError("manifest must use schema version 4")
    libraries = manifest.get("libraries")
    if not isinstance(libraries, list) or not libraries:
        raise ExportError("manifest requires at least one library pin")
    return libraries


def _validate_manifest(manifest: Any, metadata_commit: str, public_commit: str) -> None:
    libraries = _manifest_libraries(manifest)
    namespaces = set()
    for library in libraries:
        if not isinstance(library, dict):
            raise ExportError("manifest library entries must be objects")
        commit = library.get("commit")
        namespace = library.get("namespace")
        if commit == metadata_commit:
            raise ExportError("manifest must not reference its own Metadata commit")
        if commit != public_commit:
            raise ExportError("manifest commit does not match the requested Public commit")
        if namespace != "Qatlib":
            raise ExportError("a Public projection may only pin the Qatlib namespace")
        namespaces.add(namespace)
    if namespaces != {"Qatlib"}:
        raise ExportError("manifest must pin exactly the Qatlib namespace")


def _validate_public_metadata(
    files: Mapping[str, bytes], metadata_commit: str, public_commit: str
) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for path, data in files.items():
        if not path.endswith(".json"):
            continue
        value = _load_json_bytes(data, path)
        _reject_private_data(value, path)
        parsed[path] = value
    manifest = parsed.get("metadata/manifest.json")
    if manifest is None:
        raise ExportError("public tree is missing metadata/manifest.json")
    _validate_manifest(manifest, metadata_commit, public_commit)
    return parsed


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _tree_digest(files: Mapping[str, bytes]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(files[path])
        digest.update(b"\0")
    return digest.hexdigest()


def export_public(
    metadata_commit: str,
    code_commit: str,
    out: Path,
    *,
    metadata_repo: Path,
    public_repo: Path,
    declarations: Path,
    receipt: Path | None = None,
    transition: dict | None = None,
) -> dict[str, Any]:
    """Export one exact Metadata v4 commit and return its pairing receipt.

    ``out`` and ``receipt`` must not exist. The receipt is deliberately
    external to ``out`` so it can bind the complete output digest without a
    self-referential file digest. No tag, branch, remote or checkout is
    modified.
    """

    metadata_commit = _commit(metadata_repo, metadata_commit, "metadata revision")
    public_commit = _commit(public_repo, code_commit, "Public commit")
    if metadata_commit == public_commit:
        raise ExportError("metadata and Public commits must be distinct")
    if transition is None and (metadata_commit, public_commit) not in HISTORICAL_PAIRS:
        raise ExportError("formal v4 export requires a checked release transition")
    out = Path(out)
    receipt = Path(receipt) if receipt is not None else out.with_name(out.name + ".receipt.json")
    for destination in (out, receipt):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"expected a new export path: {destination}")

    from .declarations import load_verified_registry, DeclarationError
    try:
        verified = load_verified_registry(Path(declarations),Path(public_repo))
    except (DeclarationError,OSError,ValueError,KeyError) as exc:
        raise ExportError(f"compiled Public registry evidence is invalid: {exc}") from exc
    if verified["manifest"]["commit"]!=public_commit:
        raise ExportError("registry source pin does not match Public release")
    expected_files={path for path in _tree_paths(Path(public_repo),public_commit)
                    if path.startswith("Qatlib/") and path.endswith(".lean")}
    actual_files={row["file"] for row in verified["manifest"]["modules"]}
    if expected_files!=actual_files:
        raise ExportError("compiled registry does not cover all Public module files")
    registry=verified["declarations"]
    _verify_declaration_files(Path(public_repo), public_commit, registry)
    metadata_paths = [
        path for path in _tree_paths(metadata_repo, metadata_commit) if _matches(path, PUBLIC_DATA_PATHS)
    ]
    required = {
        "metadata/manifest.json",
        "metadata/domains.json",
        "metadata/papers.json",
        "metadata/theorems.json",
        "metadata/units.json",
    }
    missing = sorted(required.difference(metadata_paths))
    if missing:
        raise ExportError(f"metadata commit is missing required v4 files: {', '.join(missing)}")
    files = {path: _read_blob(metadata_repo, metadata_commit, path) for path in metadata_paths}
    parsed = _validate_public_metadata(files, metadata_commit, public_commit)
    # JSON Schema describes fields, not declaration references: e.g. the
    # papers-index schema defines "theorems": {"type": ..., "minimum": ...}.
    # Keep privacy scanning schemas above, but only enumerate references from
    # actual curated/generated data. Shared validation still checks the
    # complete theorem inventory and all Paper/Unit bindings against registry.
    metadata_fqns = {fqn for path, value in parsed.items()
                     if not path.startswith("metadata/schemas/v4/")
                     for fqn in _fqns(value)}
    unknown = sorted(metadata_fqns.difference(registry))
    if unknown:
        raise ExportError(f"metadata references FQNs absent from pinned Public declarations: {unknown}")

    with tempfile.TemporaryDirectory(dir=out.parent) as temporary:
        staged = Path(temporary) / "public"
        staged.mkdir()
        for path, data in files.items():
            _write_file(staged / path, data)
        reader_view = _validate_shared_tree(staged, public_commit, verified)
        transition_digest = None
        if transition is not None:
            from .transition import capture_snapshot, recompute_release_receipt
            from .store import MetadataStore
            from .common import read_json, digest_json
            try:
                checked = read_json(Path(transition["receipt"]))
                if not checked.get("plan", {}).get("formal_base"):
                    raise ValueError("transition lacks formal Metadata base tag")
                base = MetadataStore.open(Path(transition["base"]))
                old = capture_snapshot(Path(transition["old_registry"]), Path(transition["old_code"]))
                candidate = capture_snapshot(Path(transition["candidate_registry"]), Path(transition["candidate_code"]))
                final = capture_snapshot(Path(declarations), Path(public_repo))
                recompute_release_receipt(base, MetadataStore.open(staged), old, candidate, final, checked,
                                          source_artifacts=read_json(Path(transition["sources"])),
                                          relocation=(read_json(Path(transition["relocation"]))
                                                      if transition.get("relocation") else None))
                transition_digest = digest_json(checked)
            except (ValueError, OSError, KeyError, RuntimeError) as exc:
                raise ExportError(f"release transition verification failed: {exc}") from exc

        if (staged / "metadata/reader/catalog.json").is_file():
            from .web_reader import generate
            generate(staged, check=True)
        reader_data = canonical_bytes(reader_view)
        _write_file(staged / "reader-view.json", reader_data)
        output_files = dict(files)
        output_files["reader-view.json"] = reader_data
        listing = "".join(
            f"{sha256_bytes(output_files[path])}  {path}\n" for path in sorted(output_files)
        ).encode("ascii")
        _write_file(staged / "SHA256SUMS", listing)
        output_files["SHA256SUMS"] = listing
        tree_sha256 = _tree_digest(output_files)
        pairing = {
            "format": "qatlib-metadata-release-pairing",
            "format_version": 1,
            "schema_version": SCHEMA_VERSION,
            "output": out.name,
            "metadata_commit": metadata_commit,
            "public_commit": public_commit,
            "declarations_sha256": sha256_bytes(Path(declarations).read_bytes()),
            "tree_sha256": tree_sha256,
            "files": {
                path: sha256_bytes(output_files[path]) for path in sorted(output_files)
            },
        }
        if transition_digest is not None:
            pairing["transition_sha256"] = transition_digest
        # Receipt must be written before the public tree becomes visible.
        # On publication failure, remove only this newly created receipt.
        if receipt.resolve().is_relative_to(out.resolve()):
            raise ValueError("pairing receipt must be outside its output tree")
        from .common import atomic_write
        atomic_write(receipt, canonical_bytes(pairing), raw=True)
        try:
            staged.rename(out)
        except BaseException:
            receipt.unlink(missing_ok=True)
            raise
    return pairing


def verify_export_receipt(path: Path) -> dict[str, Any]:
    """Verify an external pairing receipt against its complete output tree."""

    path = Path(path)
    pairing = _load_json_bytes(path.read_bytes(), os.fspath(path))
    if not isinstance(pairing, dict) or pairing.get("format") != "qatlib-metadata-release-pairing":
        raise ExportError("not a Metadata release pairing receipt")
    if pairing.get("format_version") != 1 or pairing.get("schema_version") != SCHEMA_VERSION:
        raise ExportError("unsupported pairing receipt version")
    output = pairing.get("output")
    if not isinstance(output, str) or output in {"", ".", ".."} or "/" in output or "\\" in output:
        raise ExportError("pairing receipt has no safe output directory name")
    root = path.with_name(output)
    if not root.is_dir() or root.is_symlink():
        raise ExportError("paired output directory is missing or unsafe")
    _require_sha(pairing.get("metadata_commit"), "Metadata commit")
    _require_sha(pairing.get("public_commit"), "Public commit")
    files = pairing.get("files")
    if not isinstance(files, dict) or not files:
        raise ExportError("pairing receipt has no file digests")
    actual_files: dict[str, bytes] = {}
    for relative, expected in files.items():
        if not isinstance(relative, str) or not isinstance(expected, str) or not SHA256_RE.fullmatch(expected):
            raise ExportError("pairing receipt contains an invalid file digest")
        relative_path = PurePosixPath(relative)
        if relative_path.is_absolute() or ".." in relative_path.parts or "\\" in relative or relative_path.as_posix() != relative:
            raise ExportError("paired file path is not canonical")
        candidate = root / relative
        if not candidate.resolve().is_relative_to(root.resolve()) or candidate.is_symlink():
            raise ExportError("paired file is outside its root or is a symbolic link")
        try:
            data = candidate.read_bytes()
        except OSError as error:
            raise ExportError(f"paired file is missing: {relative}") from error
        if sha256_bytes(data) != expected:
            raise ExportError(f"paired file digest mismatch: {relative}")
        actual_files[relative] = data
    physical = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file() or path.is_symlink()}
    if physical != set(files) or "SHA256SUMS" not in files:
        raise ExportError("paired output file set differs from receipt")
    if sha256_bytes(actual_files["SHA256SUMS"]) != files["SHA256SUMS"]:
        raise ExportError("SHA256SUMS digest mismatch")
    listing = actual_files["SHA256SUMS"].decode("ascii")
    listed = dict(reversed(line.split("  ", 1)) for line in listing.splitlines())
    if listed != {path: digest for path, digest in files.items() if path != "SHA256SUMS"}:
        raise ExportError("SHA256SUMS does not match the receipt file set")
    if _tree_digest(actual_files) != pairing.get("tree_sha256"):
        raise ExportError("paired tree digest mismatch")
    if (pairing["metadata_commit"], pairing["public_commit"]) not in HISTORICAL_PAIRS:
        transition_sha = pairing.get("transition_sha256")
        manifest = _load_json_bytes(actual_files["metadata/manifest.json"], "metadata/manifest.json")
        if not isinstance(transition_sha, str) or not SHA256_RE.fullmatch(transition_sha) or manifest.get("transition_sha256") != transition_sha:
            raise ExportError("paired release transition digest missing or inconsistent")
    return pairing


def package_reader_archive(receipt_path: Path, destination: Path) -> dict[str, Any]:
    """Pack a verified paired tree reproducibly and recheck every archived file.

    The output is an immutable GitHub Release asset, not another Metadata
    authority. No archive path, owner, mode or timestamp depends on the host.
    """
    import gzip
    import tarfile

    receipt_path, destination = Path(receipt_path), Path(destination)
    pair = verify_export_receipt(receipt_path)
    root = receipt_path.with_name(pair["output"])
    # Exclusive creation prevents accidentally replacing an existing asset.
    with destination.open("xb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as gz:
            with tarfile.open(fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT) as archive:
                for path in [root, *sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix())]:
                    if path.is_symlink():
                        raise ExportError("symbolic link in paired reader tree")
                    name = root.name + ("/" + path.relative_to(root).as_posix() if path != root else "")
                    member = tarfile.TarInfo(name)
                    member.uid = member.gid = member.mtime = 0
                    member.uname = member.gname = ""
                    if path.is_dir():
                        member.type, member.mode = tarfile.DIRTYPE, 0o755
                        archive.addfile(member)
                    elif path.is_file():
                        member.size, member.mode = path.stat().st_size, 0o644
                        with path.open("rb") as f:
                            archive.addfile(member, f)
                    else:
                        raise ExportError("unexpected reader tree entry")
    actual = {}
    with tarfile.open(destination, "r:gz") as archive:
        for member in archive:
            if member.isfile():
                f = archive.extractfile(member)
                if f is None:
                    raise ExportError("missing archived reader content")
                with f:
                    digest = hashlib.file_digest(f, "sha256").hexdigest()
                relative = member.name.removeprefix(root.name + "/")
                if relative in actual:
                    raise ExportError("duplicate archive path")
                actual[relative] = digest
    if actual != pair["files"]:
        raise ExportError("reader archive digest set differs from pairing")
    with destination.open("rb") as f:
        archive_digest = hashlib.file_digest(f, "sha256").hexdigest()
    return {"archive_sha256": archive_digest, "files": len(actual),
            "public_commit": pair["public_commit"], "metadata_commit": pair["metadata_commit"]}


def load_reader_view(receipt_path: Path, expected_public: str | None = None) -> dict[str, Any]:
    """Open a verified paired reader artifact; renderers do not parse Metadata."""
    receipt_path = Path(receipt_path)
    pairing = verify_export_receipt(receipt_path)
    if expected_public is not None and pairing["public_commit"] != expected_public:
        raise ExportError("Metadata reader is paired with a different Public commit")
    root = receipt_path.with_name(pairing["output"])
    view = _load_json_bytes((root / "reader-view.json").read_bytes(), "reader-view.json")
    view = complete_reader_view(view, root)
    _validate_manifest(view["manifest"], pairing["metadata_commit"], pairing["public_commit"])
    return {"root": root, "pairing": pairing, "view": view,
            "bibliography": bibliography_view(view)}


def export_legacy(repo: Path, revision: str, destination: Path) -> None:
    """Replay the historical two-file bibliography export at an old commit."""

    repo = Path(repo)
    revision = _commit(repo, revision, "metadata revision")
    head = _git(repo, "rev-parse", "HEAD", text=True).strip()
    if revision == head:
        raise ExportError("legacy export is restricted to historical commits")
    try:
        _git(repo, "merge-base", "--is-ancestor", revision, head)
    except ExportError as error:
        raise ExportError("legacy revision must be an ancestor of the checkout HEAD") from error
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"expected a new export directory: {destination}")
    data = _read_blob(Path(repo), revision, "public/metadata/papers.json")
    if not isinstance(_load_json_bytes(data, "public/metadata/papers.json"), dict):
        raise ExportError("expected a public paper registry")
    info = {"revision": revision, "sha256": sha256_bytes(data)}
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        result = Path(temporary) / "metadata"
        result.mkdir()
        _write_file(result / "papers.json", data)
        _write_file(result / "source.json", canonical_bytes(info))
        result.rename(destination)


def audit_candidate_tree(root: Path) -> dict[str, Any]:
    """Audit a proposed open-source repository tree without publishing it."""

    root = Path(root)
    if not root.is_dir():
        raise ExportError("candidate tree must be a directory")
    included: list[str] = []
    rejected: list[str] = []
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        relative = path.relative_to(root).as_posix()
        parts = set(PurePosixPath(relative).parts)
        lowered = relative.lower()
        if (
            (parts.intersection(FORBIDDEN_CANDIDATE_PARTS) and relative not in {".github/workflows/metadata-pages.yml", ".github/workflows/metadata-validation.yml"})
            or any(marker in lowered for marker in FORBIDDEN_CANDIDATE_MARKERS)
            or not _matches(relative, CANDIDATE_TREE_PATHS)
        ):
            rejected.append(relative)
            continue
        if path.suffix == ".json":
            _reject_private_data(_load_json_bytes(path.read_bytes(), relative), relative)
        elif PRIVATE_PATH_RE.search(relative):
            rejected.append(relative)
            continue
        included.append(relative)
    required = {"LICENSE", "pyproject.toml", "metadata/manifest.json"}
    missing = sorted(required.difference(included))
    return {"included": included, "rejected": rejected, "missing": missing, "ready": not rejected and not missing}
