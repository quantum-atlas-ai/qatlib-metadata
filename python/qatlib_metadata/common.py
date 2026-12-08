"""Canonical metadata serialization, paths and validation findings."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,14}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIMENSIONS = ("math", "asymptotic", "circuit", "resource")
LEVELS = ("Concepts", "Foundations")

@dataclass(frozen=True)
class Finding:
    code: str
    message: str
    path: str = ""
    severity: str = "error"

    def __str__(self) -> str:
        return f"{self.code}: {self.path}: {self.message}" if self.path else f"{self.code}: {self.message}"

def canonical_json(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()

def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def digest_json(value: Any) -> str:
    return digest_bytes(canonical_json(value))

def strict_json(data: bytes | str) -> Any:
    def pairs(values):
        out = {}
        for key, value in values:
            if key in out:
                raise ValueError(f"duplicate JSON key: {key}")
            out[key] = value
        return out
    def constant(name):
        raise ValueError(f"invalid JSON constant: {name}")
    return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)

def read_json(path: Path) -> Any:
    return strict_json(path.read_bytes())

def atomic_write(path: Path, value: Any, *, raw: bool=False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="."+path.name+".", delete=False) as stream:
        stream.write(value if raw else canonical_json(value))
        stream.flush()
        os.fsync(stream.fileno())
        name = stream.name
    os.replace(name, path)

def validate_id(value: str) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ValueError(f"invalid stable ID: {value!r}")
    return value

def safe_path(root: Path, relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or "\\" in relative:
        raise ValueError("noncanonical metadata path")
    target = root / path
    if not target.resolve().is_relative_to(root.resolve()) or target.is_symlink():
        raise ValueError("metadata path escapes root or is a symlink")
    return target

def metadata_dir(root: Path | str) -> Path:
    path = Path(root)
    return path if (path / "manifest.json").is_file() else path / "metadata"

def registry_map(registry: Any) -> tuple[dict[str, dict], set[str]]:
    """Normalize the actual compiled registry and its module inventory."""
    if registry is None:
        return {}, set()
    modules = set()
    if isinstance(registry, dict) and "declarations" in registry:
        modules = {x["module"] if isinstance(x, dict) else x for x in registry.get("modules", [])}
        registry = registry["declarations"]
    if isinstance(registry, dict):
        records = {key: dict(value) for key, value in registry.items()}
    else:
        records = {}
        for row in registry:
            if isinstance(row, str):
                fqn, record = row, {}
            else:
                fqn, record = row["fqn"], dict(row)
            if fqn in records:
                raise ValueError(f"duplicate registry FQN: {fqn}")
            records[fqn] = record
    for fqn, record in records.items():
        if record.get("fqn", fqn) != fqn:
            raise ValueError(f"registry identity mismatch: {fqn}")
        if record.get("module"):
            modules.add(record["module"])
    return records, modules
