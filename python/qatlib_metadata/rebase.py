"""Carry accepted correspondence forward only across verified declaration identities."""
from __future__ import annotations
import copy
from .common import DIMENSIONS
from .seed import def_validator

def same_declaration(fqn, old, new):
    a,b=old.get(fqn),new.get(fqn)
    if not a or not b:return False
    digest=a.get("statement_sha256")
    return bool(digest and digest==b.get("statement_sha256")
                and a.get("type")==b.get("type") and a.get("module")==b.get("module"))

def source_identity(source):
    return (source.get("kind"),source.get("sha256"),source.get("commit"),source.get("url"),source.get("version"),
            source.get("edition"),tuple(sorted(x["sha256"] for x in source.get("supplements",[]))))

def rebase_paper(seed, accepted, old, new, source, *, claim_complete=True):
    """Reuse exact stable bindings, invalidate ratings on changed theorem sets.

    The supplied seed is built from the *new* compiled inventory using
    seed_paper. The accepted record is always from a verified earlier review.
    Returns a fresh task seed; never upgrades a baseline review to a final
    rating merely because a paper's ID is unchanged.
    """
    out=copy.deepcopy(seed)
    if not source.get("sha256") or source_identity(accepted.get("source",{}))!=source_identity(source):
        return out
    paper=copy.deepcopy(accepted)
    paper.pop("coverage_review",None)
    paper["source"]=copy.deepcopy(source)
    # Refill absent historical citation notes from the deterministic seed,
    # without replacing already reviewed semantic relations.
    seeded_relations={(r["kind"],r["target"]):r for r in seed.get("record",{}).get("relations",[])}
    for row in paper.get("relations",[]):
        seeded=seeded_relations.get((row["kind"],row["target"]),{})
        for key in ("note","locator"):
            if not row.get(key) and seeded.get(key):row[key]=copy.deepcopy(seeded[key])
    expected=set(out["expected_fqns"])
    previous={x["fqn"]:x for x in paper.get("theorem_bindings",[])}
    stable={f for f in expected&set(previous) if same_declaration(f,old,new)}
    paper["theorem_bindings"]=[previous[f] for f in sorted(stable)]
    supp_ids={x.get("supplemental") for x in paper["theorem_bindings"]}
    old_supp={x["id"]:x for x in paper.get("supplemental_results",[])}
    paper["supplemental_results"]=[old_supp[s] for s in sorted(supp_ids-{None})]
    # A changed/added/removed associated theorem requires paper-level review.
    # Even with stable paper association, every evidence FQN must be exact.
    old_grades=paper.get("coverage_claims",{})
    grade_candidates=copy.deepcopy(out.get("old_coverage_candidates",{}))
    grade_candidates.update(old_grades)
    def refresh_evidence(row,key):
        row=copy.deepcopy(row)
        for item in row.get(key,[]):
            if not same_declaration(item["fqn"],old,new):return None
            if "file" in item:item["file"]=new[item["fqn"]]["file"]
        return row
    unchanged=stable==set(previous)==expected
    grades={}
    if unchanged:
        for dim,row in old_grades.items():
            row=refresh_evidence(row,"covered_by")
            if row is not None and def_validator("coverage-dimension").is_valid(row):grades[dim]=row
    paper["coverage_claims"]=grades
    errata=[];pending=set(out.get("errata_required",[]));errata_candidates=copy.deepcopy(out.get("old_errata_candidates",{}))
    for row in paper.get("errata",[]):
        errata_candidates[row["id"]]=row
        refreshed=refresh_evidence(row,"lean_evidence")
        if refreshed and def_validator("erratum").is_valid(refreshed):
            errata.append(refreshed);pending.discard(row["id"])
        else:pending.add(row["id"])
    paper["errata"]=errata
    out.update(record=paper,claim_complete=claim_complete,claim_reuse=claim_complete,
        locked_claims=paper["claims"] if claim_complete else [],
        missing_fqns=sorted(expected-stable),locked_bindings=paper["theorem_bindings"],
        locked_coverage=grades,dims_required=[d for d in DIMENSIONS if d not in grades],
        locked_errata=errata,errata_required=sorted(pending),
        old_coverage_candidates=grade_candidates,old_errata_candidates=errata_candidates,
        old_supplemental_candidates={**out.get("old_supplemental_candidates",{}),**old_supp},
        claim_updates_required=[] if claim_complete else out.get("claim_updates_required",[]),
        fields_required=sorted(k for k in set(out.get("fields_required",[]))|{"summary"} if not paper.get(k)))
    return out
