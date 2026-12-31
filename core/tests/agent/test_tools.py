import ast
import asyncio
import re
import subprocess
import sys
import tracemalloc
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from clark.agent import tools
from clark.agent.tools import _bash
from clark.agent.tools import trigger as trigger_module
from clark.trigger import store


def _pings() -> set[int]:
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq PING.EXE", "/FO", "CSV", "/NH"], check=False, capture_output=True, text=True
    ).stdout
    return {int(line.split('","')[1]) for line in out.splitlines() if line.startswith('"PING.EXE"')}


async def _ping_started(before: set[int]) -> set[int]:
    async with asyncio.timeout(30):
        while not (started := _pings() - before):
            await asyncio.sleep(0.1)
    return started


async def test_bash_cancel_falls_back_to_proc_kill_when_taskkill_fails(monkeypatch):
    killed = []
    real_kill_tree = tools.kill_tree

    def fallback_kill(self):  # record, then really end the tree so wait() can return
        killed.append(self.pid)
        real_kill_tree(self.pid)

    monkeypatch.setattr(tools, "kill_tree", lambda pid: None)  # taskkill "failed"
    monkeypatch.setattr(asyncio.subprocess.Process, "kill", fallback_kill)
    before = _pings()
    task = asyncio.create_task(_bash("ping -n 60 127.0.0.1", None))
    await _ping_started(before)
    task.cancel()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)
    assert task.cancelled() and killed


async def test_bash_cancel_kills_tree_after_shell_exited(monkeypatch):
    seen = []
    monkeypatch.setattr(tools, "kill_tree", lambda pid: seen.append(pid))

    class Done:  # a shell that already exited (returncode set) but whose cancel still arrives
        pid, returncode = 4242, 0

        @property
        def stdout(self):
            return self

        async def read(self, n):
            raise asyncio.CancelledError

        async def wait(self):
            return 0

    async def fake(*a, **k):
        return Done()

    monkeypatch.setattr(asyncio, "create_subprocess_shell", fake)
    with pytest.raises(asyncio.CancelledError):
        await _bash("x", None)
    assert seen == [4242]


async def test_bash_cancel_kills_children():
    before = _pings()
    task = asyncio.create_task(_bash("ping -n 60 127.0.0.1", None))
    started = await _ping_started(before)  # the shell's child exists
    task.cancel()
    # bounded below the ping's 60 s: a child that is not killed holds the pipe until it ends by itself
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 30)
    async with asyncio.timeout(10):
        while started & _pings():
            await asyncio.sleep(0.1)


def _python(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


async def test_bash_large_output_goes_to_a_file_and_not_into_memory(tmp_path):
    lines = 1 << 20  # 64 MB
    code = f"import sys; [sys.stdout.buffer.write(b'%063d\\n' % i) for i in range({lines})]"
    tracemalloc.start()
    try:
        result = await _bash(_python(code), str(tmp_path))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    (file,) = (tmp_path / tools.BASH_OUTPUT_DIR).glob("*.txt")
    assert result.ok and str(file) in result.text and result.text.endswith(f"{lines - 1:063d}\n")
    assert file.stat().st_size == lines * 64 and len(result.text) < tools.BASH_KEEP_BYTES + 1000
    assert peak < 8 * tools.BASH_KEEP_BYTES


async def test_bash_small_output_comes_back_whole_and_leaves_no_file(tmp_path):
    result = await _bash(_python("print('a' * 200000); raise SystemExit(3)"), str(tmp_path))
    assert not result.ok and result.text.split() == ["exit", "code", "3", "a" * 200000]
    assert not any(tmp_path.iterdir())


async def test_bash_cancel_ends_a_command_that_is_writing(tmp_path):
    task = asyncio.create_task(_bash(_python("while True: print('x' * 9999)"), str(tmp_path)))
    async with asyncio.timeout(30):
        while not list(tmp_path.glob("*/*.txt")):
            await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 30)
    (file,) = tmp_path.glob("*/*.txt")
    size = file.stat().st_size
    file.unlink()  # closed: Windows refuses to remove an open file
    assert task.cancelled() and size


class _TriggerCtx:
    db = None


def test_bash_string_grants_nothing():
    names = lambda p: {t.name for t in tools.tools_for({"permissions": p}, _TriggerCtx())}
    assert "bash" in names({"bash": True})
    assert "bash" not in names({"bash": "false"})  # a non-empty string is truthy, but not a grant
    assert "bash" not in names({"bash": 1})


