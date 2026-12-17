"""Process-local bounded debug records; never store prompts, credentials or row contents."""
from collections import OrderedDict
import threading
import time

class TraceStore:
    def __init__(self,limit=500,ttl=3600,store=None):
        self.lock=threading.Lock()
        self.items=OrderedDict()
        self.limit=limit
        self.ttl=ttl
        self.store=store

    def put(self,ident,owner,sources,output,elapsed,tenant="default"):
        item={"request_id":ident,"mode":output.get("mode"),"planner":output.get("planner"),
              "generation":output.get("generation"),"policy_revision":output.get("policy_revision"),
              "timings":output.get("timings",{}),"elapsed_ms":round(elapsed*1000,2),
              "sources":sorted(sources),"evidence_count":len(output.get("evidence",[])),
              "partial":bool(output.get("partial")),"diagnostics":[
                  {k:d[k] for k in ("source","engine","status") if k in d}
                  for d in output.get("diagnostics",[])],
              "ranking":[{"source":h["source"],"modality":h["modality"],
                          "fusion_score":h.get("fusion_score"),"rerank_score":h.get("rerank_score")}
                         for h in output.get("evidence",[])],
              "evidence_digests":{h["id"]:{"source":h["source"],"digest":h["provenance"]["content_sha256"]}
                                  for h in output.get("evidence",[]) if "provenance" in h}}
        if self.store is not None:
            self.store.put_trace(ident,tenant,owner,item,self.ttl)
            return
        with self.lock:
            self.items[ident]=(time.monotonic(),tenant,owner,item)
            self.items.move_to_end(ident)
            while len(self.items)>self.limit: self.items.popitem(last=False)

    def get(self,ident,owner,grants,tenant="default"):
        if self.store is not None:
            item=self.store.get_trace(ident,tenant,owner)
            return item if item and set(item["sources"])<=grants else None
        with self.lock:
            entry=self.items.get(ident)
            if entry is None: return None
            stamp,scope,who,item=entry
            if time.monotonic()-stamp>self.ttl:
                del self.items[ident]
                return None
            if scope!=tenant or who!=owner or not set(item["sources"])<=grants: return None
            return item
