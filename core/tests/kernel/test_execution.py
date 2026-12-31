import asyncio

import pytest

from clark.kernel import execution


async def test_invocations_are_local_to_each_async_task():
    async def call(task_id):
        with execution.bind_invocation(task_id, None):
            await asyncio.sleep(0)
            return execution.current_invocation().task_id

    assert await asyncio.gather(call("first"), call("second")) == ["first", "second"]
    assert execution.current_invocation() is None


def test_invocation_restores_after_exception():
    with pytest.raises(ValueError), execution.bind_invocation("task", None):
        raise ValueError("tool failed")
    assert execution.current_invocation() is None
