"""Deterministic v2/v3-to-v4 seeds; unresolved semantic data remains a task."""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
import copy,re
from functools import lru_cache
from .common import DIMENSIONS,read_json,registry_map,atomic_write
from .schema import schema_directory
from .inventory import records,build_inventory,resolve_old_fqn
from jsonschema import Draft202012Validator

DIRECT={"full","equivalent","restricted","generalization"}
CLAIM_FIELDS=("id","locator","statement","aspects","kind")
SUPP_FIELDS=("id","statement","aspects","basis","scope")
GRADE_FIELDS=("rank","target","boundary","reason","covered_by")
IDENTITY_FIELDS=("title","authors","year","cite_key")
OPTIONAL_IDENTITY=("venue","doi","arxiv_id","summary")

def pick(row,fields):
    return {k:copy.deepcopy(row[k]) for k in fields if row.get(k) is not None}

@lru_cache(maxsize=None)
def def_validator(name):
    schema=read_json(schema_directory()/"paper.schema.json")
    return Draft202012Validator({"$defs":schema["$defs"],"$ref":"#/$defs/"+name})

def mapped_evidence(row,decls,aliases=None):
    fqn=resolve_old_fqn(row,decls,aliases)
    if fqn is None:return None
    result={"fqn":fqn}
    if decls[fqn].get("file"):result["file"]=decls[fqn]["file"]
    for key in ("coverage","note"):
        if row.get(key):result[key]=row[key]
    return result

def paper_relations(old, v2, known_paper_ids=None):
    """Recover real bibliographic evidence for historical citation keys."""
    references={r["ref_id"]:r for r in v2.get("references",[]) if r.get("ref_id")}
    result=[]
    for r in old.get("relations",[]):
        if not r.get("target") or not r.get("kind"):continue
        row=pick(r,("target","kind","note","locator"))
        if row["kind"]=="cites" and not row.get("note") and (known_paper_ids is None or row["target"] not in known_paper_ids):
            ref=references.get(row["target"],{})
            # Only repopulate from an actual old bibliographic record. Missing
            # evidence is left for the strict relation validator to flag.
            parts=[", ".join(ref.get("authors") or []),ref.get("title"),ref.get("year"),ref.get("venue")]
            if ref.get("doi"):parts.append("DOI: "+str(ref["doi"]))
            if ref.get("arxiv_id"):parts.append("arXiv: "+str(ref["arxiv_id"]))
            if ref.get("url"):parts.append(ref["url"])
            if ref.get("note"):parts.append(ref["note"])
            note=". ".join(str(x).strip() for x in parts if x and str(x).strip())
            if note:row["note"]=note
        result.append(row)
    return result

