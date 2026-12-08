"""Frozen Paper/Unit/module inventory from historical records and real declarations."""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
from .common import read_json, registry_map

def records(root: Path, kind: str) -> dict:
    folder=root/kind
    paths=folder.glob("*.json") if kind=="papers" else folder.glob("*/*.json")
    result={}
    for path in sorted(paths):
        value=read_json(path)
        key=value["id"]
        if key in result:raise ValueError(f"duplicate historical ID {key}")
        result[key]=value
    return result

def resolve_old_fqn(entry, declarations, aliases=None):
    """Resolve only exact names or explicit namespace migration with path evidence."""
    if not isinstance(entry,dict) or not isinstance(entry.get("fqn"),str):return None
    old=entry["fqn"]
    target=(aliases or {}).get(old,old)
    if target in declarations:
        return target
    if old.startswith("QatlibDev."):
        target="Qatlib."+old.removeprefix("QatlibDev.")
        old_file=entry.get("file","")
        if target in declarations and old_file.startswith("QatlibDev/") and declarations[target].get("file")==old_file.replace("QatlibDev/","Qatlib/",1):
            return target
    return None

def paper_fqn_sets(v3_papers, registry, aliases=None):
    decls,_=registry_map(registry);owned=defaultdict(set);cross=defaultdict(set);unresolved=defaultdict(list)
    for fqn,row in decls.items():
        parts=row["module"].split(".")
        if len(parts)>=3 and parts[1]=="Papers":owned[parts[2]].add(fqn)
    for pid,paper in v3_papers.items():
        for item in paper.get("claims",[])+paper.get("supplemental_results",[]):
            for evidence in item.get("proofs",[]):
                resolved=resolve_old_fqn(evidence,decls,aliases)
                if resolved is not None:cross[pid].add(resolved)
                else:unresolved[pid].append({"id":item["id"],"fqn":evidence.get("fqn"),"file":evidence.get("file")})
    return {pid:{"owned_fqns":sorted(owned[pid]),"expected_fqns":sorted(owned[pid]|cross[pid]),"historical_unresolved":unresolved[pid]} for pid in sorted(set(v3_papers)|set(owned))}

def build_inventory(v2_root, v3_root, registry, unit_records, aliases=None):
    v2=records(Path(v2_root),"papers");v3=records(Path(v3_root),"papers")
    fqn_sets=paper_fqn_sets(v3,registry,aliases)
    papers={pid:fqn_sets.get(pid,{"owned_fqns":[],"expected_fqns":[],"historical_unresolved":[]}) for pid in sorted(set(v2)|set(v3)|set(fqn_sets))}
    return {"papers":papers,"units":sorted(unit_records),"theorems":sorted(registry_map(registry)[0])}
