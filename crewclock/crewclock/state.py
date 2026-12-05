from __future__ import annotations

import datetime as dt
from collections import deque
from dataclasses import dataclass, field

from .config import Rules

ARRIVAL = "ARRIVAL"
WORK_START = "WORK_START"
BREAK_START = "BREAK_START"
BREAK_END = "BREAK_END"
WORK_END = "WORK_END"
RETURN = "RETURN"
SINGLETON_KINDS = (ARRIVAL, WORK_START)


@dataclass(frozen=True)
class Sample:
    ts: dt.datetime
    zone_counts: dict[str, int]
    work: int
    muster: int
    rest: int
    total: int
    motion_px_s: float
    work_occupied: bool
    muster_occupied: bool
    rest_occupied: bool

    @property
    def onsite(self) -> int:
        return max(self.work, self.muster)

    @property
    def onsite_occupied(self) -> bool:
        return self.work_occupied or self.muster_occupied


@dataclass(frozen=True)
class Event:
    kind: str
    ts: dt.datetime
    camera: str
    meta: dict = field(default_factory=dict)


class MotionTracker:
    REFERENCE_BOX_H = 200.0

    def __init__(self, max_age_s: float = 10.0) -> None:
        self.max_age_s = max_age_s
        self._last: dict[int, tuple[dt.datetime, float, float]] = {}

    def update(
        self, ts: dt.datetime, tracks: list[tuple[int | None, float, float, float]]
    ) -> float:
        speeds: list[float] = []
        seen: set[int] = set()
        for tid, cx, cy, box_h in tracks:
            if tid is None:
                continue
            seen.add(tid)
            prev = self._last.get(tid)
            self._last[tid] = (ts, cx, cy)
            if prev is None:
                continue
            elapsed = (ts - prev[0]).total_seconds()
            if elapsed <= 0 or elapsed > self.max_age_s:
                continue
            dist = ((cx - prev[1]) ** 2 + (cy - prev[2]) ** 2) ** 0.5
            if box_h > 0:
                dist *= self.REFERENCE_BOX_H / box_h
            speeds.append(dist / elapsed)
        for tid in list(self._last):
            if tid not in seen and (ts - self._last[tid][0]).total_seconds() > self.max_age_s:
                del self._last[tid]
        return max(speeds) if speeds else 0.0


def _sustained(
    window: deque[tuple[dt.datetime, bool]], hold_s: float, ratio: float
) -> tuple[bool, dt.datetime | None]:
    if not window:
        return False, None
    span = (window[-1][0] - window[0][0]).total_seconds()
    if span + 1e-9 < hold_s:
        return False, None
    hits = [ts for ts, ok in window if ok]
    if not hits:
        return False, None
    if len(hits) / len(window) + 1e-9 < ratio:
        return False, None
    return True, hits[0]


def build_segments(
    points: list[tuple[dt.datetime, bool]], gap_s: float, sample_interval_s: float
) -> list[tuple[dt.datetime, dt.datetime]]:
    segments: list[list[dt.datetime]] = []
    for ts, occupied in points:
        if not occupied:
            continue
        if segments and (ts - segments[-1][1]).total_seconds() <= gap_s:
            segments[-1][1] = ts
        else:
            segments.append([ts, ts])
    out: list[tuple[dt.datetime, dt.datetime]] = []
    for start, end in segments:
        if end == start:
            end = start + dt.timedelta(seconds=sample_interval_s)
        out.append((start, end))
    return out


