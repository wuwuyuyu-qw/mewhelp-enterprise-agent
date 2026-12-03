# 来源：公众号@小林coding
# 后端八股网站：xiaolincoding.com
# Agent网站：xiaolinnote.com
# 简历模版：jianli.xiaolinnote.com
import asyncio
import functools
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from grpc import RpcError, StatusCode
from pymilvus import (
    AnnSearchRequest, DataType, Function, FunctionType, MilvusClient, RRFRanker,
)
from pymilvus.client.types import Status
from pymilvus.exceptions import ConnectError, ConnectionNotExistException, MilvusException, MilvusUnavailableException

from app.config import settings
from app.core.execution import remaining_seconds
from app.core.retrieval_errors import RetrievalFailure, VectorUnavailable
from app.core.vector_contract import DENSE_DIMENSION

logger = logging.getLogger(__name__)
COLLECTION = "knowledge"
DIM = DENSE_DIMENSION

# 专用单线程执行器:同步 pymilvus(gRPC)客户端在多线程间共享会间歇静默返回空
# (async server 用 uvloop + 默认多线程 to_thread 时实测复现)。把所有 Milvus 调用
# 固定到这一个线程(客户端亦在此线程惰性创建),即单线程独占,间歇空返回根治。
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="milvus")


async def acall(fn, *args, **kwargs):
    """在专用单线程上执行同步 pymilvus 调用(供 async 在线路径用)。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_EXECUTOR, functools.partial(fn, *args, **kwargs))

_CLIENT: MilvusClient | None = None
_ensured: set[str] = set()
_reconnect_after = 0.0
_CONNECT_TIMEOUT = 2.0
_RPC_TIMEOUT = 5.0
_READ_BUDGET = 12.0
_OUTAGE_COOLDOWN = 1.0
_CHANNEL_NOT_AVAILABLE = 503  # Milvus 2.6 query-node status during channel recovery.

_OUTPUT = ["question", "answer", "section_path", "content_type", "category"]


def get_client(uri: str | None = None, *, timeout: float | None = None) -> MilvusClient:
    """默认返回进程内单例(连 Standalone);传 uri(测试)返回独立客户端。"""
    global _CLIENT
    if uri is not None:
        return MilvusClient(uri=uri)
    if _CLIENT is None:
        _CLIENT = MilvusClient(uri=settings.milvus_uri, dedicated=True, timeout=timeout)
    return _CLIENT


def _discard_client() -> None:
    global _CLIENT
    client, _CLIENT = _CLIENT, None
    _ensured.clear()
    if client is not None:
        try:
            client.close()
        except Exception:
            logger.warning("Could not close discarded Milvus client", exc_info=True)


async def close_client() -> None:
    def close():
        global _reconnect_after
        _discard_client()
        _reconnect_after = 0.0

    await acall(close)


def _rpc_code(exc):
    if isinstance(exc, RpcError):
        return exc.code()
    if isinstance(exc, MilvusException):
        return exc.code
    return None


def _connection_lost(exc) -> bool:
    return (
        _rpc_code(exc) in (Status.CONNECT_FAILED, StatusCode.UNAVAILABLE)
        or isinstance(exc, (ConnectError, ConnectionNotExistException, MilvusUnavailableException))
        or (isinstance(exc, (ValueError, MilvusException)) and "rpc on closed channel" in str(exc).lower())
    )


def _time_left(deadline: float, cap: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("Milvus read deadline exceeded")
    return min(left, cap)


def _read_cached(read, args, kwargs, deadline):
    # All default online reads, writes and close operations share this executor.
    global _reconnect_after
    for attempt in range(2):
        connect_timeout = _time_left(deadline, _CONNECT_TIMEOUT)
        if time.monotonic() < _reconnect_after:
            raise VectorUnavailable(VectorUnavailable.message)
        client = None
        try:
            client = get_client(timeout=connect_timeout)
            timeout = _time_left(deadline, _RPC_TIMEOUT)
            return read(client, *args, **kwargs, timeout=timeout, retry_on_rate_limit=False)
        except TimeoutError:
            raise
        except Exception as exc:
            if (_rpc_code(exc) == StatusCode.DEADLINE_EXCEEDED
                    or (isinstance(exc, MilvusException) and exc.code == _CHANNEL_NOT_AVAILABLE
                        and "channel not available" in exc.message.lower())):
                raise VectorUnavailable(VectorUnavailable.message) from exc
            if not _connection_lost(exc):
                raise RetrievalFailure(RetrievalFailure.message) from exc
            _discard_client()
            if client is None or attempt == 1:
                _reconnect_after = time.monotonic() + _OUTAGE_COOLDOWN
                raise VectorUnavailable(VectorUnavailable.message) from exc
            logger.info("Reopening cached Milvus client after %s", type(exc).__name__)


async def aread(read, *args, client=None, **kwargs):
    """Run a read-only SDK operation, allowing one replay after a lost connection."""
    if client is not None:
        return await acall(read, client, *args, **kwargs)
    remaining = remaining_seconds()
    budget = min(_READ_BUDGET, remaining) if remaining is not None else _READ_BUDGET
    deadline = time.monotonic() + budget
    try:
        async with asyncio.timeout(budget):
            return await acall(_read_cached, read, args, kwargs, deadline)
    except TimeoutError as exc:
        if remaining is not None and remaining <= _READ_BUDGET:
            raise
        raise VectorUnavailable(VectorUnavailable.message) from exc


def ensure_collection(client: MilvusClient, collection: str = COLLECTION) -> None:
    """幂等建集合:dense(COSINE) + text(chinese analyzer) + sparse(BM25 Function) + 标量字段。
    单例默认集合只实际执行一次;不同集合名(测试临时库)各自 ensure。"""
    if client is _CLIENT and collection in _ensured:
        return
    if client.has_collection(collection):
        client.load_collection(collection)
    else:
        schema = client.create_schema(auto_id=False)
        schema.add_field("id", DataType.INT64, is_primary=True)
        schema.add_field("dense", DataType.FLOAT_VECTOR, dim=DIM)
        # text = category+questions+answer 拼接,恒长于 answer(8192);放宽到 16384 防长块 upsert 溢出
        schema.add_field("text", DataType.VARCHAR, max_length=16384,
                         enable_analyzer=True, analyzer_params={"type": "chinese"})
        schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
        schema.add_field("question", DataType.VARCHAR, max_length=2048)
        schema.add_field("answer", DataType.VARCHAR, max_length=8192)
        schema.add_field("section_path", DataType.VARCHAR, max_length=512)
        schema.add_field("content_type", DataType.VARCHAR, max_length=32)
        schema.add_field("category", DataType.VARCHAR, max_length=255)
        schema.add_function(Function(
            name="text_bm25", input_field_names=["text"],
            output_field_names=["sparse"], function_type=FunctionType.BM25,
        ))
        index_params = client.prepare_index_params()
        index_params.add_index(field_name="dense", index_type="AUTOINDEX", metric_type="COSINE")
        index_params.add_index(field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25")
        client.create_collection(collection, schema=schema, index_params=index_params)
        client.load_collection(collection)
    if client is _CLIENT:
        _ensured.add(collection)


def upsert_vectors(client: MilvusClient, rows: list[dict], collection: str = COLLECTION) -> None:
    if rows:
        client.upsert(collection, rows)


def flush(client: MilvusClient, collection: str = COLLECTION) -> None:
    """刷盘:新 upsert 的数据须 flush 后才可被 BM25/检索命中(Task 1 实证)。"""
    client.flush(collection)


def _cat_expr(category: str | None) -> str:
    return f'category == "{category}"' if category else ""


def _hit(h: dict) -> dict:
    e = h["entity"]
    return {"id": h["id"], "score": float(h["distance"]),
            "question": e["question"], "answer": e["answer"],
            "section_path": e["section_path"], "content_type": e["content_type"],
            "category": e["category"]}


def dense_search(client, vector, top_k, category=None, collection=COLLECTION, **rpc_options) -> list[dict]:
    res = client.search(collection, data=[vector], anns_field="dense", limit=top_k,
                        output_fields=_OUTPUT, search_params={"metric_type": "COSINE"},
                        filter=_cat_expr(category), **rpc_options)
    # Standalone COSINE 的 distance 即相似度(越大越相似),与 Lite 的「1-相似度」不同
    return [_hit(h) for h in res[0]]


def bm25_search(client, text, top_k, category=None, collection=COLLECTION, **rpc_options) -> list[dict]:
    res = client.search(collection, data=[text], anns_field="sparse", limit=top_k,
                        output_fields=_OUTPUT, search_params={"metric_type": "BM25"},
                        filter=_cat_expr(category), **rpc_options)
    return [_hit(h) for h in res[0]]


def hybrid_search(client, vector, text, top_k, recall=50, category=None, collection=COLLECTION, **rpc_options) -> list[dict]:
    expr = _cat_expr(category)
    dense_req = AnnSearchRequest(data=[vector], anns_field="dense",
                                 param={"metric_type": "COSINE"}, limit=recall, expr=expr)
    sparse_req = AnnSearchRequest(data=[text], anns_field="sparse",
                                  param={"metric_type": "BM25"}, limit=recall, expr=expr)
    res = client.hybrid_search(collection, reqs=[dense_req, sparse_req], ranker=RRFRanker(),
                               limit=top_k, output_fields=_OUTPUT, **rpc_options)
    return [_hit(h) for h in res[0]]


def count(client, collection: str = COLLECTION) -> int:
    return client.query(collection, filter="id >= 0", output_fields=["count(*)"])[0]["count(*)"]


def drop(client, collection: str) -> None:
    if client.has_collection(collection):
        client.drop_collection(collection)