async def test_trigger_add_parses_spec_and_refuses_non_objects(monkeypatch):
    added = []

    async def create(db, **kwargs):
        added.append(kwargs)
        return {"id": "t1"}, None

    monkeypatch.setattr(trigger_module.store, "create", create)
    agent = {"id": "a1", "slug": "me", "permissions": {}}
    add = {t.name: t for t in tools.tools_for(agent, _TriggerCtx())}["trigger_add"]
    assert add.effect
    assert (await add.handler({"kind": "schedule", "spec": '{"cron": "* * * * *"}'})).text == "Trigger t1 added."
    assert added == [
        {"agent_slug": "me", "kind": "schedule", "spec": {"cron": "* * * * *"}, "created_by": "a1", "note": None}
    ]
    assert "must be a JSON object" in (await add.handler({"kind": "gmail", "spec": "[1]"})).text
    assert "not valid JSON" in (await add.handler({"kind": "gmail", "spec": "{"})).text
    assert len(added) == 1
    # The note says what to do when it fires; `store.create` is the one that reads and bounds it.
    await add.handler({"kind": "manual", "spec": "{}", "note": "check the laptop's disk space"})
    await add.handler({"kind": "manual", "spec": "{}"})
    assert [a["note"] for a in added[1:]] == ["check the laptop's disk space", None]
    assert "note" in add.schema["properties"]


@pytest.mark.db
async def test_trigger_add_result_has_no_secret(db, monkeypatch):
    kept = {}
    monkeypatch.setattr(store.keyring, "set_password", lambda svc, name, value: kept.__setitem__(name, value))
    monkeypatch.setattr(store.keyring, "delete_password", lambda svc, name: kept.pop(name))
    agent = await db.insert("agents", {"slug": f"t-tool-{uuid.uuid4().hex[:8]}", "name": "t", "enabled": False})
    try:
        by_name = {t.name: t for t in tools.tools_for(agent, SimpleNamespace(db=db))}
        text = (await by_name["trigger_add"].handler({"kind": "webhook", "spec": "{}"})).text
        (secret,) = kept.values()
        assert not re.search(r"[0-9a-f]{64}", text) and secret not in text
        trigger_id = re.search(r"Trigger (\S+) added", text).group(1)
        assert f"Agents page (trigger {trigger_id})" in text and "/w/" in text
        listed = (await by_name["trigger_list"].handler({})).text
        assert trigger_id in listed and secret not in listed
        assert "Unknown trigger kind" in (await by_name["trigger_add"].handler({"kind": "x", "spec": "{}"})).text
        other = {t.name: t for t in tools.tools_for({**agent, "id": str(uuid.uuid4())}, SimpleNamespace(db=db))}
        # `other` neither made it nor is woken by it (same row, another id)
        assert "does not wake you" in (await other["trigger_rm"].handler({"id": trigger_id})).text
        assert "removed" in (await by_name["trigger_rm"].handler({"id": trigger_id})).text
        assert "No trigger" in (await by_name["trigger_rm"].handler({"id": trigger_id})).text
    finally:
        await db.delete("agents", id=agent["id"])


def test_tools_has_no_function_level_imports():
    tree = ast.parse(
        (Path(__file__).parents[2] / "src" / "clark" / "agent" / "tools" / "__init__.py").read_text(encoding="utf-8")
    )
    inside = [
        n.lineno
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
        for n in ast.walk(f)
        if isinstance(n, ast.Import | ast.ImportFrom)
    ]
    assert inside == []


def test_tool_names_are_what_approval_may_list():
    names = tools.tool_names()
    assert {"gmail_send", "device_task", "bash", "tell_manager", "task_cancel", "file_write", "health_read"} <= names
    assert "nope" not in names


def test_the_core_prompt_names_only_tools_that_exist():
    path = Path(__file__).parents[3] / "supabase/migrations/010000_v1_0_0.sql"
    prompt = path.read_text("utf-8").split("$prompt$")[1]
    named = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", prompt)) - {
        "epistemic_status",
        "owner_statement",
        "occurred_at",
        "confirmed_fact",
        "external_info",
    }
    assert "task_split" in named and named <= tools.tool_names()
    # Others write memories too, and a fact taken from a document Core stored carries Core's name as external_info.
    own = ', statuses ["owner_statement", "confirmed_fact", "inference"] and documents "exclude"'
    assert 'work rules with writers ["owner", "agent:core"]' + own in prompt
    assert 'its id with writers ["agent:core"]' + own in prompt
