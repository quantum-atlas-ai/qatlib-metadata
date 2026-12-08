"""Digest-bound, validated Metadata change proposals and atomic writer."""
from __future__ import annotations
import fcntl
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from .common import Finding, validate_id, metadata_dir, atomic_write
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
    if not isinstance(changes,dict) or set(changes)-{"papers","units","manifest","domains"}:
        return findings+[Finding("proposal.fields","unsupported change set")]
    for kind in ("papers","units"):
        rows=changes.get(kind,{})
        if not isinstance(rows,dict):
            findings.append(Finding("proposal.records","expected record mapping",kind));continue
        for ident,record in rows.items():
            try:validate_id(ident)
            except ValueError as exc:findings.append(Finding("proposal.id",str(exc),kind));continue
            if not isinstance(record,dict) or record.get("id")!=ident:
                findings.append(Finding("proposal.identity","record does not match stable ID",ident));continue
            findings.extend(validate_paper(record,registry) if kind=="papers" else validate_record("unit",record,path=ident))
    for kind in ("manifest","domains"):
        if kind in changes:findings.extend(validate_record(kind,changes[kind],path=kind))
    return findings

def apply_proposal(write_root, proposal, registry):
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
        staging=Path(tempfile.mkdtemp(prefix=".metadata-proposal-",dir=root.parent))
        target=staging/"metadata"
        shutil.copytree(real,target)
        changes=proposal["changes"]
        for ident,record in changes.get("papers",{}).items():atomic_write(target/"papers"/(ident+".json"),record)
        for ident,record in changes.get("units",{}).items():
            old=store.units_index().get(ident)
            if old and old["level"]!=record["level"]:
                old_file=target/"units"/old["level"]/(ident+".json")
                # Stage-only move; retain the prior record in the preserved backup.
                old_file.rename(staging/(ident+".previous.json"))
            atomic_write(target/"units"/record["level"]/(ident+".json"),record)
        for key in ("manifest","domains"):
            if key in changes:atomic_write(target/(key+".json"),changes[key])
        write_indexes(staging,registry)
        findings=validate_tree(staging,None,registry)
        if findings:raise ValueError("candidate validation failed: "+"; ".join(map(str,findings[:20])))
        backup=staging/"previous-metadata"
        real.rename(backup)
        try:target.rename(real)
        except BaseException:
            backup.rename(real)
            raise
        return {"digest":MetadataStore.open(root).digest(),"backup":str(backup)}
