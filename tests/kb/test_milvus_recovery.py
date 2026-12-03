"""Exercise knowledge retrieval at the PyMilvus SDK boundary without external services."""
import asyncio
from threading import Event

import pytest
import pytest_asyncio
from pymilvus.client.types import Status
from pymilvus.exceptions import ErrorCode, MilvusException

from app.core import retrieval
from app.core.execution import execution_scope
from app.core.retrieval_errors import RetrievalFailure, VectorUnavailable
from app.kb import milvus_client as mc


class SearchClient:
    def __init__(self, error=None):
        self.error = error
        self.searches = 0
        self.closed = False

    def has_collection(self, _):
        return True

    def load_collection(self, _):
        raise AssertionError("online search must not load or provision collections")

    def search(self, *_args, **_kwargs):
        self.searches += 1
        if self.error:
            raise self.error
        return [[{"id": 7, "distance": 0.8, "entity": {
            "question": "实验软垫是什么材料", "answer": "合成材料",
            "section_path": "实验", "content_type": "faq", "category": "商品",
        }}]]

    def close(self):
        self.closed = True


@pytest_asyncio.fixture(autouse=True)
async def empty_client_cache():
    await mc.close_client()
    yield
    await mc.close_client()


@pytest.mark.asyncio
async def test_search_recovers_cached_closed_channel(monkeypatch):
    stale = SearchClient(ValueError("Cannot invoke RPC on closed channel!"))
    healthy = SearchClient()
    clients = iter([stale, healthy])

    def connect(**kwargs):
        assert kwargs["dedicated"] and 0 < kwargs["timeout"] <= 2
        return next(clients)

    monkeypatch.setattr(mc, "MilvusClient", connect)

    assert (await retrieval.search_knowledge("实验软垫", strategy="bm25"))[0]["id"] == 7
    assert stale.closed and not healthy.closed
    assert stale.searches == healthy.searches == 1


@pytest.mark.asyncio
async def test_concurrent_outage_limits_reconnects(monkeypatch):
    stale = SearchClient(ValueError("Cannot invoke RPC on closed channel!"))
    connections = 0

    def connect(**kwargs):
        nonlocal connections
        connections += 1
        if connections == 1:
            return stale
        raise MilvusException(Status.CONNECT_FAILED, "server unavailable")

    monkeypatch.setattr(mc, "MilvusClient", connect)
    outcomes = await asyncio.gather(
        *(retrieval.search_knowledge("实验软垫", strategy="bm25") for _ in range(5)),
        return_exceptions=True,
    )
    assert all(isinstance(exc, VectorUnavailable) for exc in outcomes)
    assert connections == 2 and stale.closed and stale.searches == 1


@pytest.mark.asyncio
async def test_collection_error_is_not_replayed_or_reported_as_outage(monkeypatch):
    client = SearchClient(MilvusException(ErrorCode.COLLECTION_NOT_FOUND, "collection not found"))
    monkeypatch.setattr(mc, "MilvusClient", lambda **kwargs: client)
    with pytest.raises(RetrievalFailure) as result:
        await retrieval.search_knowledge("实验软垫", strategy="bm25")
    assert not isinstance(result.value, VectorUnavailable)
    assert client.searches == 1 and not client.closed


@pytest.mark.asyncio
async def test_reloading_query_channel_is_unavailable_without_client_rotation(monkeypatch):
    client = SearchClient(MilvusException(503, "channel distribution is not serviceable: channel not available"))
    monkeypatch.setattr(mc, "MilvusClient", lambda **kwargs: client)
    with pytest.raises(VectorUnavailable):
        await retrieval.search_knowledge("实验软垫", strategy="bm25")
    assert client.searches == 1 and not client.closed


@pytest.mark.asyncio
async def test_queued_read_expires_without_contacting_milvus(monkeypatch):
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), Event()
    client = SearchClient()
    monkeypatch.setattr(mc, "MilvusClient", lambda **kwargs: client)

    def occupy_executor():
        loop.call_soon_threadsafe(started.set)
        assert release.wait(4)

    occupied = asyncio.create_task(mc.acall(occupy_executor))
    try:
        await asyncio.wait_for(started.wait(), 2)
        with execution_scope(0.05), pytest.raises(TimeoutError):
            await retrieval.search_knowledge("实验软垫", strategy="bm25")
    finally:
        release.set()
        await occupied
    await retrieval.search_knowledge("实验软垫", strategy="bm25")
    assert client.searches == 1
