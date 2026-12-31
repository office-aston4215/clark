"""Argument schemas for account-scoped Google operations."""


def account_schema(required: dict, optional: dict | None = None) -> dict:
    props = {"account": "Google account email (one of this agent's google_accounts).", **required, **(optional or {})}
    return {
        "type": "object",
        "properties": {k: {"type": "string", "description": d} for k, d in props.items()},
        "required": ["account", *required],
    }