class CameraDay:
    def __init__(
        self,
        day: dt.date,
        camera: str,
        rules: Rules,
        scheduled_start: dt.datetime | None = None,
    ) -> None:
        self.day = day
        self.camera = camera
        self.rules = rules
        self.scheduled_start = scheduled_start
        self.arrival_ts: dt.datetime | None = None
        self.ready_ts: dt.datetime | None = None
        self.last_onsite_ts: dt.datetime | None = None
        self.end_ts: dt.datetime | None = None
        self.peak_people = 0
        self.break_open = False
        self.ended = False
        self.samples_seen = 0
        self._arrival_window: deque[tuple[dt.datetime, bool]] = deque()
        self._ready_window: deque[tuple[dt.datetime, bool]] = deque()
        self._activity_window: deque[tuple[dt.datetime, bool]] = deque()

    def mark_known(self, kind: str, ts: dt.datetime) -> None:
        if kind == ARRIVAL and self.arrival_ts is None:
            self.arrival_ts = ts
        elif kind == WORK_START and self.ready_ts is None:
            self.ready_ts = ts

    def _trim(self, window: deque[tuple[dt.datetime, bool]], ts: dt.datetime, hold_s: float) -> None:
        keep = hold_s + 2 * self.rules.sample_interval_s
        while len(window) > 1 and (ts - window[0][0]).total_seconds() > keep:
            window.popleft()

    def update(self, sample: Sample) -> list[Event]:
        events: list[Event] = []
        r = self.rules
        ts = sample.ts
        self.samples_seen += 1
        self.peak_people = max(self.peak_people, sample.onsite)

        self._arrival_window.append((ts, sample.onsite_occupied or sample.rest_occupied))
        self._trim(self._arrival_window, ts, r.arrival_hold_s)
        self._ready_window.append((ts, sample.work_occupied))
        self._trim(self._ready_window, ts, r.start_hold_s)
        self._activity_window.append((ts, sample.motion_px_s >= r.activity_px_per_s))
        self._trim(self._activity_window, ts, r.start_hold_s)

        if self.arrival_ts is None:
            ok, first = _sustained(self._arrival_window, r.arrival_hold_s, 0.5)
            if ok and first is not None:
                self.arrival_ts = first
                events.append(Event(ARRIVAL, first, self.camera, {"people": sample.onsite}))

        if sample.onsite_occupied:
            if self.ended:
                self.ended = False
                self.break_open = False
                events.append(Event(RETURN, ts, self.camera, {"people": sample.onsite}))
            elif self.break_open:
                self.break_open = False
                events.append(Event(BREAK_END, ts, self.camera, {"people": sample.onsite}))
            self.last_onsite_ts = ts
        elif self.last_onsite_ts is not None:
            gap = (ts - self.last_onsite_ts).total_seconds()
            if gap > r.end_gap_s and not self.ended:
                self.ended = True
                self.break_open = False
                self.end_ts = self.last_onsite_ts
                events.append(
                    Event(WORK_END, self.last_onsite_ts, self.camera, {"gap_s": round(gap)})
                )
            elif gap > r.break_gap_s and not self.break_open and not self.ended:
                self.break_open = True
                events.append(
                    Event(BREAK_START, self.last_onsite_ts, self.camera, {"gap_s": round(gap)})
                )

        if self.ready_ts is None:
            ok, first = _sustained(self._ready_window, r.start_hold_s, r.presence_ratio)
            if ok and first is not None:
                active = True
                if r.require_activity:
                    moved = [t for t, m in self._activity_window if m and t >= first]
                    total = [t for t, _ in self._activity_window if t >= first]
                    active = bool(total) and (len(moved) / len(total)) + 1e-9 >= r.activity_ratio
                    if active:
                        first = max(
                            first, moved[0] - dt.timedelta(seconds=r.sample_interval_s)
                        )
                if active:
                    self.ready_ts = first
                    meta = {"people": sample.onsite, "hold_s": r.start_hold_s}
                    if self.scheduled_start is not None:
                        meta["late_minutes"] = round(
                            (first - self.scheduled_start).total_seconds() / 60.0, 1
                        )
                    events.append(Event(WORK_START, first, self.camera, meta))
        return events

    def finalize(self, now: dt.datetime) -> list[Event]:
        if self.ended or self.last_onsite_ts is None:
            return []
        self.ended = True
        self.end_ts = self.last_onsite_ts
        return [
            Event(
                WORK_END,
                self.last_onsite_ts,
                self.camera,
                {"reason": "finalize", "at": now.isoformat(timespec="seconds")},
            )
        ]

    def status(self) -> dict:
        return {
            "day": self.day.isoformat(),
            "camera": self.camera,
            "arrival": self.arrival_ts.isoformat(timespec="seconds") if self.arrival_ts else None,
            "work_start": self.ready_ts.isoformat(timespec="seconds") if self.ready_ts else None,
            "last_seen": self.last_onsite_ts.isoformat(timespec="seconds")
            if self.last_onsite_ts
            else None,
            "on_break": self.break_open,
            "ended": self.ended,
            "peak_people": self.peak_people,
            "samples": self.samples_seen,
            "scheduled_start": self.scheduled_start.isoformat(timespec="seconds")
            if self.scheduled_start
            else None,
        }
