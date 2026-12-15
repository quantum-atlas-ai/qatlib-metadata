"""Derive all index entries from authoritative records and the compiled registry."""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
from .common import metadata_dir, read_json, registry_map, digest_bytes, atomic_write

def read_records(root):
    meta = metadata_dir(root)
    papers = {p.stem:read_json(p) for p in sorted((meta/"papers").glob("*.json"))}
    units = {}
    for p in sorted((meta/"units").glob("*/*.json")):
        if p.parent.name not in ("Concepts","Foundations"):
            continue
        if p.stem in units:
            raise ValueError("duplicate Unit ID "+p.stem)
        units[p.stem] = read_json(p)
    return papers, units

def build_indexes(tree, registry):
    papers, units = read_records(tree)
    declarations, modules = registry_map(registry)
    from .navigation import navigation
    domains = metadata_dir(tree) / "domains.json"
    topics = read_json(domains).get("topics", {}) if domains.is_file() else {}
    owners, capabilities = navigation(units, declarations, topics, papers)
    cited_by = defaultdict(set)
    links = defaultdict(list)
    own_modules = defaultdict(set)
    for mod in modules:
        parts=mod.split(".")
        if len(parts)>=3 and parts[1]=="Papers":own_modules[parts[2]].add(mod)
    for paper_id, paper in papers.items():
        for rel in paper.get("relations",[]):
            target=rel["target"]
            if rel["kind"]=="cites" and target in papers:
                cited_by[target].add(paper_id)
        for bind in paper["theorem_bindings"]:
            row={"paper_id":paper_id,"claims":sorted(bind["claims"])}
            if "supplemental" in bind:row["supplemental"]=bind["supplemental"]
            links[bind["fqn"]].append(row)
    from .export import PRIVATE_REPOSITORY_RE, PRIVATE_PATH_RE
    from .notes import load_note_overrides
    notes=load_note_overrides(metadata_dir(tree),declarations)
    theorem_index={}
    for fqn, decl in sorted(declarations.items()):
        statement = decl["statement"]
        # A declaration's own Lean documentation is the Note; do not infer
        # equivalence from the associated Paper claim. Where no source note
        # exists, use the exact formal proposition, explicitly classified.
        note=decl.get("note", "")
        documented=isinstance(note,str) and bool(note.strip()) and decl.get("note_source","docstring")=="docstring" and not (PRIVATE_REPOSITORY_RE.search(note) or PRIVATE_PATH_RE.search(note))
        note_source="docstring" if documented else "formal_statement"
        if not documented:
            if fqn in notes:
                note=notes[fqn]["note"]
                note_source="curated_note"
            else:note=statement
        theorem_index[fqn]={"module":decl["module"],"file":decl["file"],"statement":statement,
          "statement_sha256":digest_bytes(statement.encode()),"note":note.strip(),"note_source":note_source,"paper_links":sorted(links[fqn],key=lambda x:x["paper_id"])}
        theorem_index[fqn].update(owners.get(decl["module"], {}))
        if fqn in capabilities:
            theorem_index[fqn]["math_paths"] = capabilities[fqn]
    paper_index={}
    for pid,p in sorted(papers.items()):
        row={k:p[k] for k in ("title","authors","year","arxiv_id","doi") if k in p}
        row.update(file=f"metadata/papers/{pid}.json",claims=len(p["claims"]),theorems=len(p["theorem_bindings"]),
          supplemental_results=len(p["supplemental_results"]),cited_by=sorted(cited_by[pid]),modules=sorted(own_modules[pid]))
        paper_index[pid]=row
    unit_index={uid:{"file":f"metadata/units/{u['level']}/{uid}.json","level":u["level"],"title":u["title"],"domains":sorted(u["domains"])} for uid,u in sorted(units.items())}
    for uid, unit in units.items():
        if "topic" in unit:
            unit_index[uid]["topic"] = unit["topic"]
    return {"papers.json":paper_index,"units.json":unit_index,"theorems.json":theorem_index}

def write_indexes(root, registry):
    out=build_indexes(root,registry)
    meta=metadata_dir(root)
    from .theorem_shards import write_index
    for name, value in out.items():
        if name=="theorems.json":write_index(meta,value)
        else:atomic_write(meta/name,value)
    return out
