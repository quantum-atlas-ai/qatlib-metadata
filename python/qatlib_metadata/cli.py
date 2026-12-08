"""Command-line interface to the single shared Metadata implementation."""
from __future__ import annotations
import argparse,json,sys,importlib
from pathlib import Path
from .common import read_json,atomic_write
from .store import MetadataStore
from .schema import validate_tree
from .indexes import write_indexes
from .proposal import make_proposal,apply_proposal,validate_proposal
from .declarations import load_declarations

def registry_file(path):
    if path is None:return None
    path=Path(path)
    if path.suffix==".json":return read_json(path)
    rows=load_declarations(path)
    sidecar=path.with_name(path.stem+".manifest.json")
    return {"declarations":rows,"modules":read_json(sidecar)["modules"] if sidecar.exists() else []}

def main(argv=None):
    argv=list(sys.argv[1:] if argv is None else argv)
    delegated={"declarations":"declarations","tasks":"tasks","collect":"collect","dispatch":"dispatch","finalize":"finalize","sources":"sources","transition":"transition"}
    if argv and argv[0] in delegated:
        return importlib.import_module("."+delegated[argv[0]],__package__).main(argv[1:])

    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    for name in ("validate","indexes","query","propose","apply"):
        p=sub.add_parser(name,aliases=["check"] if name=="validate" else []);p.add_argument("--root",type=Path,required=True)
        if name in {"validate","indexes","apply"}:p.add_argument("--registry",type=Path,required=name!="validate")
        if name=="validate":p.add_argument("--expected",type=Path)
        if name in {"query","propose"}:p.add_argument("--pin")
        if name=="query":
            p.add_argument("kind",choices=["paper","unit","theorem","papers_index","units_index","domains","manifest"])
            p.add_argument("id",nargs="?")
        if name=="propose":
            p.add_argument("--changes",type=Path,required=True);p.add_argument("--out",type=Path,required=True)
        if name=="apply":p.add_argument("--proposal",type=Path,required=True)
    for name in ("inventory","seed"):
        p=sub.add_parser(name)
        p.add_argument("--v2",type=Path,required=True)
        p.add_argument("--v3",type=Path,required=True)
        p.add_argument("--registry",type=Path,required=True)
        p.add_argument("--units",type=Path,required=True)
        p.add_argument("--out",type=Path,required=True)
        if name=="seed":
            p.add_argument("--source-index",type=Path,required=True)
            p.add_argument("--claims",type=Path)
    args=parser.parse_args(argv)
    if args.command in {"inventory","seed"}:
        from .inventory import build_inventory
        from .seed import build_seeds
        registry=registry_file(args.registry);units=read_json(args.units)
        if args.command=="inventory":
            result=build_inventory(args.v2,args.v3,registry,units)
            atomic_write(args.out,result)
        else:
            expected,result=build_seeds(args.v2,args.v3,registry,read_json(args.source_index),units,args.claims)
            args.out.mkdir(parents=True,exist_ok=True)
            atomic_write(args.out/"expected.json",expected)
            atomic_write(args.out/"seeds.json",result)
        print(json.dumps({"papers":len(result["papers"]),"units":len(result["units"])}));return 0
    if args.command in {"validate","check"}:
        findings=validate_tree(args.root,read_json(args.expected) if args.expected else None,registry_file(args.registry))
        print(json.dumps({"valid":not findings,"findings":[f.__dict__ for f in findings]},ensure_ascii=False,indent=2));return int(bool(findings))
    if args.command=="indexes":
        result=write_indexes(args.root,registry_file(args.registry))
        print(json.dumps({key:len(value) for key,value in result.items()}));return 0
    if args.command=="query":
        store=MetadataStore.open(args.root,args.pin);accessor=getattr(store,args.kind)
        result=accessor(args.id) if args.id is not None else accessor()
    elif args.command=="propose":
        store=MetadataStore.open(args.root,args.pin);result=make_proposal(store,read_json(args.changes));atomic_write(args.out,result)
    else:result=apply_proposal(args.root,read_json(args.proposal),registry_file(args.registry))
    print(json.dumps(result,ensure_ascii=False,indent=2));return 0
