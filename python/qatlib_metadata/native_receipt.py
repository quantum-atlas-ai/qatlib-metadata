"""Audit native receipts when Kimi truncates the parent tool return.

No model call is made. Verify the exact requested swarm and each actual
subagent spawn/outcome/profile/usage. Parent summary-read commands are
separately surfaced and require prior human-readable inspection.
"""
from pathlib import Path
import json,re,hashlib
ALIAS="deepseek-official/deepseek-flash"
def events(file):
 with file.open() as f:
  for line in f:
   try:yield json.loads(line)
   except ValueError:continue
def audit_native_swarm(run, session_root=None, approved_parent_calls_sha256=None, approved_item_mismatch_sha256=None):
 run=Path(run)
 report=json.loads((run/"summary.json").read_text())
 requested=json.loads((run/"dispatch-input.json").read_text())
 calls=[];session=None
 for e in events(run/"stream.jsonl"):
  if e.get("type")=="session.resume_hint":session=e.get("session_id")
  calls+=e.get("tool_calls",[])
 swarms=[c for c in calls if c.get("function",{}).get("name")=="AgentSwarm"]
 if len(swarms)!=1 or not isinstance(session,str) or not re.fullmatch(r"session_[0-9a-f-]+",session):raise ValueError("missing unique native call/session")
 call=swarms[0];args=json.loads(call["function"]["arguments"])
 for key in ("model","prompt_template"):
  if args.get(key)!=requested.get(key):raise ValueError("native dispatch mismatch "+key)
 if args["model"]!=ALIAS:raise ValueError("wrong native model")
 requested_items=requested.get("items");actual_items=args.get("items")
 if not isinstance(requested_items,list) or not isinstance(actual_items,list) or len(requested_items)!=len(actual_items):
  raise ValueError("native dispatch mismatch item count")
 mismatches=[{"index":i,"requested":a,"actual":b} for i,(a,b) in enumerate(zip(requested_items,actual_items),1) if a!=b]
 mismatch_sha=hashlib.sha256(json.dumps({"requested":requested_items,"actual":actual_items},sort_keys=True).encode()).hexdigest()
 if mismatches and mismatch_sha!=approved_item_mismatch_sha256:
  raise ValueError("native dispatch mismatch items; inspect exact slots before partial acceptance "+mismatch_sha)
 if len(set(requested_items))!=len(requested_items):raise ValueError("duplicate requested swarm items")
 extra_calls=[c for c in calls if c is not call]
 extra=[c["function"]["name"] for c in extra_calls]
 extra_sha=hashlib.sha256(json.dumps(extra_calls,sort_keys=True).encode()).hexdigest()
 if extra and extra_sha!=approved_parent_calls_sha256:raise ValueError("parent used extra tools; inspect exact calls before acceptance "+extra_sha)
 if len(set(args["items"]))!=len(args["items"]):raise ValueError("duplicate swarm items")
 roots=list((Path(session_root) if session_root else Path.home()/".kimi-code/sessions").glob("wd_*/"+session))
 if len(roots)!=1:raise ValueError("ambiguous native session")
 root=roots[0];spawn={};outcomes={};started=set()
 for e in events(root/"agents/main/wire.jsonl"):
  typ=e.get("type");aid=e.get("subagentId")
  if typ=="subagent.spawned":
   if e.get("parentToolCallId")!=call["id"] or aid in spawn or not isinstance(aid,str) or not re.fullmatch(r"agent-[0-9]+",aid):raise ValueError("unexpected native spawn")
   spawn[aid]=e
  elif typ=="subagent.started":started.add(aid)
  elif typ in {"subagent.completed","subagent.failed","subagent.cancelled","subagent.timed_out"}:
   if aid in outcomes:raise ValueError("duplicate native terminal event")
   outcomes[aid]=typ.removeprefix("subagent.")
 indices=[e["swarmIndex"] for e in spawn.values()]
 if sorted(indices)!=list(range(1,len(args["items"])+1)):raise ValueError("native spawn inventory differs from items")
 eligible={};failures={};requests=0
 for aid,e in spawn.items():
  index=e["swarmIndex"]-1
  item=requested_items[index]
  bind=[];uses=[]
  wire=root/"agents"/aid/"wire.jsonl"
  if wire.exists():
   for row in events(wire):
    if row.get("type")=="profile.bind":bind.append(row.get("modelAlias"))
    if row.get("type")=="usage.record":uses.append(row.get("model"))
  requests+=len(uses)
  if item!=actual_items[index]:failures[item]="native dispatched a different item; exact slot must be retried";continue
  if aid not in started or outcomes.get(aid)!="completed":failures[item]="native outcome "+str(outcomes.get(aid))
  elif not bind or not uses or any(x!=ALIAS for x in bind+uses):failures[item]="native model evidence missing or mismatched"
  else:eligible[item]=aid
 result={"session_id":session,"model_alias":ALIAS,"requested":len(args["items"]),"spawned":len(spawn),"verified_completed":len(eligible),"eligible_items":eligible,"failures":failures,"usage_records":requests,"parent_extra_tools":extra,"parent_extra_calls_sha256":extra_sha,"item_mismatches":mismatches,"item_mismatch_sha256":mismatch_sha,"skill_verification_error":report.get("verification_error"),"elapsed_s":report.get("elapsed_s"),"peak_pss_bytes":report.get("peak_tree_pss_bytes")}
 (run/"native-audit.json").write_text(json.dumps(result,indent=2)+"\n")
 return result
