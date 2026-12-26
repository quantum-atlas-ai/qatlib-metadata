"""Digest-bound, validated Metadata change proposals and atomic writer."""
from __future__ import annotations
import fcntl
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from .common import Finding, validate_id, metadata_dir, atomic_write, registry_map, read_json
from .store import MetadataStore
from .schema import validate_paper, validate_record, validate_tree
from .indexes import write_indexes

DIGEST_RE=re.compile(r"^[0-9a-f]{64}$")

def make_proposal(store: MetadataStore, changes: dict[str,Any], base_digest: str | None = None):
    actual=store.digest()
    if base_digest is not None and base_digest!=actual:
        raise ValueError("proposal base digest mismatch")
    proposal={"schema_version":4,"base_digest":actual,"changes":changes}
    findings=validate_proposal(proposal,None)
    if findings:raise ValueError("; ".join(map(str,findings)))
    return proposal

def make_intake_proposal(store: MetadataStore, paper: dict[str,Any], registry, *, candidate_commit: str):
    """Prepare a review-only proposal from a complete compiled Paper record.

    The caller must obtain the real compiled registry from the tested candidate
    code. The proposal does not mutate the current release or re-pin unrelated
    reviews; the release integrator performs that final pairing.
    """
    from .common import registry_map
    from .rebase import source_identity
    pid=validate_id(paper.get("id"))
    declarations,_=registry_map(registry)
    owned={fqn for fqn,row in declarations.items() if row.get("module","").startswith("Qatlib.Papers."+pid+".")}
    bound={x["fqn"] for x in paper.get("theorem_bindings",[])}
    if not owned or not owned<=bound:raise ValueError("compiled Paper-owned declaration inventory is incomplete")
    if not paper.get("summary"):raise ValueError("Paper summary is required")
    review=paper.get("coverage_review",{})
    if review.get("status")!="reviewed" or review.get("library_commit")!=candidate_commit:
        raise ValueError("Paper assessment does not pin tested candidate commit")
    findings=validate_paper(paper,registry)
    if findings:raise ValueError("; ".join(map(str,findings)))
    idx=store.papers_index()
    if pid in idx:
        previous=store.paper(pid)
        if source_identity(previous["source"])!=source_identity(paper["source"]):
            raise ValueError("source snapshot changed; use explicit source-edition review")
    else:
        for ident in idx:
            previous=store.paper(ident)
            if any(paper.get(key) and paper[key]==previous.get(key) for key in ("arxiv_id","doi")):
                raise ValueError("work identity already registered: "+ident)
    return make_proposal(store,{"papers":{pid:paper}})


def validate_proposal(proposal, registry=None):
    findings=[]
    if not isinstance(proposal,dict) or set(proposal)!={"schema_version","base_digest","changes"} or proposal["schema_version"]!=4:
        return [Finding("proposal.shape","invalid proposal envelope")]
    if not isinstance(proposal["base_digest"],str) or not DIGEST_RE.fullmatch(proposal["base_digest"]):
        findings.append(Finding("proposal.digest","invalid base digest"))
    changes=proposal["changes"]
    if not isinstance(changes,dict) or set(changes)-{"papers","units","manifest","domains","theorem_notes","references"}:
        return findings+[Finding("proposal.fields","unsupported change set")]
    declarations=registry_map(registry)[0] if registry is not None else None
    for kind in ("papers","units"):
        rows=changes.get(kind,{})
        if not isinstance(rows,dict):
            findings.append(Finding("proposal.records","expected record mapping",kind));continue
        for ident,record in rows.items():
            try:validate_id(ident)
            except ValueError as exc:findings.append(Finding("proposal.id",str(exc),kind));continue
            if not isinstance(record,dict) or record.get("id")!=ident:
                findings.append(Finding("proposal.identity","record does not match stable ID",ident));continue
            findings.extend(validate_paper(record,_decls=declarations) if kind=="papers" else validate_record("unit",record,path=ident))
    for kind in ("manifest","domains"):
        if kind in changes:findings.extend(validate_record(kind,changes[kind],path=kind))
    if "theorem_notes" in changes:
        findings.extend(validate_record("theorem-notes", changes["theorem_notes"], path="theorem_notes"))
    if "references" in changes and not isinstance(changes["references"], str):
        findings.append(Finding("proposal.references", "expected complete bibliography text"))
    return findings

def apply_proposal(write_root, proposal, registry):
    """Apply non-semantic editorial updates only.

    Library or semantic Paper changes require the evidence-bound transition
    workflow. Proposals may still be drafted without a transition receipt.
    """
    return _apply_proposal(write_root, proposal, registry)


def _apply_transition_proposal(write_root, changes, receipt, snapshot, *, expected_base, dry_run=False, receipt_path=None):
    """Internal writer entered only after transition.check_transition."""
    store = MetadataStore.open(write_root)
    proposal = make_proposal(store, changes, expected_base)
    return _apply_proposal(write_root, proposal, snapshot.registry,
                           transition=(receipt, snapshot), dry_run=dry_run, receipt_path=receipt_path)


