"""Assemble the complete Metadata tree, refusing every unresolved required item."""
from __future__ import annotations
import argparse,json,sqlite3,tempfile
from collections import Counter
from pathlib import Path
from .common import read_json,atomic_write,registry_map
from .collect import merge_paper,parse_result
from .dispatch import read_status
from .tasks import connect
from .schema import validate_tree,schema_directory
from .indexes import write_indexes
from .cli import registry_file

class FinalizeError(ValueError):pass

def finalize(queue,seeds,results,out,*,expected=None,source_index=None,registry=None,manifest=None,domains=None,historical_migration=False):
    if not historical_migration:
        raise FinalizeError("legacy migration assembler is not a release writer; use transition apply")
    queue=Path(queue)
    if not queue.is_file():raise FinalizeError("missing queue")
    if read_status(queue).get("supervisor",{}).get("alive"):
        raise FinalizeError("supervisor is still running; drain before finalization")
    with connect(queue,readonly=True) as connection:
        rows=[dict(x) for x in connection.execute("SELECT * FROM tasks ORDER BY task_id")]
    unfinished=[x["task_id"] for x in rows if x["status"]!="accepted"]
    if unfinished:raise FinalizeError(f"unfinished tasks: {len(unfinished)} {unfinished[:10]}")
    if any(value is None for value in (expected,source_index,registry,manifest,domains)):
        raise FinalizeError("expected inventory, exact source index, compiled registry, manifest and domains are required")
    def load(value):
        return read_json(Path(value)) if isinstance(value,(str,Path)) else value
    inventory=load(expected);source_data=load(source_index);seed_data=load(seeds)
    registry=registry_file(registry) if isinstance(registry,(str,Path)) else registry
    pin=load(manifest);domain_data=load(domains)
    declarations,_=registry_map(registry)
    if "theorems" not in inventory or set(inventory["theorems"])!=set(declarations):
        raise FinalizeError("compiled registry differs from expected declaration inventory")
    src=source_data.get("records",source_data.get("papers",source_data))
    paper_ids=set(inventory["papers"]);unit_ids=set(inventory["units"])
    if set(seed_data["papers"])!=paper_ids or set(seed_data["units"])!=unit_ids:
        raise FinalizeError("seed IDs do not match frozen inventory")
    results_for={p:[] for p in paper_ids};unit_results={}
    for row in rows:
        frozen=read_json(Path(row["task_dir"])/"task.json")
        path=Path(row["result_path"])
        if not path.is_file():raise FinalizeError("accepted task has missing result "+row["task_id"])
        result=parse_result(path)
        if result.get("task_id")!=row["task_id"] or result.get("input_sha256")!=row["input_sha256"] or result.get("status")!="ok":
            raise FinalizeError("accepted result identity mismatch")
        if frozen["role"]=="UNIT_FILL":
            for unit in result["units"]:
                if unit["id"] in unit_results:raise FinalizeError("duplicate Unit semantic result")
                unit_results[unit["id"]]=unit
            continue
        pid=frozen.get("paper_id")
        if pid not in paper_ids:raise FinalizeError("accepted task has unknown Paper ID")
        results_for[pid].append(result)
    output=Path(out)
    if output.exists() or output.is_symlink():raise FinalizeError("finalize requires a fresh output directory")
    output.parent.mkdir(parents=True,exist_ok=True)
    staging=Path(tempfile.mkdtemp(prefix=".metadata-candidate-",dir=output.parent));meta=staging/"metadata"
    atomic_write(meta/"manifest.json",pin);atomic_write(meta/"domains.json",domain_data)
    # Schema files are the same source shipped by the shared package.
    for file in schema_directory().glob("*.json"):
        target=meta/"schemas/v4"/file.name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(file.read_bytes())
    library=next((x["commit"] for x in pin["libraries"] if x["namespace"]=="Qatlib"),pin["libraries"][0]["commit"])
    for pid in sorted(paper_ids):
        source=src.get(pid,{})
        if source.get("status")!="text_ready" or not source.get("source",{}).get("sha256"):
            raise FinalizeError("missing original source: "+pid)
        seed=seed_data["papers"][pid]
        if not seed.get("claim_complete") and not any(x.get("sections_read") for x in results_for[pid]):
            raise FinalizeError("claim extraction incomplete: "+pid)
        paper=merge_paper(seed,results_for[pid])
        paper["source"]=source["source"]
        review=paper.get("coverage_review",{})
        if review.get("status")!="reviewed" or review.get("library_commit")!=library:
            raise FinalizeError("historical assembly cannot auto-assign semantic review: "+pid)
        if {x["fqn"] for x in paper["theorem_bindings"]}!=set(inventory["papers"][pid]["expected_fqns"]):
            raise FinalizeError("incomplete expected binding set: "+pid)
        atomic_write(meta/"papers"/(pid+".json"),paper)
    for uid in sorted(unit_ids):
        unit=dict(seed_data["units"][uid])
        if uid in unit_results:
            row=unit_results[uid]
            unit.update(summary=row["summary"],domains=row["domains"])
        if not unit.get("summary"):raise FinalizeError("incomplete Unit: "+uid)
        atomic_write(meta/"units"/unit["level"]/(uid+".json"),unit)
    write_indexes(staging,registry)
    findings=validate_tree(staging,inventory,registry)
    if findings:
        atomic_write(staging/"validation-failures.json",[f.__dict__ for f in findings])
        raise FinalizeError(f"candidate validation failed: {len(findings)} findings; preserved at {staging}")
    report={"schema_version":4,"papers":len(paper_ids),"units":len(unit_ids),"theorems":len(declarations),
        "unaccepted_tasks":0,"missing_source":0,"incomplete_units":0,"incomplete_coverage_dimensions":0,"dangling_refs":0,"ready_for_staging":False,"historical_migration_only":True}
    atomic_write(staging/"coverage-report.json",report)
    atomic_write(staging/"ledger.json",{"tasks":len(rows),"accepted":len(rows),"input_digests":{x["task_id"]:x["input_sha256"] for x in rows}})
    staging.rename(output)
    return {"out":str(output),"report":report,"ledger":str(output/"ledger.json")}

