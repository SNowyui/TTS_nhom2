"""In-process Batch queue and Redis Streams transport for the SaaS worker."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Generic, TypeVar
from uuid import uuid4


T = TypeVar("T")
BATCH_STREAM = "queue:batch"
WORKER_GROUP = "vieneu-worker"


class QueueUnavailable(OSError):
    pass


class LocalBatchQueue(Generic[T]):
    """FIFO with removal of cancelled jobs. Access under the BatchManager lock."""

    def __init__(self):
        self._pending: OrderedDict[str, T] = OrderedDict()

    def enqueue(self, job_id: str, item: T) -> None:
        self._pending[job_id] = item

    def dequeue(self) -> tuple[str, T]:
        return self._pending.popitem(last=False)

    def discard(self, job_id: str) -> None:
        self._pending.pop(job_id, None)

    def clear(self) -> None:
        self._pending.clear()

    def __bool__(self) -> bool:
        return bool(self._pending)


@dataclass(frozen=True)
class BatchMessage:
    id: str
    job_id: str


class RedisBatchQueue:
    def __init__(self, url: str, *, stream: str = BATCH_STREAM):
        from redis import Redis
        from redis.exceptions import RedisError, ResponseError

        self._client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=3, socket_timeout=5)
        self._error = RedisError
        self._response_error = ResponseError
        self.stream = stream
        self.consumer = uuid4().hex
        self._cursor = "0-0"

    def prepare(self) -> None:
        try:
            self._client.xgroup_create(self.stream, WORKER_GROUP, id="0", mkstream=True)
        except self._response_error as exc:
            if "BUSYGROUP" not in str(exc):
                raise QueueUnavailable("Could not initialize batch queue") from None
        except self._error:
            raise QueueUnavailable("Could not initialize batch queue") from None

    def enqueue(self, job_id: str) -> None:
        try:
            self._client.xadd(self.stream, {"job_id": job_id})
        except self._error:
            raise QueueUnavailable("Batch queue unavailable") from None

    def dequeue(self, *, reclaim_after_ms: int, block_ms: int = 1000) -> BatchMessage | None:
        try:
            claimed = self._client.xautoclaim(
                self.stream, WORKER_GROUP, self.consumer, reclaim_after_ms, self._cursor, count=1,
            )
            self._cursor, messages = claimed[:2]
            if not messages:
                records = self._client.xreadgroup(
                    WORKER_GROUP, self.consumer, {self.stream: ">"}, count=1, block=block_ms,
                )
                messages = records[0][1] if records else []
        except self._error:
            raise QueueUnavailable("Batch queue unavailable") from None
        if not messages:
            return None
        message_id, fields = messages[0]
        return BatchMessage(message_id, fields.get("job_id", ""))

    def acknowledge(self, message: BatchMessage) -> None:
        try:
            with self._client.pipeline() as pipe:
                pipe.xack(self.stream, WORKER_GROUP, message.id)
                pipe.xdel(self.stream, message.id)
                pipe.execute()
        except self._error:
            raise QueueUnavailable("Could not acknowledge batch job") from None

    def close(self) -> None:
        self._client.close()
