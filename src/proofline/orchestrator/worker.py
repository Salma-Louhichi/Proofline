"""Worker: claims runs, keeps their lease alive, and handles cancel and shutdown.

- A run is driven only while its lease is renewed (every lease/3 seconds). If
  the worker dies, the lease expires and any worker resumes the run from its
  last persisted state.
- Cancel: the API sets ``cancel_requested``; the heartbeat notices, cancels the
  driving task (which kills in-flight MCP calls), removes leftover sandbox
  containers and records CANCELLED.
- Graceful shutdown (SIGTERM, ``docker compose restart``): the driving task is
  cancelled, the lease is released immediately, and the run resumes on the
  next worker without waiting for the lease to expire.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from proofline.orchestrator.states import TERMINAL, RunState

if TYPE_CHECKING:
    from proofline.orchestrator.engine import Engine
    from proofline.storage.repo import Repository

log = logging.getLogger(__name__)
Reaper = Callable[[str], Awaitable[int]]


def worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:4]}"


class Worker:
    def __init__(
        self,
        repo: Repository,
        engine: Engine,
        *,
        reaper: Reaper,
        owner: str | None = None,
        lease_s: float = 30.0,
        poll_s: float = 2.0,
        scheduler: Callable[[], Awaitable[object]] | None = None,
        schedule_every_s: float = 60.0,
    ) -> None:
        self.scheduler = scheduler
        self.schedule_every_s = schedule_every_s
        self._next_schedule = 0.0
        self.repo = repo
        self.engine = engine
        self.reaper = reaper
        self.owner = owner or worker_id()
        self.lease_s = lease_s
        self.poll_s = poll_s
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        self._stopping.set()

    async def run_forever(self) -> None:
        while not self._stopping.is_set():
            await self._schedule()
            run = await self.repo.claim(self.owner, self.lease_s)
            if run is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stopping.wait(), timeout=self.poll_s)
                continue
            await self.drive_claimed(run.id)

    async def _schedule(self) -> None:
        """Start scheduled runs, about once a minute; a failure never stops the worker."""
        now = time.monotonic()
        if self.scheduler is None or now < self._next_schedule:
            return
        self._next_schedule = now + self.schedule_every_s
        try:
            await self.scheduler()
        except Exception:
            log.exception("scheduler failed")

    async def run_once(self, run_id: str | None = None) -> str | None:
        """Claim and drive one run (a specific one if given). Used by the CLI and tests."""
        run = await self.repo.claim(self.owner, self.lease_s, run_id=run_id)
        if run is None:
            return None
        await self.drive_claimed(run.id)
        return run.id

    async def drive_claimed(self, run_id: str) -> None:
        task = asyncio.create_task(self.engine.drive(run_id))
        reason: str | None = None
        while not task.done():
            stopping = asyncio.create_task(self._stopping.wait())
            await asyncio.wait({task, stopping}, timeout=self.lease_s / 3,
                               return_when=asyncio.FIRST_COMPLETED)  # fmt: skip
            stopping.cancel()
            if task.done():
                break
            if self._stopping.is_set():
                reason = "shutdown"
            elif not await self.repo.renew(run_id, self.owner, self.lease_s):
                reason = "lease lost"
            elif (await self.repo.get_run(run_id)).cancel_requested:
                reason = "cancel"
            if reason:
                task.cancel()
                break
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if reason is None:
            return
        await self.reaper(run_id)
        if reason == "cancel":
            run = await self.repo.get_run(run_id)
            if RunState(run.state) not in TERMINAL:
                await self.repo.transition(run_id, RunState.CANCELLED, reason="cancel requested")
        elif reason == "shutdown":
            await self.repo.release(run_id, self.owner)
        # "lease lost": another worker owns the run now; do nothing.
