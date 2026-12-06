"""异步批量写库：请求路径只入队，后台任务合并写入，失败不影响响应。"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .db import insert_calls

log = logging.getLogger("llm_lens.writer")


class RecordWriter:
    def __init__(
        self,
        db_path: str,
        batch_size: int = 100,
        flush_interval: float = 0.5,
        max_queue: int = 10000,
    ) -> None:
        self._db_path = db_path
        self._batch_size = max(batch_size, 1)
        self._flush_interval = max(flush_interval, 0.001)
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=max_queue)
        self._task: asyncio.Task[None] | None = None

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="llm-lens-writer")

    async def stop(self) -> None:
        task = self._task
        if task is None:
            return
        # 先把已入队的记录全部写完，再发送结束信号
        await self._queue.join()
        await self._queue.put(None)
        try:
            await asyncio.wait_for(task, timeout=10)
        except TimeoutError:
            log.warning("写库任务停止超时，强制取消")
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        except Exception as exc:  # noqa: BLE001 - 停止阶段只记录，不向上抛
            log.exception("写库任务异常退出: %s", exc)
        finally:
            self._task = None

    async def flush(self) -> None:
        """等待当前队列全部落库（测试与服务关停时使用）。"""
        await self._queue.join()

    def submit(self, record: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(record)
        except asyncio.QueueFull:
            log.warning("写入队列已满，丢弃记录 trace_id=%s", record.get("trace_id"))

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            if item is None:
                self._queue.task_done()
                return

            batch = [item]
            deadline = time.monotonic() + self._flush_interval
            finished = False
            while len(batch) < self._batch_size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    item = await asyncio.wait_for(self._queue.get(), timeout=remaining)
                except TimeoutError:
                    break
                if item is None:
                    finished = True
                    break
                batch.append(item)

            await self._write(batch)
            for _ in batch:
                self._queue.task_done()
            if finished:
                self._queue.task_done()
                return

    async def _write(self, batch: list[dict[str, Any]]) -> None:
        try:
            await asyncio.to_thread(insert_calls, self._db_path, batch)
        except Exception as exc:  # noqa: BLE001 - 写库失败只记日志
            log.exception("批量写入 %d 条记录失败: %s", len(batch), exc)
