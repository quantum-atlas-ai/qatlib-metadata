"""Canonical, read-only reader projection of a validated Metadata v4 store."""

from __future__ import annotations

from typing import Any, Protocol
from pathlib import Path
import json


class MetadataStore(Protocol):
    """Subset of the shared store contract consumed by the reader view."""

    def manifest(self) -> dict[str, Any]: ...

    def papers_index(self) -> dict[str, Any]: ...

    def units_index(self) -> dict[str, Any]: ...

    def domains(self) -> dict[str, Any]: ...

    def paper(self, paper_id: str) -> dict[str, Any]: ...


def make_reader_view(store: MetadataStore) -> dict[str, Any]:
    """Build the normalized browser-facing view from the shared store only.

    The result deliberately contains records and indexes, not source files,
    task state, historical audits or implementation paths. Consumers render
    this object and must not implement a second Metadata reader.
    """

    papers_index = store.papers_index()
    papers = {paper_id: store.paper(paper_id) for paper_id in sorted(papers_index)}
    return {
        "schema_version": 4,
        "manifest": store.manifest(),
        "domains": store.domains(),
        "papers": papers,
        "papers_index": papers_index,
        "units_index": store.units_index(),
    }

def complete_reader_view(view: dict[str, Any], root: Path) -> dict[str, Any]:
    """Return the complete renderer contract from validated, paired Metadata.

    Reader consumers receive records, not filesystem responsibilities. Compare
    the basic view to its individual files; load Unit and theorem records here.
    """
    root = Path(root)
    if view.get("schema_version") != 4:
        raise ValueError("reader-view.json is not a Metadata v4 view")
    def record(relative: str) -> dict:
        path = root / relative
        if not path.is_file():
            raise ValueError(f"Missing paired Metadata file: {relative}")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError(f"Expected an object: {relative}")
        return value
    for field, filename in (
        ("manifest", "manifest.json"), ("domains", "domains.json"),
        ("papers_index", "papers.json"), ("units_index", "units.json"),
    ):
        if view.get(field) != record("metadata/" + filename):
            raise ValueError(f"Reader {field} does not match the paired file")
    papers = view.get("papers")
    if not isinstance(papers, dict) or set(papers) != set(view["papers_index"]):
        raise ValueError("Paper detail keys do not match papers.json")
    for paper_id, row in view["papers_index"].items():
        relative = f"metadata/papers/{paper_id}.json"
        if row.get("file") != relative or not (root / relative).is_file():
            raise ValueError(f"Missing paired Paper file for {paper_id}: {relative}")
        if papers[paper_id].get("id") != paper_id or papers[paper_id] != record(relative):
            raise ValueError(f"Paper detail differs from paired file: {paper_id}")
    units = {}
    for unit_id, row in view["units_index"].items():
        if row.get("level") not in {"Concepts", "Foundations"}:
            raise ValueError(f"Invalid Unit level for {unit_id}")
        relative = f"metadata/units/{row['level']}/{unit_id}.json"
        if row.get("file") != relative:
            raise ValueError(f"Invalid paired Unit path for {unit_id}")
        unit = record(relative)
        if unit.get("id") != unit_id or unit.get("level") != row["level"]:
            raise ValueError(f"Unit detail has the wrong identity: {unit_id}")
        units[unit_id] = unit
    from .theorem_shards import load_index
    theorems = load_index(root/"metadata")
    # Core is the authoritative validator; these checks certify the reader's
    # own index-to-detail rendering contract.
    for fqn, theorem in theorems.items():
        for link in theorem.get("paper_links", []):
            if link.get("paper_id") not in papers:
                raise ValueError(f"Theorem {fqn} links an absent Paper")
    for paper_id, paper in papers.items():
        claims = {claim["id"] for claim in paper["claims"]}
        supplementals = {row["id"] for row in paper["supplemental_results"]}
        for binding in paper["theorem_bindings"]:
            if binding["fqn"] not in theorems:
                raise ValueError(f"Paper {paper_id} binds unknown FQN {binding['fqn']}")
            if set(binding["claims"]) - claims:
                raise ValueError(f"Paper {paper_id} binding references unknown Claim")
            if binding.get("supplemental") is not None and binding["supplemental"] not in supplementals:
                raise ValueError(f"Paper {paper_id} binding references unknown Supplemental Result")
    if "units" in view and view["units"] != units:
        raise ValueError("Reader Unit records differ from paired files")
    if "theorems" in view and view["theorems"] != theorems:
        raise ValueError("Reader theorem records differ from paired file")
    return {**view, "units": units, "theorems": theorems}


def bibliography_view(view: dict[str, Any]) -> dict[str, Any]:
    """Bibliographic graph/navigation adapter from the shared v4 reader."""
    result = {}
    for ident, paper in view["papers"].items():
        record = {k: paper[k] for k in ("title", "authors", "year", "arxiv_id", "doi") if k in paper}
        record["modules"] = [mod.replace(".", "/") + ".lean" for mod in view["papers_index"][ident]["modules"]]
        version = paper["source"].get("version")
        if version:
            record["arxiv_version_used"] = version
        result[ident] = record
    return result
