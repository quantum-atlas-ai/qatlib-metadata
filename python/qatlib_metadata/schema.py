"""The authoritative v4 shape and referential-integrity validator."""
from __future__ import annotations
from pathlib import Path
import re
from typing import Any
from jsonschema import Draft202012Validator
from .common import Finding, DIMENSIONS, digest_bytes, metadata_dir, read_json, registry_map
from .store import MetadataStore
from .indexes import build_indexes, read_records

SCHEMAS = ("manifest","papers-index","paper","theorems-index","units-index","unit","domains","theorem-notes")

def schema_directory(root: Path | str | None = None) -> Path:
    if root is not None:
        candidate=metadata_dir(root)/"schemas/v4"
        if candidate.is_dir():return candidate
    packaged=Path(__file__).with_name("schemas")
    if packaged.is_dir():return packaged
    # Source-tree installation.
    return Path(__file__).resolve().parents[2]/"metadata/schemas/v4"

def validate_record(name: str, record: Any, root=None, path="") -> list[Finding]:
    if name not in SCHEMAS:raise ValueError("unknown schema "+name)
    schema=read_json(schema_directory(root)/(name+".schema.json"))
    return [Finding("schema."+name,error.message,path+"/".join(str(x) for x in error.path))
            for error in Draft202012Validator(schema).iter_errors(record)]

def _ids(rows, key="id"):
    return [row[key] for row in rows]

def _unique(ids, label, findings, path):
    if len(ids)!=len(set(ids)):findings.append(Finding("duplicate."+label,"duplicate stable identity",path))

def _references(value, registry, findings, path):
    if isinstance(value, dict):
        if isinstance(value.get("fqn"),str):
            fqn=value["fqn"]
            if fqn not in registry:findings.append(Finding("reference.fqn",f"unknown actual FQN {fqn}",path))
            elif value.get("file") and registry[fqn].get("file") and registry[fqn]["file"]!=value["file"]:
                findings.append(Finding("reference.file",f"source file mismatch for {fqn}",path))
        for child in value.values():_references(child,registry,findings,path)
    elif isinstance(value,list):
        for child in value:_references(child,registry,findings,path)

def validate_paper(record: dict, registry=None, *, root=None, _decls=None) -> list[Finding]:
    path=record.get("id","Paper")
    findings=validate_record("paper",record,root,path)
    if findings:return findings
    claims=_ids(record["claims"]); supp=_ids(record["supplemental_results"]); errata=_ids(record["errata"])
    for values,label in ((claims,"claim"),(supp,"supplemental"),(errata,"erratum")):
        _unique(values,label,findings,path)
    bindings=record["theorem_bindings"]
    _unique([x["fqn"] for x in bindings],"binding",findings,path)
    for bind in bindings:
        if set(bind["claims"])-set(claims):
            findings.append(Finding("binding.claim","binding references absent claim",path))
        if not bind["claims"] and bind.get("supplemental") not in supp:
            findings.append(Finding("binding.supplemental","binding references absent supplemental",path))
    used={x["supplemental"] for x in bindings if "supplemental" in x}
    if set(supp)-used:
        findings.append(Finding("supplemental.unbound","supplemental record has no actual theorem",path))
    for err in record["errata"]:
        if set(err["claims"])-set(claims):
            findings.append(Finding("erratum.claim","erratum references absent claim",path))
    if registry is not None or _decls is not None:
        decls=_decls if _decls is not None else registry_map(registry)[0]
        _references(record,decls,findings,path)
    return findings

def _expected_ids(value):
    if isinstance(value,dict):return set(value)
    return {x["id"] if isinstance(x,dict) else x for x in value}

def _check_relations(record,papers,units,findings):
    local={x["id"] for k in ("claims","supplemental_results","errata") for x in record.get(k,[])}
    for relation in record.get("relations",[]):
        target=relation["target"]
        if target in papers or target in units or target in local:continue
        if ":" in target:
            prefix,key=target.split(":",1)
            if prefix in papers and key in {x["id"] for field in ("claims","supplemental_results","errata") for x in papers[prefix].get(field,[])}:continue
            if prefix in {"doi","arxiv","external"} and key and relation.get("note"):continue
        if relation["kind"]=="cites" and relation.get("note"):
            # A real external bibliographic reference is allowed, with evidence.
            continue
        findings.append(Finding("relation.target",f"unresolved relation target {target}",record["id"]))

