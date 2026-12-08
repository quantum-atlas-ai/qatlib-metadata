"""Read-only access to one pinned Metadata v4 tree."""
from __future__ import annotations
from pathlib import Path
import subprocess
from typing import Any
from .common import metadata_dir, read_json, safe_path, validate_id, digest_bytes, LEVELS

class MetadataStore:
    def __init__(self, root: Path, metadata: Path):
        self.root = root
        self.metadata_root = metadata

    @classmethod
    def open(cls, root: Path | str, expected_pin: Any = None) -> "MetadataStore":
        root = Path(root).resolve()
        store = cls(root, metadata_dir(root))
        manifest = store.manifest()
        if manifest.get("schema_version") != 4:
            raise ValueError("expected Metadata schema version 4")
        if expected_pin is not None:
            if isinstance(expected_pin, str):
                expected_pin = {"metadata_commit": expected_pin} if (root / ".git").exists() else {"public_commit": expected_pin}
            pin = expected_pin.get("metadata_commit")
            if pin:
                actual = subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"], text=True).strip()
                if actual != pin:
                    raise ValueError("Metadata checkout pin mismatch")
            libraries = {x["namespace"]:x["commit"] for x in manifest["libraries"]}
            if expected_pin.get("public_commit") and libraries.get("Qatlib") != expected_pin["public_commit"]:
                raise ValueError("Public library pin mismatch")
            for namespace, commit in expected_pin.get("libraries", {}).items():
                if libraries.get(namespace) != commit:
                    raise ValueError(f"library pin mismatch: {namespace}")
        return store

    def _read(self, relative: str):
        return read_json(safe_path(self.metadata_root, relative))
    def manifest(self): return self._read("manifest.json")
    def papers_index(self): return self._read("papers.json")
    def units_index(self): return self._read("units.json")
    def theorems_index(self):
        from .theorem_shards import load_index
        return load_index(self.metadata_root)
    def domains(self): return self._read("domains.json")
    def paper(self, paper_id: str): return self._read(f"papers/{validate_id(paper_id)}.json")
    def unit(self, unit_id: str):
        validate_id(unit_id)
        row = self.units_index()[unit_id]
        if row["level"] not in LEVELS:
            raise ValueError("invalid Unit level")
        return self._read(f"units/{row['level']}/{unit_id}.json")
    def theorem(self, fqn: str):
        from .theorem_shards import load_one
        return load_one(self.metadata_root,fqn)
    def digest(self) -> str:
        import hashlib
        h = hashlib.sha256()
        files = [self.metadata_root / p for p in ("manifest.json","domains.json","papers.json","units.json","theorems.json")]
        for name in ("theorem_notes.json", "references.bib"):
            if (self.metadata_root / name).is_file():files.append(self.metadata_root / name)
        files += sorted((self.metadata_root / "theorems").glob("*.json"))
        files += sorted((self.metadata_root / "papers").glob("*.json"))
        files += sorted((self.metadata_root / "units").glob("*/*.json"))
        for path in sorted(files):
            h.update(path.relative_to(self.metadata_root).as_posix().encode()+b"\0")
            h.update(digest_bytes(path.read_bytes()).encode()+b"\0")
        return h.hexdigest()
