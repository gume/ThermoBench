"""Timestamped event log and command log.

The simulator keeps two bounded, in-memory rings:

* **events** — what happened: a scenario was loaded or switched, the simulation was
  started/stopped/stepped, a control changed, the outdoor temperature was wired in,
  a command was rejected, the scenario file was re-read.
* **commands** — one entry per *attempted* control or parameter write, with the
  previous value, the value that was asked for, whether it was accepted, where it
  came from (`rest`, `mqtt`, `scenario`, `dashboard`) and how long a momentary
  control was held.

Every entry carries both clocks — ``sim_time`` (seconds of simulated time) and
``wall`` (unix time, plus an ISO-8601 string) — so a log line can be lined up with
a chart and with the container's own logs.

Both rings are fixed size. This is a diagnostic stream, not storage: the point is
to answer "what did I send, when, and what did it do?" without keeping a database.
``/api/history`` serves the events and ``/api/commands`` the writes; the recorded
time series of sensor values lives at ``/api/series``.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

DEFAULT_MAX_EVENTS = 1000
DEFAULT_MAX_COMMANDS = 1000


def _iso(wall: float) -> str:
    return (datetime.fromtimestamp(wall, timezone.utc)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


class EventLog:
    """Two bounded rings of timestamped entries, safe to write from any thread."""

    def __init__(self, max_events: int = DEFAULT_MAX_EVENTS,
                 max_commands: int = DEFAULT_MAX_COMMANDS):
        self._lock = threading.RLock()
        self._events: deque = deque(maxlen=max(1, int(max_events)))
        self._commands: deque = deque(maxlen=max(1, int(max_commands)))
        self._seq = 0

    # ---- writing ---------------------------------------------------------------
    def _stamp(self, sim_time: Optional[float]) -> Dict[str, Any]:
        self._seq += 1
        wall = time.time()
        return {"seq": self._seq,
                "wall": round(wall, 3),
                "time": _iso(wall),
                "sim_time": None if sim_time is None else round(float(sim_time), 3)}

    def record(self, kind: str, message: str, *, sim_time: Optional[float] = None,
               source: str = "system", detail: Optional[dict] = None) -> dict:
        """Append one event and return it."""
        with self._lock:
            entry = self._stamp(sim_time)
            entry.update({"kind": str(kind), "source": str(source), "message": str(message)})
            if detail:
                entry["detail"] = detail
            self._events.append(entry)
            return entry

    def command(self, component: str, name: str, value: Any, *, what: str = "control",
                previous: Any = None, ok: bool = True, error: Any = None,
                source: str = "rest", sim_time: Optional[float] = None,
                duration: Optional[float] = None) -> dict:
        """Append one attempted write, and an event describing its outcome."""
        with self._lock:
            entry = self._stamp(sim_time)
            entry.update({"what": str(what), "component": str(component), "target": str(name),
                          "value": value, "previous": previous, "ok": bool(ok),
                          "source": str(source)})
            if error is not None:
                entry["error"] = str(error)
            if duration is not None:
                entry["duration_s"] = float(duration)
            self._commands.append(entry)

        where = f"{component}.{name}"
        if ok:
            message = f"{where} = {_fmt(value)}"
            if previous is not None and previous != value:
                message += f" (was {_fmt(previous)})"
            if duration is not None:
                message += f" for {float(duration):g}s"
            kind = f"{what}.set"
        else:
            message = f"{where} = {_fmt(value)} rejected: {error}"
            kind = f"{what}.rejected"
        self.record(kind, message, sim_time=sim_time, source=source,
                    detail={"component": str(component), "target": str(name),
                            "value": value, "previous": previous})
        return entry

    # ---- reading ---------------------------------------------------------------
    def events(self, since: Optional[int] = None, kind: Optional[str] = None,
               limit: Optional[int] = None) -> List[dict]:
        return _select(self._events, since=since, key="kind", match=kind, limit=limit)

    def commands(self, since: Optional[int] = None, component: Optional[str] = None,
                 limit: Optional[int] = None) -> List[dict]:
        return _select(self._commands, since=since, key="component", match=component,
                       limit=limit)

    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    def counts(self) -> dict:
        with self._lock:
            return {"events": len(self._events), "commands": len(self._commands),
                    "seq": self._seq}


def _fmt(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _select(ring: Iterable[dict], *, since: Optional[int], key: str,
            match: Optional[str], limit: Optional[int]) -> List[dict]:
    out = [e for e in list(ring)
           if (since is None or int(e.get("seq", 0)) > int(since))
           and (match is None or str(e.get(key)) == str(match))]
    if limit is not None and int(limit) >= 0:
        out = out[-int(limit):] if int(limit) else []
    return out