def _check_errata_propagation(papers, findings):
    """Resolve all active propagation edges against the current Paper/Claim inventory.

    Paper:c001 and Paper.c001 both identify a claim in a named paper.
    A bare c001 refers only to the containing paper.
    """
    claim_ids={pid:set(_ids(paper["claims"])) for pid,paper in papers.items()}
    for pid,paper in papers.items():
        for erratum in paper["errata"]:
            for edge in erratum.get("propagation",[]):
                target=edge["target"]
                if target in papers or target in claim_ids[pid]:continue
                qualified=re.fullmatch(r"(.+)[:.](c[0-9]{3,5})",target)
                if qualified and qualified[1] in claim_ids and qualified[2] in claim_ids[qualified[1]]:continue
                findings.append(Finding("erratum.propagation.target",f"unresolved Paper/Claim target {target}",pid+":"+erratum["id"]))


def validate_tree(root, expected=None, registry=None) -> list[Finding]:
    findings=[]
    try:
        pin=expected if isinstance(expected,str) else {k:v for k,v in (expected or {}).items() if k in {"metadata_commit","public_commit","libraries"} and not (k=="libraries" and not isinstance(v,dict))}
        store=MetadataStore.open(root,pin or None)
        meta=store.metadata_root
        fixed={key:store._read(filename) for key,filename in (("manifest","manifest.json"),("papers-index","papers.json"),("units-index","units.json"),("domains","domains.json"))}
        fixed["theorems-index"]=store.theorems_index()
        papers,units=read_records(root)
        if (meta/"theorem_notes.json").is_file():fixed["theorem-notes"]=read_json(meta/"theorem_notes.json")
    except (OSError,ValueError,KeyError,TypeError) as exc:
        return [Finding("tree.read",str(exc))]
    for name,record in fixed.items():findings.extend(validate_record(name,record,root,name))
    if findings:return findings
    decls,_=registry_map(registry if registry is not None else fixed["theorems-index"])
    for pid,p in papers.items():
        if p.get("id")!=pid:findings.append(Finding("paper.identity","paper file identity mismatch",pid))
        findings.extend(validate_paper(p,root=root,_decls=decls))
    for uid,u in units.items():
        if u.get("id")!=uid:findings.append(Finding("unit.identity","unit file identity mismatch",uid))
        findings.extend(validate_record("unit",u,root,uid))
        if not isinstance(u.get("summary"),str) or not u["summary"].strip():
            findings.append(Finding("unit.summary","required semantic summary is absent",uid))
    if findings:return findings
    domains={d["id"] for d in fixed["domains"]["domains"]}
    for u in units.values():
        if set(u["domains"])-domains:findings.append(Finding("unit.domains","unknown domain ID",u["id"]))
    for ident in sorted(set(papers)&set(units)):
        findings.append(Finding("identity.collision","Paper and Unit share a stable ID",ident))
    for record in [*papers.values(),*units.values()]:_check_relations(record,papers,units,findings)
    _check_errata_propagation(papers,findings)
    for key,actual in (("papers-index",papers),("units-index",units)):
        if set(fixed[key])!=set(actual):findings.append(Finding("index.inventory","index/detail inventory mismatch",key))
    pins={lib["commit"] for lib in fixed["manifest"]["libraries"]}
    if len({lib["namespace"] for lib in fixed["manifest"]["libraries"]})!=len(fixed["manifest"]["libraries"]):
        findings.append(Finding("manifest.namespace","duplicate library namespace"))
    historical=set(fixed["manifest"].get("coverage_review_bases",[]))
    actual_historical=set()
    for p in papers.values():
        review=p["coverage_review"].get("library_commit")
        if review not in pins:
            if review not in historical:
                findings.append(Finding("coverage.pin","assessment does not refer to a current or retained verified review base",p["id"]))
            else:actual_historical.add(review)
    if historical!=actual_historical or (historical and not fixed["manifest"].get("transition_sha256")):
        findings.append(Finding("coverage.history","historical review bases must be exactly the used set of a checked transition","manifest"))
    for fqn,decl in fixed["theorems-index"].items():
        if digest_bytes(decl["statement"].encode())!=decl["statement_sha256"]:
            findings.append(Finding("theorem.digest","statement digest mismatch",fqn))
        if decl.get("note_source")=="formal_statement" and decl.get("note")!=decl["statement"].strip():
            findings.append(Finding("theorem.note","formal fallback must equal the exact Lean statement",fqn))
    # Derive reverse links and index summaries from the actual declaration set.
    full_module_inventory=isinstance(registry,dict) and "modules" in registry
    if registry is None:
        registry={"declarations":fixed["theorems-index"],"modules":[m for row in fixed["papers-index"].values() for m in row["modules"]]}
    declarations, modules=registry_map(registry)
    # Unit module ownership is semantic and may cross historical path levels,
    # but every actual compiled concept/foundation leaf must appear once.
    if full_module_inventory:
        actual_units={m for m in modules if m.split(".")[1:2] in (["Concepts"],["Foundations"])}
        associated={}
        for uid,u in units.items():
            for item in u["modules"]:
                mod=item["module"]
                if mod in associated:findings.append(Finding("unit.module.duplicate",f"also assigned to {associated[mod]}",uid))
                associated[mod]=uid
                if item["file"]!=mod.replace(".","/")+".lean":
                    findings.append(Finding("unit.module.path","module/file identity mismatch",uid))
        if set(associated)!=actual_units:
            findings.append(Finding("unit.module.inventory",f"missing {len(actual_units-set(associated))}; unexpected {len(set(associated)-actual_units)}","units"))
    if set(declarations)!=set(fixed["theorems-index"]):
        findings.append(Finding("theorem.inventory","compiled registry and theorem index differ"))
    binding_sets={pid:{b["fqn"] for b in p["theorem_bindings"]} for pid,p in papers.items()}
    # A deliberate release exclusion is not an incomplete Paper record.
    # Do not suppress ownership failures for any undeclared omission.
    exclusions=set(fixed["manifest"].get("excluded_papers",{}))
    actual_owners={parts[2] for d in declarations.values() if len(parts:=d.get("module","").split("."))>=3 and parts[1]=="Papers"}
    if exclusions & set(papers):
        findings.append(Finding("paper.exclusions","an excluded Paper also has a published record"))
    if exclusions - actual_owners:
        findings.append(Finding("paper.exclusions","excluded Paper ID does not own any compiled declarations"))
    from .verified_transfer import check_bridges
    bridges = set()
    try:
        bridges = check_bridges(fixed["manifest"], papers, declarations)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        findings.append(Finding("paper.transfer", str(error)))
    for fqn,decl in declarations.items():
        module=decl.get("module","")
        if module in bridges:
            continue
        parts=module.split(".")
        if len(parts)>=3 and parts[1]=="Papers":
            pid=parts[2]
            if pid not in exclusions and fqn not in binding_sets.get(pid,()):
                findings.append(Finding("theorem.owner","paper-owned declaration lacks binding",fqn))
    try:
        indexes=build_indexes(root,registry)
        for key,filename in (("papers-index","papers.json"),("units-index","units.json"),("theorems-index","theorems.json")):
            if indexes[filename]!=fixed[key]:findings.append(Finding("index.derived","index does not match authoritative records",filename))
    except (KeyError,ValueError,TypeError) as exc:findings.append(Finding("index.build",str(exc)))
    if isinstance(expected,dict):
        for key,actual in (("papers",papers),("units",units)):
            if key in expected and _expected_ids(expected[key])!=set(actual):
                findings.append(Finding("inventory."+key,"expected and actual IDs differ"))
        if isinstance(expected.get("papers"),dict):
            for pid,record in expected["papers"].items():
                if pid in papers and isinstance(record,dict) and "expected_fqns" in record:
                    if {b["fqn"] for b in papers[pid]["theorem_bindings"]}!=set(record["expected_fqns"]):
                        findings.append(Finding("inventory.binding","expected and actual binding set differ",pid))
    return findings