def assemble_verified_records(out, *, papers, units, expected, source_index, source_receipt,
                              registry, manifest, domains, curated_notes=None, require_complete_notes=False, historical_migration=False):
    """Assemble reviewed final records without rewriting their coverage provenance.

    Used after multi-phase production queues have been independently collected.
    The final preflight must supply the exact set of accepted source IDs and
    reviewed records. Missing source, bindings, coverage or Unit code inventory
    is a hard failure, not a placeholder.
    """
    if not historical_migration:
        raise FinalizeError("legacy migration assembler is not a release writer; use transition apply")
    from .rebase import source_identity
    declarations,_=registry_map(registry)
    if set(declarations)!=set(expected["theorems"]):raise FinalizeError("final registry inventory mismatch")
    if set(papers)!=set(expected["papers"]) or set(units)!=set(expected["units"]):
        raise FinalizeError("reviewed Paper/Unit inventory incomplete")
    if source_receipt.get("errors") or set(papers)-set(source_receipt.get("verified_ids",[])):
        raise FinalizeError("source artifact verification incomplete")
    source_rows=source_index.get("records",source_index)
    library=next(x["commit"] for x in manifest["libraries"] if x["namespace"]=="Qatlib")
    for pid,p in papers.items():
        source=source_rows.get(pid,{})
        if source.get("status")!="text_ready" or not source.get("source",{}).get("sha256") or source_identity(p.get("source",{}))!=source_identity(source["source"]):
            raise FinalizeError("source identity mismatch: "+pid)
        verified=source_receipt.get("verified_sources",{}).get(pid,{})
        if verified != {"source_sha256":source["source"]["sha256"],"text_sha256":source.get("text_sha256"),"supplement_sha256":sorted(x["sha256"] for x in source["source"].get("supplements",[]))}:
            raise FinalizeError("source artifact receipt is stale: "+pid)
        review=p.get("coverage_review",{})
        if review.get("status")!="reviewed" or review.get("library_commit")!=library:
            raise FinalizeError("coverage review is not pinned to final library: "+pid)
        if {x["fqn"] for x in p["theorem_bindings"]}!=set(expected["papers"][pid]["expected_fqns"]):
            raise FinalizeError("expected binding set incomplete: "+pid)
    output=Path(out)
    if output.exists() or output.is_symlink():raise FinalizeError("assemble requires fresh output")
    output.parent.mkdir(parents=True,exist_ok=True)
    staging=Path(tempfile.mkdtemp(prefix=".metadata-reviewed-",dir=output.parent));meta=staging/"metadata"
    atomic_write(meta/"manifest.json",manifest);atomic_write(meta/"domains.json",domains)
    for file in schema_directory().glob("*.json"):
        atomic_write(meta/"schemas/v4"/file.name,file.read_bytes(),raw=True)
    for pid,p in sorted(papers.items()):atomic_write(meta/"papers"/(pid+".json"),p)
    for uid,u in sorted(units.items()):atomic_write(meta/"units"/u["level"]/(uid+".json"),u)
    if curated_notes is not None:atomic_write(meta/"theorem_notes.json",curated_notes)
    derived=write_indexes(staging,registry)
    if require_complete_notes and any(row["note_source"]=="formal_statement" for row in derived["theorems.json"].values()):
        raise FinalizeError("complete natural-language theorem Notes required")
    findings=validate_tree(staging,expected,registry)
    if findings:
        atomic_write(staging/"validation-failures.json",[f.__dict__ for f in findings])
        raise FinalizeError(f"candidate validation failed: {len(findings)} findings; preserved at {staging}")
    report={"schema_version":4,"papers":len(papers),"units":len(units),"theorems":len(declarations),
            "missing_source":0,"incomplete_coverage_dimensions":0,"dangling_refs":0,
            "ready_for_staging":False,"historical_migration_only":True,"public_commit":library,
            "excluded_papers":len(manifest.get("excluded_papers",{})),
            "theorem_note_counts":dict(Counter(row["note_source"] for row in derived["theorems.json"].values()))}
    atomic_write(staging/"coverage-report.json",report);staging.rename(output)
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("queue","seed","results","out","expected","source-index","registry","manifest","domains"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--historical-migration",action="store_true",help="reproduce migration only; cannot authorize release")
    a=parser.parse_args(argv)
    try:
        receipt=finalize(a.queue,a.seed,a.results,a.out,expected=a.expected,source_index=a.source_index,registry=a.registry,manifest=a.manifest,domains=a.domains,historical_migration=a.historical_migration)
    except (ValueError,OSError,sqlite3.Error) as error:
        print(json.dumps({"status":"rejected","error":str(error)}));return 1
    print(json.dumps(receipt));return 0
if __name__=="__main__":raise SystemExit(main())