def _require_transition(store, changes, registry):
    from .transition import _semantic_paper
    from .common import registry_map
    if changes and store.manifest().get("transition_sha256"):
        raise ValueError("editing a released transition requires a new checked transition")
    if "manifest" in changes and changes["manifest"] != store.manifest():
        raise ValueError("manifest change requires a checked transition")
    for pid, paper in changes.get("papers", {}).items():
        if pid not in store.papers_index():
            raise ValueError("new Paper requires a checked transition")
        prior = store.paper(pid)
        if (_semantic_paper(prior) != _semantic_paper(paper)
                or prior.get("coverage_claims") != paper.get("coverage_claims")
                or prior.get("coverage_review") != paper.get("coverage_review")):
            raise ValueError("semantic Paper update requires a checked transition")
    if changes.get("units") or set(changes) & {"domains", "theorem_notes", "references"}:
        raise ValueError("Unit/domain changes require a checked transition")
    decls, _ = registry_map(registry)
    prior = store.theorems_index()
    if (set(prior) != set(decls) or any(
        any(row.get(k) != decls[fqn].get(k) for k in
            ("module", "file", "statement", "statement_sha256"))
        for fqn, row in prior.items()
    )):
        raise ValueError("compiled registry change requires a checked transition")


def _apply_proposal(write_root, proposal, registry, *, transition=None, dry_run=False, receipt_path=None):
    """Apply only to the caller's explicitly provided writable v4 checkout.

    Validate the complete staged tree before replacing it. Preserve the prior
    tree in a sibling backup; callers can archive it after verification.
    """
    root=Path(write_root).resolve();real=metadata_dir(root)
    if real==root:raise ValueError("write_root must be the Metadata repository root")
    lock_path=root/".metadata-writer.lock"
    with lock_path.open("a+") as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        store=MetadataStore.open(root)
        if store.digest()!=proposal.get("base_digest"):raise ValueError("stale proposal base digest")
        findings=validate_proposal(proposal,registry)
        if findings:raise ValueError("; ".join(map(str,findings)))
        if registry is None:raise ValueError("actual declaration registry is required for writes")
        changes=proposal["changes"]
        if transition is None:
            _require_transition(store, changes, registry)
        staging=Path(tempfile.mkdtemp(prefix=".metadata-proposal-",dir=root.parent))
        target=staging/"metadata"
        shutil.copytree(real,target)
        if transition is not None and "verified_relocation" in transition[0]["plan"]:
            from .verified_relocation import stage_schemas
            proof = transition[0]["plan"]["verified_relocation"]
            stage_schemas(target / "schemas/v4", proof["schemas"])
            if proof.get("kind") == "domain_transfer":
                from .common import digest_bytes, digest_json
                pins = changes["manifest"]["domain_transfers"]
                if sorted(pins) != proof["transferred"] or digest_json(pins) != proof["pins_sha256"]:
                    raise ValueError("stale domain transfer proof")
                for ident, pin in pins.items():
                    name = validate_id(ident) + ".json"
                    path = target / "papers" / name
                    if ident in changes["papers"] or digest_bytes(path.read_bytes()) != pin["source_sha256"]:
                        raise ValueError(f"changed domain transfer record: {ident}")
                    # The atomic backup retains both original files.
                    path.unlink()
                    (target / "reader" / "papers" / name).unlink()
        if transition is not None and "manifest" in changes:
            for ident in sorted(changes["manifest"].get("excluded_papers", {})):
                name = validate_id(ident) + ".json"
                if ident in changes.get("papers", {}):
                    raise ValueError(f"excluded Paper cannot also be written: {ident}")
                for retired in (target / "papers" / name, target / "reader" / "papers" / name):
                    if retired.exists():
                        retired.unlink()
        for ident,record in changes.get("papers",{}).items():
            path=target/"papers"/(ident+".json")
            # Preserve identical existing Paper records byte-for-byte, also
            # when their previous release used a different JSON indentation.
            if not path.is_file() or read_json(path)!=record:
                atomic_write(path,record)
        for ident,record in changes.get("units",{}).items():
            old=store.units_index().get(ident)
            if old and old["level"]!=record["level"]:
                old_file=target/"units"/old["level"]/(ident+".json")
                # Stage-only move; retain the prior record in the preserved backup.
                old_file.rename(staging/(ident+".previous.json"))
            atomic_write(target/"units"/record["level"]/(ident+".json"),record)
        for key in ("manifest","domains"):
            if key in changes:atomic_write(target/(key+".json"),changes[key])
        if "theorem_notes" in changes:atomic_write(target/"theorem_notes.json",changes["theorem_notes"])
        if "references" in changes:atomic_write(target/"references.bib",changes["references"].encode("utf-8"),raw=True)
        derived=write_indexes(staging,registry)
        if transition is not None:
            from .web_reader import generate
            if any(row.get("note_source")=="formal_statement" for row in derived["theorems.json"].values()):
                raise ValueError("all actual public theorems need natural-language Notes")
            generate(staging)
        findings=validate_tree(staging,None,registry)
        if findings:raise ValueError("candidate validation failed: "+"; ".join(map(str,findings[:20])))
        if transition is not None:
            from .transition import verify_release_records
            verify_release_records(MetadataStore.open(staging), *transition)
        if dry_run:
            return {"digest":MetadataStore.open(staging).digest(),"candidate":str(staging)}
        digest=MetadataStore.open(staging).digest()
        backup=staging/"previous-metadata"
        # Prepare a receipt before modifying authoritative data. A failed
        # receipt write cannot leave an unreceipted production metadata tree.
        if transition is not None:
            if receipt_path is None:
                raise ValueError("transition production write requires receipt_path")
            receipt_path=Path(receipt_path).resolve()
            if receipt_path.is_relative_to(real.resolve()) or receipt_path.exists():
                raise ValueError("receipt must be a new path outside the metadata tree")
            atomic_write(receipt_path, transition[0])
        try:
            real.rename(backup)
            try:target.rename(real)
            except BaseException:
                backup.rename(real)
                raise
        except BaseException:
            if transition is not None:receipt_path.unlink(missing_ok=True)
            raise
        return {"digest":digest,"backup":str(backup)}
