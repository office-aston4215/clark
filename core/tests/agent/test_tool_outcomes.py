from clark.agent.tools.file import file_tools
from clark.providers.base import invoke


async def test_denied_file_write_is_a_failed_call(tmp_path):
    root = tmp_path / "allowed"
    root.mkdir()
    spec = next(t for t in file_tools({"permissions": {"paths": [str(root)]}}, None) if t.name == "file_write")
    output = await invoke(spec.handler, spec.name, {"path": str(tmp_path / "outside"), "content": "x"})
    assert not output.ok
    assert output.code == "path_refused"
    assert output.effect_state == "none"
    assert not (tmp_path / "outside").exists()


async def test_missing_file_is_not_success(tmp_path):
    spec = next(t for t in file_tools({"permissions": {"paths": [str(tmp_path)]}}, None) if t.name == "file_read")
    output = await invoke(spec.handler, spec.name, {"path": str(tmp_path / "missing")})
    assert not output.ok
    assert output.code == "os_error"


async def test_exception_outcome_does_not_claim_no_effect():
    async def broke(args):
        raise OSError("after writing")

    output = await invoke(broke, "write", {})
    assert not output.ok
    assert output.effect_state == "unknown"


async def test_sdk_hook_keeps_structured_failure(tmp_path):
    from types import SimpleNamespace

    from clark.providers.claude_sdk import ClaudeSdkProvider, _sdk_tool

    spec = next(t for t in file_tools({"permissions": {"paths": [str(tmp_path)]}}, None) if t.name == "file_read")
    recorded = []

    async def finished(call, name, result):
        recorded.append(result)

    provider = ClaudeSdkProvider("m", None, str(tmp_path))
    provider._events = SimpleNamespace(finished=finished)
    args = {"path": str(tmp_path / "missing")}
    response = await _sdk_tool(spec, provider._outcomes).handler(args)
    # The SDK's server passes on `content` and `is_error` only: the outcome must not depend on anything else.
    assert set(response) == {"content"}
    await provider._post(
        {
            "tool_use_id": "c",
            "tool_name": "mcp__clark__file_read",
            "tool_input": args,
            "tool_response": response["content"],
        },
        None,
        None,
    )
    assert not recorded[0].ok and recorded[0].code == "os_error"
    assert not any(provider._outcomes.values())  # each outcome is used once
    await provider._failed({"tool_use_id": "d", "tool_name": "Bash", "error": "failed"}, None, None)
    assert not recorded[1].ok
