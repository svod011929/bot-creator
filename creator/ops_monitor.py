"""Bounded, process-local operational telemetry. Never stores exception text or credentials."""
from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Iterator

# Thresholds are operational heuristics, not billing or retry policies.
JOBS = {
    "billing": ("Хостинг и автоочистка", 1800),
    "runtime": ("Очередь запуска и настроек", 300),
    "lavepay": ("Счета LavePay", 300),
    "payouts": ("Выплаты дочерних ботов", 300),
    "digishop": ("Счета магазинов", 300),
    "tgrass": ("TGrass: локальные начисления", 300),
    "piarflow": ("PiarFlow: локальные начисления", 300),
    "boostly": ("Boostly: опрос событий", 300),
}
PROVIDERS = ("tgrass", "piarflow", "mgram", "boostly")
LISTENERS = ("sponsor", "mgram", "boostly", "lavepay_webhook", "unsubscribe_webhook")


@dataclass
class _Job:
    registered: float | None = None
    task: asyncio.Task | None = None
    started: float | None = None
    finished: float | None = None
    succeeded: float | None = None
    outcome: str = "unknown"
    failures: int = 0
    busy: bool = False


@dataclass
class Cycle:
    failures: int = 0
    idle: bool = False

    def fail(self) -> None:
        self.failures += 1


@dataclass(frozen=True)
class JobView:
    key: str
    state: str
    last_age: int | None
    success_age: int | None
    failures: int


@dataclass(frozen=True)
class ProviderView:
    outcome: str
    age: int


_active: ContextVar[tuple[OpsMonitor, str, Cycle] | None] = ContextVar("ops_active", default=None)


class OpsMonitor:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.jobs = {key: _Job() for key in JOBS}
        self.listeners: set[str] = set()
        self._providers: dict[str, tuple[str, float]] = {}

    def launch(self, name: str, coro) -> asyncio.Task:
        job = self.jobs[name]
        if job.task is not None and not job.task.done():
            coro.close()
            raise RuntimeError("Operational job already started")
        task = asyncio.create_task(coro, name=f"creator:{name}")
        self.jobs[name] = _Job(registered=self.clock(), task=task)
        return task

    @contextmanager
    def cycle(self, name: str) -> Iterator[Cycle]:
        job = self.jobs[name]
        tick = Cycle()
        job.started = self.clock()
        job.busy = True
        token = _active.set((self, name, tick))
        try:
            yield tick
        except asyncio.CancelledError:
            # Shutdown is not a failed payment or a failed provider call.
            raise
        except BaseException:
            tick.fail()
            self._finish(job, tick)
            raise
        else:
            self._finish(job, tick)
        finally:
            job.busy = False
            _active.reset(token)

    def _finish(self, job: _Job, tick: Cycle) -> None:
        job.finished = self.clock()
        job.failures = tick.failures
        job.outcome = "error" if tick.failures else "idle" if tick.idle else "ok"
        if job.outcome == "ok":
            job.succeeded = job.finished

    def item_failed(self, name: str) -> None:
        """Only a failure inside the current cycle affects its outcome (not a manual request)."""
        current = _active.get()
        if current is not None and current[0] is self and current[1] == name:
            current[2].fail()

    def snapshot(self) -> tuple[JobView, ...]:
        stamp = self.clock()

        def age(value):
            return None if value is None else max(0, int(stamp - value))

        result = []
        for name, (_, limit) in JOBS.items():
            job = self.jobs[name]
            point = job.started if job.busy else job.finished
            if point is None:
                point = job.registered
            elapsed = age(point)
            if job.task is not None and job.task.done():
                state = "stopped"
            elif elapsed is None:
                state = "unknown"
            elif elapsed >= limit:
                state = "stale"
            elif job.busy:
                state = "busy"
            else:
                state = job.outcome
            result.append(JobView(name, state, age(job.finished), age(job.succeeded), job.failures))
        return tuple(result)

    def listener_started(self, name: str) -> None:
        if name not in LISTENERS:
            raise ValueError("Unknown listener")
        self.listeners.add(name)

    def provider_result(self, name: str, outcome: str) -> None:
        # Never retain arbitrary provider strings, HTTP body, token, endpoint or user ID.
        if name not in PROVIDERS or outcome not in {"ok", "error"}:
            raise ValueError("Unknown provider observation")
        self._providers[name] = (outcome, self.clock())

    def provider(self, name: str) -> ProviderView | None:
        item = self._providers.get(name)
        if item is None:
            return None
        return ProviderView(item[0], max(0, int(self.clock() - item[1])))
