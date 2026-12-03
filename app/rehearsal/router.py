import asyncio
import fcntl
import json
import sys
import tempfile
import time
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from app.core.release_identity import verified, build_identity
from app.db.agent_models import AgentRelease
from app.db.agent_repository import AgentNotFound, RevisionConflict
from app.rehearsal import store
from app.rehearsal.identity import RuntimeConfig


class Instance:
    def __init__(self, child, tmp, identity, iid):
        self.child, self.tmp, self.identity, self.id = child, tmp, identity, iid
        self.serial = asyncio.Lock()
        self.inflight = 0
        self.draining = False
        self.observed = int(time.time())

    async def exchange(self, packet):
        async with self.serial:
            try:
                async with asyncio.timeout(30):
                    return await exchange(self.child, packet)
            except BaseException:
                await self.stop()
                raise

    async def stop(self):
        if self.child.returncode is None:
            try:
                self.child.kill()
            except ProcessLookupError:
                pass
        await self.child.wait()
        self.tmp.cleanup()


async def exchange(child, packet):
    child.stdin.write(json.dumps(packet).encode()+b"\n")
    await child.stdin.drain()
    line = await child.stdout.readline()
    if not line:
        raise store.Unavailable()
    return json.loads(line)


class Lab:
    def __init__(self, repo, root):
        self.repo, self.root = repo, Path(root)
        self.instances, self.targets, self.busy = {}, {}, {}
        self.control = asyncio.Lock()
        self.lock = (self.root/"router.lock").open("a")
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    async def close(self):
        await asyncio.gather(*(item.stop() for item in self.instances.values()))
        self.lock.close()

    async def start(self, release):
        async with self.control:
            async with self.repo.sessions() as session:
                row = await session.get(AgentRelease, release)
                if row is None:
                    raise AgentNotFound()
                if row.status!="verified" or not verified(vars(row),row.evidence):
                    raise RevisionConflict()
                rev = await self.repo.get_revision(row.revision_id)
                if rev["digest"]!=row.digest or await asyncio.to_thread(build_identity)!=row.build:
                    raise RevisionConflict()
                snap = RuntimeConfig(revision_id=row.revision_id,config=rev["config"],digest=row.digest,build=row.build)
                volumes = set(await session.scalars(select(store.pins.c.volume).where(store.pins.c.revision_id==row.revision_id)))
            current = self.instances.get(snap.revision_id)
            if current and current.child.returncode is None:
                current.draining = False
                self.targets[release] = snap.revision_id
                return self.observation(current)
            if current:
                await current.stop()
            directory = self.root/str(UUID(snap.revision_id))
            new = not directory.exists()
            if new and volumes:
                raise RevisionConflict()
            directory.mkdir(exist_ok=True, mode=0o700)
            if directory.is_symlink() or any(p.is_symlink() for p in directory.iterdir()):
                raise RevisionConflict()
            tmp = tempfile.TemporaryDirectory(prefix="lab-interpreter-")
            child = await asyncio.create_subprocess_exec(sys.executable,"-I","-B",str(Path(__file__).with_name("worker.py")),
                    cwd=tmp.name, env={"HOME":tmp.name,"TMPDIR":tmp.name},stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
            try:
                async with asyncio.timeout(60):
                    hello = await exchange(child,dict(snapshot=snap.model_dump(),directory=str(directory),new=new))
                stamp = snap.model_dump(exclude={"config"})
                iid = str(UUID(hello["instance_id"]))
                volume = str(UUID(hello["volume"]))
                if any(hello[key]!=value for key,value in stamp.items()) or volumes-{volume}:
                    raise RevisionConflict()
                item = Instance(child,tmp,stamp|{"volume":volume},iid)
                self.instances[snap.revision_id] = item
                self.targets[release] = snap.revision_id
                return self.observation(item)
            except BaseException:
                if child.returncode is None:
                    child.kill()
                await child.wait()
                tmp.cleanup()
                raise

    @staticmethod
    def observation(item):
        return item.identity | dict(instance_id=item.id,observed_at=item.observed,connected=item.child.returncode is None,
                                    draining=item.draining,inflight=item.inflight)

    async def state(self):
        async with self.repo.sessions() as session:
            route = await store.current(session)
        return {"desired":route,"instances":[self.observation(item) for item in self.instances.values()],"serving_applied":False}

    def ready(self, release):
        item = self.instances.get(self.targets.get(release))
        if not item or item.child.returncode is not None or item.draining:
            raise store.Unavailable()
        return item.identity

    def pinned(self, pin):
        item = self.instances.get(pin["revision_id"])
        if not item or item.child.returncode is not None:
            raise store.Unavailable()
        if any(pin[key]!=value for key,value in item.identity.items()):
            raise RevisionConflict()
        return item

    async def switch(self, release, expected, actor):
        async with self.control:
            self.ready(release)
            item = self.instances[self.targets[release]]
            observation = await item.exchange({"observe":True})
            if observation != item.identity | {"instance_id":item.id}:
                raise RevisionConflict()
            item.observed = int(time.time())
            return await store.switch(self.repo,release,expected,actor,self.ready)

    async def drain(self, iid):
        async with self.control:
            state = await self.state()
            item = next((item for item in self.instances.values() if item.id==iid),None)
            if not item:
                raise AgentNotFound()
            async with self.repo.sessions() as session:
                desired = await session.get(AgentRelease,state["desired"]["release_id"])
                if desired and desired.revision_id==item.identity["revision_id"]:
                    raise RevisionConflict()
            item.draining = True
            return self.observation(item)

    async def operate(self, cid, owner, request, kind, interrupt=None):
        async with self.repo.sessions() as session:
            await store.owned(session,cid,owner)
        if cid in self.busy:
            if self.busy[cid] == (request,kind,interrupt):
                async with self.repo.sessions() as session:
                    saved = (await session.execute(select(store.ops).where(store.ops.c.conversation_id==cid,
                                store.ops.c.request_id==request))).mappings().first()
                    if saved and (saved["kind"],saved["interrupt_id"])==(kind,interrupt):
                        return {key:saved[key] for key in ("request_id","status","receipt")}
            raise RevisionConflict()
        self.busy[cid] = (request,kind,interrupt)
        try:
            pin, op, fresh = await store.begin(self.repo,cid,owner,request,kind,interrupt,self.pinned)
            if not fresh and op["status"]=="done":
                return {key:op[key] for key in ("request_id","status","receipt")}
            item = self.pinned(pin)
            item.inflight += 1
            try:
                reply = {}
                try:
                    reply = await item.exchange({"pin":pin,"op":op,"inspect":not fresh})
                    expected = item.identity | {"observer":item.id,"conversation_id":cid,"release_id":pin["release_id"],
                                                "request_id":request,"attempt":op["attempt"]}
                    valid = (all(reply.get(key)==value for key,value in expected.items())
                             and (not fresh or reply.get("instance_id")==item.id)
                             and str(UUID(reply["instance_id"]))==reply["instance_id"]
                             and str(UUID(reply["checkpoint"]))==reply["checkpoint"]
                             and ((kind=="resume" and reply["interrupt_id"] is None and reply["route"] in ("limit","continue"))
                                  or (kind=="turn" and bool(reply["interrupt_id"]) and reply["route"] is None)))
                    receipt = {key:reply[key] for key in (*expected,"instance_id","checkpoint","interrupt_id","route")} if valid else None
                except (store.Unavailable,OSError,ValueError,KeyError,TypeError):
                    receipt = None
                if receipt:
                    item.observed = int(time.time())
                result = await store.finish(self.repo,op,receipt)
                if not receipt and fresh and reply.get("error")=="checkpoint_conflict":
                    raise RevisionConflict()
                return result
            finally:
                item.inflight -= 1
        finally:
            self.busy.pop(cid,None)
