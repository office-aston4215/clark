"""The argument schema most built-in tools use."""


def text_schema(required: dict[str, str], optional: dict[str, str] | None = None) -> dict:
    """Text arguments, each name with its description."""
    props = required | (optional or {})
    return {
        "type": "object",
        "properties": {k: {"type": "string", "description": d} for k, d in props.items()},
        "required": list(required),
    }
