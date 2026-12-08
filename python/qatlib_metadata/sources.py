"""Deterministic Metadata v4 source acquisition and inventory."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Iterable


TEXT_SUFFIXES = {".txt", ".md", ".markdown"}
SOURCE_SUFFIXES = TEXT_SUFFIXES | {".pdf", ".html", ".htm"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8") as stream:
        return json.load(stream)


def write_json_atomic(path: str | Path, data: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".source-", dir=str(target.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _paper_id_from_name(path: Path) -> str | None:
    stem = path.name
    for suffix in SOURCE_SUFFIXES:
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    return stem if stem and not stem.startswith(".") else None


def _candidate_record(path: Path) -> dict[str, Any]:
    record: dict[str, Any] = {
        "path": str(path.resolve()),
        "sha256": sha256_file(path),
        "paper_id": _paper_id_from_name(path),
        "format": path.suffix.lower().lstrip("."),
    }
    if path.suffix.lower() in TEXT_SUFFIXES:
        record["text_sha256"] = sha256_bytes(path.read_bytes())
    sidecar = path.with_suffix(path.suffix + ".json")
    if sidecar.exists():
        record.update(load_json(sidecar))
    return record


def scan_local(roots: Iterable[str | Path]) -> list[dict[str, Any]]:
    """Scan read-only local source material without modifying any original file."""

    records: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for root in roots:
        root_path = Path(root)
        if not root_path.exists():
            continue
        if root_path.is_file() and root_path.suffix.lower() in SOURCE_SUFFIXES:
            paths = [root_path]
        else:
            paths = sorted(
                path
                for path in root_path.rglob("*")
                if path.is_file() and path.suffix.lower() in SOURCE_SUFFIXES
            )
        for path in paths:
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            records.append(_candidate_record(path))
    return records


def _versioned_ref(identity: dict[str, Any]) -> str | None:
    for key in ("source_ref", "arxiv_versioned"):
        value = identity.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        if value.startswith("http"):
            return value
        lowered = value.lower()
        if "arxiv" in lowered and "v" not in lowered.rsplit("/", 1)[-1]:
            raise ValueError(f"bare arXiv ID is not a fixed version: {value}")
        return value
    arxiv_id = identity.get("arxiv_id")
    version = identity.get("arxiv_version") or identity.get("version")
    if isinstance(arxiv_id, str) and arxiv_id.strip():
        if not isinstance(version, str) or not version.strip():
            raise ValueError(f"bare arXiv ID is not a fixed version: {arxiv_id}")
        return f"{arxiv_id}{version}"
    doi = identity.get("doi")
    if isinstance(doi, str) and doi.strip():
        return doi
    return None


def match_candidates(identity: dict[str, Any], sources: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return local candidates for an expected identity, strongest evidence first."""

    paper_id = identity.get("paper_id") or identity.get("id")
    expected_sha = identity.get("sha256")
    arxiv = identity.get("arxiv_id")
    version = identity.get("arxiv_version") or identity.get("version")
    candidates: list[dict[str, Any]] = []
    for source in sources:
        score = 0
        if paper_id and source.get("paper_id") == paper_id:
            score += 10
        if expected_sha and source.get("sha256") == expected_sha:
            score += 20
        if arxiv and source.get("arxiv_id") in {arxiv, f"{arxiv}{version or ''}"}:
            score += 5
        if score:
            candidate = dict(source)
            candidate["match_score"] = score
            candidates.append(candidate)
    return sorted(candidates, key=lambda item: (-int(item["match_score"]), item["path"]))


