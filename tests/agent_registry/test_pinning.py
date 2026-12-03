import asyncio
from uuid import uuid4
import pytest
from app.rehearsal import store
from app.db.agent_repository import RevisionConflict, AgentNotFound


async def test_first_bind_cutover_and_retry(repo):
    await store.migrate(repo)
    def ready(release):
        return dict(revision_id=release, digest="1"*64, build="2"*64, format="order-v1", volume="volume")
    first, second, key = (str(uuid4()) for _ in range(3))
    await store.switch(repo, first, 0, "admin", ready)
    results = await asyncio.gather(*(store.bind(repo, "owner", key, ready) for _ in range(8)),
                                  store.switch(repo, second, 1, "admin", ready))
    assert all(row == results[0] for row in results[:-1])
    assert results[0]["release_id"] == {1:first,2:second}[results[0]["generation"]]
    assert await store.bind(repo,"owner",key,ready) == results[0]
    assert (await store.bind(repo,"owner",str(uuid4()),ready))["release_id"] == second
    with pytest.raises(RevisionConflict):
        await store.switch(repo,first,1,"admin",ready)
    async with repo.sessions() as session:
        with pytest.raises(AgentNotFound):
            await store.owned(session, results[0]["id"], "other")
