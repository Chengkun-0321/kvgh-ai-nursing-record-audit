"""批次排隊：同時處理數不超過工作者人數、隊列不超過容量、全部處理完、單項出錯不影響其他。"""

import asyncio

import pytest

from app.services.audit.batch_queue import (
    PutTicket,
    QueueTally,
    TicketOutcome,
    TicketQueue,
    new_ticket_queue,
    run_ticket_queue,
)

WORKER_COUNT = 3
TICKET_COUNT = 100


class _Probe:
    """記錄處理中的件數與隊列長度的最大值。"""

    def __init__(self, queue: "asyncio.Queue[int | None]") -> None:
        self.queue = queue
        self.in_progress = 0
        self.max_in_progress = 0
        self.max_queue_size = 0
        self.handled: list[int] = []

    async def produce(self, put: PutTicket[int]) -> None:
        for ticket in range(TICKET_COUNT):
            await put(ticket)
            self.max_queue_size = max(self.max_queue_size, self.queue.qsize())

    async def handle(self, ticket: int) -> TicketOutcome:
        self.in_progress += 1
        self.max_in_progress = max(self.max_in_progress, self.in_progress)
        self.max_queue_size = max(self.max_queue_size, self.queue.qsize())
        try:
            await asyncio.sleep(0.001 * (ticket % 3))
            if ticket == 42:
                raise RuntimeError("模擬單項失敗")
            self.handled.append(ticket)
            return TicketOutcome.SUCCEEDED
        finally:
            self.in_progress -= 1


async def test_all_tickets_handled_within_worker_and_queue_limits() -> None:
    queue: asyncio.Queue[int | None] = new_ticket_queue(WORKER_COUNT)
    probe = _Probe(queue)
    tally = QueueTally()

    await run_ticket_queue(TicketQueue(probe.produce, probe.handle, WORKER_COUNT), tally, queue)

    assert queue.maxsize == WORKER_COUNT * 2
    assert probe.max_in_progress == WORKER_COUNT
    assert probe.max_queue_size <= WORKER_COUNT * 2
    assert sorted(probe.handled) == [ticket for ticket in range(TICKET_COUNT) if ticket != 42]
    assert (tally.succeeded, tally.failed, tally.skipped) == (TICKET_COUNT - 1, 1, 0)


async def test_producer_error_stops_workers_and_propagates() -> None:
    async def produce(put: PutTicket[int]) -> None:
        await put(1)
        raise RuntimeError("排號失敗")

    async def handle(_ticket: int) -> TicketOutcome:
        await asyncio.sleep(10)
        return TicketOutcome.SUCCEEDED

    with pytest.raises(RuntimeError):
        await asyncio.wait_for(
            run_ticket_queue(TicketQueue(produce, handle, WORKER_COUNT), QueueTally()), timeout=1
        )


async def test_skipped_ticket_is_not_failure() -> None:
    async def produce(put: PutTicket[str]) -> None:
        await put("a")

    async def handle(_ticket: str) -> TicketOutcome:
        return TicketOutcome.SKIPPED

    tally = QueueTally()
    await run_ticket_queue(TicketQueue(produce, handle, WORKER_COUNT), tally)

    assert (tally.succeeded, tally.failed, tally.skipped) == (0, 0, 1)


async def test_cancel_after_all_tickets_issued_stops_every_worker() -> None:
    started = asyncio.Event()

    # 工作者各卡住 1 張、隊列塞滿 2 倍，號碼牌全部發完後，結束信號會卡在 put
    async def produce(put: PutTicket[int]) -> None:
        for ticket in range(WORKER_COUNT * 3):
            await put(ticket)

    async def handle(_ticket: int) -> TicketOutcome:
        started.set()
        await asyncio.sleep(10)
        return TicketOutcome.SUCCEEDED

    before = asyncio.all_tasks()
    job = asyncio.create_task(
        run_ticket_queue(TicketQueue(produce, handle, WORKER_COUNT), QueueTally())
    )
    await started.wait()
    await asyncio.sleep(0.05)  # 讓排號者發完、停在送結束信號
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job

    leftover = [task for task in asyncio.all_tasks() - before if not task.done()]
    assert leftover == []
