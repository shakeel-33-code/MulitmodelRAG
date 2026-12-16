"""Operator-approved connector activation, with atomic durable config writes."""
import copy
import json
import os
import tempfile
from pathlib import Path
from pydantic import Field
from ragcore.contracts import Contract

class Activate(Contract):
    template: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    source: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")

def templates(config):
    return {k:{"kind":v["kind"],"description":str(v.get("description",""))[:200]}
            for k,v in config.get("connector_templates",{}).items()}

def activate(config,actor,body):
    result=copy.deepcopy(config)
    if body.template not in result.get("connector_templates",{}):
        raise ValueError("unknown approved template")
    if body.source in result.get("sources",{}):
        raise ValueError("source already exists")
    result.setdefault("sources",{})[body.source]=copy.deepcopy(result["connector_templates"][body.template])
    # Only the acting administrator receives access; broader grants are operator-managed.
    result["users"][actor]["sources"].append(body.source)
    return result

def persist(path,config):
    path=Path(path)
    fd,temp=tempfile.mkstemp(prefix=".rag-config-",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(config,f,indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp): os.unlink(temp)
