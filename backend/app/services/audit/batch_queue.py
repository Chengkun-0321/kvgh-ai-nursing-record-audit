"""批次稽核的排隊方式：1 個排號者、固定人數的工作者、容量有限的號碼牌隊列。

排號者逐項放入號碼牌，隊列滿了就等；工作者取一張處理完再取下一張。任何時刻最多只有
「工作者人數」件在處理，隊列最多「工作者人數 × 2」張，總量多寡只影響總時間，不影響記憶體與連線數。
只用 Python 內建的 `asyncio.Queue`。
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

logger = logging.getLogger(__name__)

# 隊列容量＝工作者人數 × 此倍數；只是緩衝，讓工作者做完一件馬上有下一件
QUEUE_SIZE_PER_WORKER: Final = 2


class TicketOutcome(StrEnum):
    """一張號碼牌的處理結果。"""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"  # 例如同一項正在稽核中，不算失敗


@dataclass
class QueueTally:
    """處理結果的累計；排號者也可直接記失敗（例如病患資料無法讀取）。"""

    succeeded: int = 0
    failed: int = 0
    skipped: int = 0

    def record(self, outcome: TicketOutcome) -> None:
        """記一張號碼牌的結果。"""
        if outcome == TicketOutcome.SUCCEEDED:
            self.succeeded += 1
        elif outcome == TicketOutcome.FAILED:
            self.failed += 1
        else:
            self.skipped += 1


type PutTicket[T] = Callable[[T], Awaitable[None]]
type Produce[T] = Callable[[PutTicket[T]], Awaitable[None]]
type Handle[T] = Callable[[T], Awaitable[TicketOutcome]]


@dataclass(frozen=True)
class TicketQueue[T]:
    """一次排隊處理：排號者、處理一張號碼牌的方式、工作者人數。"""

    produce: Produce[T]
    handle: Handle[T]
    worker_count: int


def new_ticket_queue[T](worker_count: int) -> "asyncio.Queue[T | None]":
    """建立號碼牌隊列；`None` 為「已發完」的結束信號。"""
    return asyncio.Queue(maxsize=worker_count * QUEUE_SIZE_PER_WORKER)


async def run_ticket_queue[T](
    job: TicketQueue[T], tally: QueueTally, queue: "asyncio.Queue[T | None] | None" = None
) -> None:
    """執行到號碼牌發完、隊列清空為止，結果累計在 `tally`。

    排號者出錯或整個工作被取消時，立即停止所有工作者並向上拋出；單張號碼牌出錯只記失敗。
    `queue` 只供測試觀察隊列長度，正式呼叫不傳。
    """
    ticket_queue: asyncio.Queue[T | None] = (
        queue if queue is not None else new_ticket_queue(job.worker_count)
    )
    workers = [
        asyncio.create_task(_work(ticket_queue, job.handle, tally)) for _ in range(job.worker_count)
    ]
    try:
        await job.produce(ticket_queue.put)
        for _ in workers:
            await ticket_queue.put(None)
        await asyncio.gather(*workers)
    finally:
        # 排號者出錯、或任一階段被取消時，確保工作者全部停止，不留在背景
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


async def _work[T](queue: "asyncio.Queue[T | None]", handle: Handle[T], tally: QueueTally) -> None:
    while (ticket := await queue.get()) is not None:
        try:
            outcome = await handle(ticket)
        except Exception as error:
            logger.error(
                "error",
                extra={"event": "error", "fields": {"where": "batch_queue.work"}},
                exc_info=error,
            )
            outcome = TicketOutcome.FAILED
        tally.record(outcome)
