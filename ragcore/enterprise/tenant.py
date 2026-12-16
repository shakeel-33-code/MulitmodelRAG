"""Configuration-level tenant boundaries; source grants remain mandatory."""
import re
def tenant(obj):
    value=obj.get("tenant","default")
    if not isinstance(value,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",value):
        raise ValueError("invalid tenant")
    return value
def validate(config):
    sources=config.get("sources",{})
    for spec in sources.values(): tenant(spec)
    for user in config["users"].values():
        scope=tenant(user)
        if any(name not in sources or tenant(sources[name])!=scope for name in user["sources"]):
            raise ValueError("cross-tenant source grant denied")
def may_reload(config,actor):
    # Legacy single-tenant deployments retain admin reload. In multi-tenant
    # deployments only an operator-marked platform administrator can reload.
    user=config["users"][actor]
    scopes={tenant(v) for v in config["users"].values()}|{tenant(v) for v in config.get("sources",{}).values()}
    return len(scopes)==1 or user.get("platform_admin") is True