def fetch_versioned(
    ref: str,
    output: str | Path,
    expected_sha256: str | None = None,
    *,
    qatlas_cli: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Fetch an explicitly versioned artifact, never a floating latest reference."""

    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("source reference is empty")
    lowered = ref.lower()
    if "arxiv.org" in lowered or lowered.startswith("arxiv:") or "/abs/" in lowered:
        tail = ref.rstrip("/").rsplit("/", 1)[-1].split(":")[-1]
        if not re.search(r"v\d+$", tail):
            raise ValueError(f"bare arXiv ID is not a fixed version: {ref}")
    elif qatlas_cli is None and not ref.startswith("http"):
        raise ValueError(f"unsupported fixed source reference: {ref}")

    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        actual_sha = sha256_file(destination)
        if expected_sha256 and actual_sha != expected_sha256:
            raise ValueError(f"source hash mismatch: {actual_sha} != {expected_sha256}")
        return {"path": str(destination), "sha256": actual_sha, "origin": "cache"}

    if qatlas_cli:
        command = [qatlas_cli, "paper", "get", "markdown", ref, "--output", str(destination)]
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
        if completed.returncode == 202:
            return {"pending": True, "returncode": 202, "stderr": completed.stderr}
        if completed.returncode != 0:
            raise RuntimeError(
                f"QAtlas CLI failed ({completed.returncode}): {completed.stderr.strip()}"
            )
    else:
        request = urllib.request.Request(ref, headers={"User-Agent": "qatlib-metadata-v4/1"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read()
        destination.write_bytes(data)
    actual_sha = sha256_file(destination)
    if expected_sha256 and actual_sha != expected_sha256:
        destination.unlink(missing_ok=True)
        raise ValueError(f"source hash mismatch: {actual_sha} != {expected_sha256}")
    return {"path": str(destination), "sha256": actual_sha, "origin": "qatlas-cli" if qatlas_cli else "url"}


def materialize_text(source: dict[str, Any]) -> str:
    path = Path(source["path"])
    if path.suffix.lower() not in TEXT_SUFFIXES:
        raise ValueError(f"source requires external text conversion: {path}")
    return path.read_text(encoding="utf-8")


def register_source(
    paper: dict[str, Any],
    artifact: dict[str, Any],
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Register immutable source provenance; this never mutates the raw artifact."""

    path = Path(artifact["path"])
    if not path.is_file():
        raise ValueError(f"source artifact does not exist: {path}")
    raw_sha = sha256_file(path)
    record = {
        "paper_id": paper.get("paper_id") or paper.get("id"),
        "path": str(path.resolve()),
        "format": path.suffix.lower().lstrip("."),
        "sha256": raw_sha,
        "origin": artifact.get("origin", "local"),
        "version": paper.get("arxiv_version") or paper.get("version"),
        "ref": paper.get("source_ref") or paper.get("arxiv_versioned") or paper.get("arxiv_id"),
        "evidence": evidence or {},
    }
    if path.suffix.lower() in TEXT_SUFFIXES:
        record["text_sha256"] = sha256_bytes(path.read_bytes())
    return record


def build_source_index(
    expected: dict[str, Any],
    roots: Iterable[str | Path],
    out: str | Path,
    *,
    qatlas_cli: str | None = None,
    cache_dir: str | Path | None = None,
) -> dict[str, Any]:
    papers = expected.get("papers", {})
    sources = scan_local(roots)
    cache = Path(cache_dir) if cache_dir else Path(out).parent / "source-cache"
    index: dict[str, Any] = {"schema_version": "v4", "papers": {}, "missing": []}
    for paper_id in sorted(papers):
        identity = dict(papers[paper_id])
        identity.setdefault("id", paper_id)
        candidates = match_candidates(identity, sources)
        if candidates:
            source = register_source(identity, candidates[0], {"matched": "local-scan"})
            index["papers"][paper_id] = source
            continue
        try:
            ref = _versioned_ref(identity)
        except ValueError as error:
            index["missing"].append({"paper_id": paper_id, "reason": str(error)})
            continue
        if ref is None:
            index["missing"].append({"paper_id": paper_id, "reason": "no fixed source reference"})
            continue
        destination = cache / f"{paper_id}{Path(ref).suffix or '.txt'}"
        try:
            artifact = fetch_versioned(
                ref,
                destination,
                identity.get("sha256"),
                qatlas_cli=qatlas_cli,
            )
        except (RuntimeError, ValueError, OSError) as error:
            index["missing"].append({"paper_id": paper_id, "reason": str(error)})
            continue
        if artifact.get("pending"):
            index["missing"].append(
                {"paper_id": paper_id, "reason": "QAtlas CLI conversion pending", "returncode": 202}
            )
            continue
        index["papers"][paper_id] = register_source(identity, artifact, {"matched": "versioned-fetch"})
    write_json_atomic(out, index)
    return index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected", required=True)
    parser.add_argument("--roots", nargs="*", default=[])
    parser.add_argument("--out", required=True)
    parser.add_argument("--qatlas-cli")
    parser.add_argument("--cache-dir")
    args = parser.parse_args(argv)
    index = build_source_index(
        load_json(args.expected),
        args.roots,
        args.out,
        qatlas_cli=args.qatlas_cli,
        cache_dir=args.cache_dir,
    )
    return 1 if index["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