def seed_paper(pid,old,v2,source_row,expected,registry,claim_result=None,aliases=None,prepared=None,known_paper_ids=None):
    decls=prepared if prepared is not None else registry_map(registry)[0]
    identity=v2.get("identity",{})
    paper={"id":pid}
    for field in (*IDENTITY_FIELDS,*OPTIONAL_IDENTITY):
        value=old.get(field) or identity.get(field)
        if value is not None:paper[field]=value
    if "cite_key" not in paper and pid:paper["cite_key"]=pid
    missing_fields=[field for field in IDENTITY_FIELDS if not paper.get(field)]
    source_ready=source_row.get("status")=="text_ready" and bool(source_row.get("source",{}).get("sha256"))
    if source_ready:paper["source"]=copy.deepcopy(source_row["source"])
    old_claims=[pick(c,CLAIM_FIELDS) for c in old.get("claims",[])]
    has_fresh=bool(claim_result and source_ready and claim_result.get("source_sha256")==paper["source"]["sha256"])
    claims=claim_result["claims"] if has_fresh else old_claims
    paper["claims"]=claims
    claim_validator=def_validator("claim")
    bad_claims=[c.get("id") for c in claims if not claim_validator.is_valid(c)]
    claim_complete=bool(source_ready and not bad_claims and (has_fresh or source_row.get("claim_reuse_candidate")))
    old_claim_ids={c["id"] for c in claims}
    expected_fqns=set(expected["expected_fqns"])
    candidates=defaultdict(set);all_candidates=defaultdict(set)
    for c in old.get("claims",[]):
        if c["id"] not in old_claim_ids:continue
        for proof in c.get("proofs",[]):
            fqn=resolve_old_fqn(proof,decls,aliases)
            if fqn is None:continue
            all_candidates[fqn].add(c["id"])
            if proof.get("coverage") in DIRECT:candidates[fqn].add(c["id"])
    supps={s["id"]:pick(s,SUPP_FIELDS) for s in old.get("supplemental_results",[])}
    supp_candidates=defaultdict(set)
    for s in old.get("supplemental_results",[]):
        for proof in s.get("proofs",[]):
            fqn=resolve_old_fqn(proof,decls,aliases)
            if fqn is not None:supp_candidates[fqn].add(s["id"])
    bindings=[];unlocked=[];active_supp=set()
    for fqn in sorted(expected_fqns):
        direct=candidates[fqn];supp=supp_candidates[fqn]
        # Reuse only genuine prior associations and never resolve c/s conflict
        # mechanically. Partial support alone is not an original claim binding.
        if claim_complete and direct and not supp and direct==all_candidates[fqn]:
            bindings.append({"fqn":fqn,"claims":sorted(direct)})
        elif claim_complete and not all_candidates[fqn] and len(supp)==1 and def_validator("supplemental-result").is_valid(supps[next(iter(supp))]):
            s=next(iter(supp));bindings.append({"fqn":fqn,"claims":[],"supplemental":s});active_supp.add(s)
        else:unlocked.append(fqn)
    paper["theorem_bindings"]=bindings
    paper["supplemental_results"]=[supps[x] for x in sorted(active_supp)]
    paper["relations"]=paper_relations(old,v2,known_paper_ids)
    errata=[];errata_required=[];old_errata={}
    for e in old.get("errata",[]):
        row=pick(e,("id","claims","classification","summary","source","assessment","propagation","repair","lean_evidence"))
        if "lean_evidence" in row:
            mapped=[mapped_evidence(x,decls,aliases) for x in row["lean_evidence"]]
            row["lean_evidence"]=[{k:x[k] for k in ("fqn","file") if k in x} for x in mapped if x is not None]
            if any(x is None for x in mapped):errata_required.append(e["id"])
        # Draft evidence and process URLs are archived, not exposed to readers.
        if "source" in row and "evidence_urls" in row["source"]:
            urls=row["source"]["evidence_urls"]
            row["source"]["evidence_urls"]=[u for u in urls if u.startswith("https://") and "qatlib-dev/" not in u and "qatlib-staging/" not in u]
        old_errata[e["id"]]=row
        if not def_validator("erratum").is_valid(row) or set(row.get("claims",[]))-old_claim_ids:
            errata_required.append(e["id"])
        if e["id"] not in errata_required:errata.append(row)
    paper["errata"]=errata
    coverage={};grade_candidates={}
    for dim in DIMENSIONS:
        prior=v2.get("coverage_claims",{}).get(dim,{})
        row=pick(prior,GRADE_FIELDS)
        evidence=[]
        dirty=False
        for e in prior.get("covered_by",[]):
            mapped=mapped_evidence(e,decls,aliases)
            if mapped is None:dirty=True
            else:evidence.append(mapped)
        if "covered_by" in row:row["covered_by"]=evidence
        if row:grade_candidates[dim]=row
        # Preserve reviewed grades only when source and actual evidence remain
        # intact. Additional/fresh claim data or new FQNs require assessment.
        if claim_complete and not has_fresh and not unlocked and not dirty and source_row.get("provenance")=="historical_exact" and def_validator("coverage-dimension").is_valid(row):
            coverage[dim]=row
    paper["coverage_claims"]=coverage
    return {"id":pid,"record":paper,"source_ready":source_ready,"claim_complete":claim_complete,"claim_reuse":claim_complete,
       "expected_fqns":sorted(expected_fqns),"missing_fqns":unlocked,"claim_updates_required":bad_claims,
       "dims_required":[d for d in DIMENSIONS if d not in coverage],"fields_required":missing_fields,
       "errata_required":sorted(set(errata_required)),"locked_claims":claims if claim_complete else [],
       "locked_bindings":bindings,"locked_coverage":coverage,"locked_errata":errata,
       "old_coverage_candidates":grade_candidates,"old_supplemental_candidates":supps,"old_errata_candidates":old_errata,
       "historical_unresolved":expected.get("historical_unresolved",[])}

def build_seeds(v2_root,v3_root,registry,source_index,units,claims_dir=None,aliases=None):
    v2=records(Path(v2_root),"papers");v3=records(Path(v3_root),"papers")
    expected=build_inventory(v2_root,v3_root,registry,units,aliases)
    src=source_index.get("records",source_index.get("papers",source_index))
    result={}
    prepared=registry_map(registry)[0]
    for pid,inventory in expected["papers"].items():
        candidate=Path(claims_dir)/(pid+".json") if claims_dir else None
        extracted=read_json(candidate) if candidate and candidate.exists() else None
        result[pid]=seed_paper(pid,v3.get(pid,{}),v2.get(pid,{}),src.get(pid,{}),inventory,registry,extracted,aliases,prepared)
    return expected,{"papers":result,"units":units}
