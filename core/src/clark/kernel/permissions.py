"""An Agent's `permissions` column is free jsonb; this is what it may hold. A wrong type is refused when written
(the Agents page), and the readers grant nothing for a value that is not exactly right."""

CONTROL_TOOLS = ("task_done", "task_failed", "tell_manager")  # an approval would not make sense for these
MEMORY_LEVELS = ("none", "read", "write")  # absent means write (D-CE)
SENSITIVITIES = ("normal", "personal", "sensitive", "secret_ref")  # of a memory, lowest first (D-GC)
OVERSEE = ("team", "all")  # its own subtree, or everything and read only (D-GH); absent means nothing


def _flag(item) -> bool:
    return isinstance(item, bool)


def _names(item) -> bool:
    return isinstance(item, list) and all(isinstance(a, str) for a in item)


def _folders_by_device(item) -> bool:
    return isinstance(item, dict) and all(isinstance(k, str) and _names(v) for k, v in item.items())


# Every permission: (whether a value is right, what the refusal says it must be).
KNOWN = {
    "bash": (_flag, "true or false"),
    "web": (_flag, "true or false"),
    "browser": (_flag, "true or false"),
    "health": (_flag, "true or false"),
    "google_accounts": (_names, "a list of account emails"),
    "memory": (lambda item: item in MEMORY_LEVELS, "none, read or write"),
    "memory_sensitivity": (lambda item: item in SENSITIVITIES, "normal, personal, sensitive or secret_ref"),
    **dict.fromkeys(("devices", "credentials", "approval", "paths", "mcp"), (_names, "a list of strings")),
    "oversee": (lambda item: item in OVERSEE, "team or all"),
    "device_paths": (_folders_by_device, "an object of device ids to lists of folders"),
}


class PermissionsError(ValueError):
    """A refusal in words for the owner."""


def validate(value) -> dict:
    if not isinstance(value, dict):
        raise PermissionsError("permissions must be a JSON object.")
    for key, item in value.items():
        if key not in KNOWN:
            raise PermissionsError(f"permissions.{key} is not a known permission (one of {', '.join(KNOWN)}).")
        right, must = KNOWN[key]
        if not right(item):
            raise PermissionsError(f"permissions.{key} must be {must}.")
        if key == "approval" and (control := [a for a in item if a in CONTROL_TOOLS]):
            raise PermissionsError(f"permissions.approval cannot list {', '.join(control)}: they end the task.")
        if key == "approval" and "approval_decide" in item:
            raise PermissionsError("permissions.approval cannot list approval_decide: it would wait on itself.")
    return value


def memory_level(agent: dict) -> str | None:
    """An Agent row's memory access: `read` or `write` (absent: write, D-CE); None for `none` or a wrong value."""
    level = (agent.get("permissions") or {}).get("memory", "write")
    return level if level in ("read", "write") else None


def memory_sees(agent: dict) -> tuple[str, ...] | None:
    """The sensitivities of the memories an Agent row may see: up to its `permissions.memory_sensitivity` (D-GC). None
    is no limit (absent, as an absent `memory` is write); a wrong value sees normal memories only."""
    own = agent.get("permissions") or {}
    if "memory_sensitivity" not in own:
        return None
    limit = own["memory_sensitivity"]
    return SENSITIVITIES[: SENSITIVITIES.index(limit) + 1] if limit in SENSITIVITIES else SENSITIVITIES[:1]


def strings(agent: dict, key: str) -> list[str]:
    """The strings of a list permission; anything else grants none (`in` on a string would be a substring test)."""
    value = (agent.get("permissions") or {}).get(key)
    return [a for a in value if isinstance(a, str)] if isinstance(value, list) else []


def allowed_devices(agent: dict) -> list[str]:
    """The device ids in an Agent row's `permissions.devices` (a list's strings; anything else grants none)."""
    return strings(agent, "devices")


def approval_required(agent: dict) -> list[str]:
    """The tool names in an Agent row's `permissions.approval`: each call of them waits for the owner (same reading
    as `allowed_devices`)."""
    return strings(agent, "approval")


def allowed_credentials(agent: dict) -> list[str]:
    """The credential names in an Agent row's `permissions.credentials` (same reading as `allowed_devices`)."""
    return strings(agent, "credentials")


def allowed_mcp(agent: dict) -> list[str]:
    """The MCP server names in an Agent row's `permissions.mcp` (same reading as `allowed_devices`)."""
    return strings(agent, "mcp")


def allowed_paths(agent: dict) -> list[str]:
    """The folders in an Agent row's `permissions.paths` (drive roots allowed; same reading as `allowed_devices`)."""
    return strings(agent, "paths")


def allowed_device_paths(agent: dict) -> dict[str, list[str]]:
    """The folders per device in an Agent row's `permissions.device_paths` (D-EU): each device's list of strings;
    anything else grants none. The device must also be in `permissions.devices` (the file tools check)."""
    value = (agent.get("permissions") or {}).get("device_paths")
    if not isinstance(value, dict):
        return {}
    return {
        d: [f for f in v if isinstance(f, str)] for d, v in value.items() if isinstance(d, str) and isinstance(v, list)
    }


def web_allowed(agent: dict) -> bool:
    """`permissions.web` is exactly true (D-DW): a string like "true" grants nothing."""
    return (agent.get("permissions") or {}).get("web") is True


def browser_allowed(agent: dict) -> bool:
    """`permissions.browser` is exactly true (D-GD): the Agent acts in the browser that holds the owner's sign-ins."""
    return (agent.get("permissions") or {}).get("browser") is True


def health_allowed(agent: dict) -> bool:
    """`permissions.health` is exactly true: what the Agent reads goes to its model's provider."""
    return (agent.get("permissions") or {}).get("health") is True


def oversight(agent: dict) -> str | None:
    """What an Agent row oversees: `team` (the Agents below it), `all`, or None for absent or a wrong value."""
    level = (agent.get("permissions") or {}).get("oversee")
    return level if level in OVERSEE else None
