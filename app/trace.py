"""Agent trace log: every agent step is recorded so the UI can render an agent timeline."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class TraceEvent:
    agent: str
    action: str
    status: str = "running"  # running | ok | warn | error
    started: float = field(default_factory=time.time)
    ms: int | None = None
    detail: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


class Trace:
    def __init__(self) -> None:
        self.events: list[TraceEvent] = []
        self._lock = threading.Lock()
        self.t0 = time.time()

    def add(self, agent: str, action: str, **kw) -> TraceEvent:
        ev = TraceEvent(agent=agent, action=action, **kw)
        with self._lock:
            self.events.append(ev)
        return ev

    @contextmanager
    def step(self, agent: str, action: str):
        ev = self.add(agent, action)
        t = time.time()
        try:
            yield ev
            if ev.status == "running":
                ev.status = "ok"
        except Exception as e:  # recorded, then re-raised for the orchestrator
            ev.status = "error"
            ev.detail = (ev.detail + " | " if ev.detail else "") + f"{type(e).__name__}: {e}"[:300]
            raise
        finally:
            ev.ms = int((time.time() - t) * 1000)

    def to_list(self) -> list[dict]:
        with self._lock:
            out = []
            for e in self.events:
                d = asdict(e)
                d["t_offset_ms"] = int((e.started - self.t0) * 1000)
                out.append(d)
            return out
