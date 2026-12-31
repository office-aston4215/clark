import httpx

from clark.common import http_pool


async def test_process_scope_reuses_and_closes_client():
    made = []

    def factory():
        client = httpx.AsyncClient()
        made.append(client)
        return client

    async with http_pool.scope():
        async with http_pool.borrow("memory", factory) as first:
            assert not first.is_closed
        async with http_pool.borrow("memory", factory) as second:
            assert second is first
        assert len(made) == 1 and not first.is_closed
    assert first.is_closed
