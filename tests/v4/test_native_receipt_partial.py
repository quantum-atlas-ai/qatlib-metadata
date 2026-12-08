"""Synthetic receipt fixture only; production uses actual native wire files."""
import json,hashlib,tempfile,unittest
from pathlib import Path
from qatlib_metadata.native_receipt import audit_native_swarm,ALIAS

class NativeReceiptPartial(unittest.TestCase):
    def test_only_matching_slots_are_eligible_after_explicit_review(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);run=root/"run";run.mkdir();sessions=root/"sessions"
            session="session_abcd";s=sessions/"wd_fixture"/session/"agents";(s/"main").mkdir(parents=True)
            requested={"model":ALIAS,"items":["tasks/a","tasks/b"],"prompt_template":"placeholder"}
            actual={**requested,"items":["tasks/a","tasks/wrong"]}
            (run/"dispatch-input.json").write_text(json.dumps(requested))
            (run/"summary.json").write_text("{}")
            call={"id":"call-1","function":{"name":"AgentSwarm","arguments":json.dumps(actual)}}
            (run/"stream.jsonl").write_text(json.dumps({"tool_calls":[call]})+"\n"+json.dumps({"type":"session.resume_hint","session_id":session})+"\n")
            ev=[]
            for i in (1,2):
                aid=f"agent-{i}"
                ev.extend([{"type":"subagent.spawned","subagentId":aid,"parentToolCallId":"call-1","swarmIndex":i},
                           {"type":"subagent.started","subagentId":aid},{"type":"subagent.completed","subagentId":aid}])
                (s/aid).mkdir()
                (s/aid/"wire.jsonl").write_text(json.dumps({"type":"profile.bind","modelAlias":ALIAS})+"\n"+json.dumps({"type":"usage.record","model":ALIAS})+"\n")
            (s/"main/wire.jsonl").write_text("\n".join(map(json.dumps,ev)))
            with self.assertRaisesRegex(ValueError,"native dispatch mismatch items"):
                audit_native_swarm(run,sessions)
            h=hashlib.sha256(json.dumps({"requested":requested["items"],"actual":actual["items"]},sort_keys=True).encode()).hexdigest()
            got=audit_native_swarm(run,sessions,approved_item_mismatch_sha256=h)
            self.assertEqual(got["eligible_items"],{"tasks/a":"agent-1"})
            self.assertEqual(set(got["failures"]),{"tasks/b"})
            self.assertEqual(got["verified_completed"],1)
            self.assertEqual(got["item_mismatches"],[{"index":2,"requested":"tasks/b","actual":"tasks/wrong"}])
