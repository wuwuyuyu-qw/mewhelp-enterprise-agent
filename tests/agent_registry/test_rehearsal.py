import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core import release_reconcile
from app.core.release_identity import build_identity
from app.db import release_repository as releases
from app.db.agent_repository import RevisionConflict
from app.rehearsal import store
from app.rehearsal.router import Lab
from app.schemas.agent_registry import CreateRevision


async def verified_targets(repo, config):
    await repo.register("operator")
    targets = []
    for steps in (3,6):
        draft = await repo.create_revision(CreateRevision(config=config.model_copy(update={"max_agent_steps":steps}),
                                           request_id=uuid4()),"operator")
        intent = await releases.submit(repo,draft["id"],str(uuid4()),"operator",await asyncio.to_thread(build_identity))
        await release_reconcile.reconcile(repo)
        row = await releases.get(repo,intent["id"])
        assert row["status"]=="verified"
        targets.append(row)
    return targets


async def test_two_versions_drain_restart_and_recovery(repo, config, tmp_path, monkeypatch):
    await store.migrate(repo)
    old, new = await verified_targets(repo,config)
    lab = Lab(repo,tmp_path)
    try:
        first = await lab.start(old["id"])
        second = await lab.start(new["id"])
        await lab.switch(old["id"],0,"operator")
        bind_key = str(uuid4())
        pin = await store.bind(repo,"alice",bind_key,lab.ready)
        entered, proceed = asyncio.Event(), asyncio.Event()
        item = lab.pinned(pin)
        exchange = item.exchange
        async def pause(packet):
            entered.set()
            await proceed.wait()
            return await exchange(packet)
        monkeypatch.setattr(item,"exchange",pause)
        key = str(uuid4())
        pending = asyncio.create_task(lab.operate(pin["id"],"alice",key,"turn"))
        await asyncio.wait_for(entered.wait(),10)
        try:
            duplicate = await lab.operate(pin["id"],"alice",key,"turn")
            assert duplicate["status"]=="running"
            await lab.switch(new["id"],1,"operator")
            drained = await lab.drain(first["instance_id"])
            assert drained["inflight"]==1 and drained["draining"]
            candidate = await store.bind(repo,"alice",str(uuid4()),lab.ready)
            assert await store.bind(repo,"alice",bind_key,lab.ready)==pin
            assert candidate["revision_id"]!=pin["revision_id"]
        finally:
            proceed.set()
        old_receipt = (await pending)["receipt"]
        assert old_receipt
        new_key = str(uuid4())
        new_receipt = (await lab.operate(candidate["id"],"alice",new_key,"turn"))["receipt"]
        assert new_receipt and old_receipt["volume"]!=new_receipt["volume"]
        new_item = lab.pinned(candidate)
        await new_item.stop()
        with pytest.raises(store.Unavailable):
            await store.bind(repo,"alice",str(uuid4()),lab.ready)
        await lab.start(old["id"])
        await lab.switch(old["id"],2,"operator")
        assert (await store.bind(repo,"alice",str(uuid4()),lab.ready))["release_id"]==old["id"]
        assert (await lab.operate(pin["id"],"alice",key,"turn"))["receipt"]==old_receipt
        await lab.close()
        lab = Lab(repo,tmp_path)
        await lab.start(old["id"])
        await lab.start(new["id"])
        with pytest.raises(RevisionConflict):
            await lab.operate(candidate["id"],"alice",str(uuid4()),"resume",old_receipt["interrupt_id"])
        receipts = []
        for session, evidence in ((pin,old_receipt),(candidate,new_receipt)):
            req = str(uuid4())
            if session is pin:
                async def lost(*args):
                    raise ConnectionError("simulated missing SQL commit")
                with monkeypatch.context() as context:
                    context.setattr(store,"finish",lost)
                    with pytest.raises(ConnectionError):
                        await lab.operate(session["id"],"alice",req,"resume",evidence["interrupt_id"])
            result = await lab.operate(session["id"],"alice",req,"resume",evidence["interrupt_id"])
            assert result["status"]=="done",result
            receipt = result["receipt"]
            assert receipt["instance_id"]!=evidence["instance_id"] and receipt["digest"]==session["digest"]
            receipts.append(receipt)
        assert [entry["route"] for entry in receipts]==["limit","continue"]
        stranded = await store.bind(repo,"alice",str(uuid4()),lab.ready)
        stranded_req = str(uuid4())
        await store.begin(repo,stranded["id"],"alice",stranded_req,"turn",None,lab.pinned)
        await store.abandon_running(repo)
        for _ in range(2):
            unproven = await lab.operate(stranded["id"],"alice",stranded_req,"turn")
            assert unproven == {"request_id":stranded_req,"status":"unknown","receipt":None}
        with pytest.raises(RevisionConflict):
            await lab.operate(stranded["id"],"alice",str(uuid4()),"turn")
        assert await releases.get(repo,old["id"])==old and await releases.get(repo,new["id"])==new
        print("LAB_RECEIPTS",json.dumps(receipts,sort_keys=True))
        await lab.close()
        (tmp_path/pin["revision_id"]).rename(tmp_path/"saved-old")
        (tmp_path/candidate["revision_id"]).rename(tmp_path/pin["revision_id"])
        lab = Lab(repo,tmp_path)
        with pytest.raises((store.Unavailable,RevisionConflict)):
            await lab.start(old["id"])
        with pytest.raises(RevisionConflict):
            await lab.start(new["id"])
    finally:
        await lab.close()
