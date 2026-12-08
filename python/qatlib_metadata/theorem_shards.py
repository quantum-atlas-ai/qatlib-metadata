"""Deterministic physical storage for the logical v4 theorem index.

The shared API always returns the same FQN-to-record mapping. Large indexes
are partitioned by the first hexadecimal digit of SHA-256(FQN), so no Git
blob approaches the hosting service's file size limit.
"""
from __future__ import annotations
import hashlib,json
from pathlib import Path
from .common import atomic_write,digest_bytes,read_json,safe_path
FORMAT="qatlib-theorem-shards-v1"
PREFIXES=tuple("0123456789abcdef")
THRESHOLD=48*1024*1024

def prefix(fqn):return hashlib.sha256(fqn.encode("utf-8")).hexdigest()[0]
def compact(value):return (json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode("utf-8")
def is_descriptor(value):return isinstance(value,dict) and value.get("format")==FORMAT
def validate_descriptor(value):
    if set(value)!={"format","schema_version","count","shards"} or value["schema_version"]!=4 or not isinstance(value["count"],int) or value["count"]<0:
        raise ValueError("invalid theorem index shard descriptor")
    rows=value["shards"]
    if not isinstance(rows,list) or [x.get("prefix") for x in rows]!=list(PREFIXES):
        raise ValueError("theorem shard prefix inventory differs")
    for row in rows:
        p=row["prefix"]
        if set(row)!={"prefix","file","sha256","count"} or row["file"]!=f"theorems/{p}.json" or not isinstance(row["count"],int) or row["count"]<0:
            raise ValueError("invalid theorem shard entry")
    if sum(x["count"] for x in rows)!=value["count"]:raise ValueError("theorem shard count mismatch")
def read_shard(root,row):
    path=safe_path(root,row["file"])
    data=path.read_bytes()
    if digest_bytes(data)!=row["sha256"]:raise ValueError("theorem shard digest mismatch: "+row["file"])
    result=read_json(path)
    if not isinstance(result,dict) or len(result)!=row["count"] or any(prefix(fqn)!=row["prefix"] for fqn in result):
        raise ValueError("invalid theorem shard contents: "+row["file"])
    return result
def load_index(root):
    root=Path(root);value=read_json(root/"theorems.json")
    if not is_descriptor(value):return value
    validate_descriptor(value)
    expected={x["file"] for x in value["shards"]}
    actual={p.relative_to(root).as_posix() for p in (root/"theorems").glob("*.json")}
    if actual!=expected:raise ValueError("physical theorem shard inventory differs")
    result={}
    for row in value["shards"]:
        shard=read_shard(root,row)
        if result.keys()&shard.keys():raise ValueError("duplicate theorem FQN across shards")
        result.update(shard)
    if len(result)!=value["count"]:raise ValueError("theorem index count mismatch")
    return result
def load_one(root,fqn):
    root=Path(root);value=read_json(root/"theorems.json")
    if not is_descriptor(value):return value[fqn]
    validate_descriptor(value)
    row=value["shards"][int(prefix(fqn),16)]
    return read_shard(root,row)[fqn]
def write_index(root,index,*,threshold=THRESHOLD):
    root=Path(root);payload=compact(index);shards=root/"theorems";path=root/"theorems.json"
    if len(payload)<=threshold and not shards.exists():
        atomic_write(path,index);return
    buckets={p:{} for p in PREFIXES}
    for fqn,row in index.items():buckets[prefix(fqn)][fqn]=row
    shards.mkdir(exist_ok=True)
    descriptors=[]
    for p in PREFIXES:
        relative=f"theorems/{p}.json";data=compact(buckets[p]);atomic_write(root/relative,data,raw=True)
        descriptors.append({"prefix":p,"file":relative,"count":len(buckets[p]),"sha256":digest_bytes(data)})
    atomic_write(path,{"format":FORMAT,"schema_version":4,"count":len(index),"shards":descriptors})
