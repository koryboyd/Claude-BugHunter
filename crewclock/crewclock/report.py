from __future__ import annotations

import csv
import datetime as dt
import html
import io
import json
from dataclasses import asdict, dataclass, field

from .config import Rules, Schedule
from .state import (
    BREAK_END,
    BREAK_START,
    CameraDay,
    Sample,
    build_segments,
)
from .store import HEARTBEAT, PRESENCE, Store

HEARTBEAT_GRACE = 3.0


@dataclass
class Span:
    start: dt.datetime
    end: dt.datetime

    @property
    def minutes(self) -> float:
        return max(0.0, (self.end - self.start).total_seconds() / 60.0)


@dataclass
class CameraDaySummary:
    day: dt.date
    camera: str
    scheduled_start: dt.datetime | None = None
    arrival: dt.datetime | None = None
    work_start: dt.datetime | None = None
    first_seen: dt.datetime | None = None
    last_seen: dt.datetime | None = None
    segments: list[Span] = field(default_factory=list)
    breaks: list[Span] = field(default_factory=list)
    peak_people: int = 0
    samples: int = 0
    monitored_minutes: float = 0.0
    offline_minutes: float = 0.0

    @property
    def late_minutes(self) -> float | None:
        if self.work_start is None or self.scheduled_start is None:
            return None
        return round((self.work_start - self.scheduled_start).total_seconds() / 60.0, 1)

    @property
    def arrival_late_minutes(self) -> float | None:
        if self.arrival is None or self.scheduled_start is None:
            return None
        return round((self.arrival - self.scheduled_start).total_seconds() / 60.0, 1)

    @property
    def worked_minutes(self) -> float:
        return round(sum(s.minutes for s in self.segments), 1)

    @property
    def onsite_minutes(self) -> float:
        if not self.segments:
            return 0.0
        return round(
            (self.segments[-1].end - self.segments[0].start).total_seconds() / 60.0, 1
        )

    @property
    def break_minutes(self) -> float:
        return round(sum(b.minutes for b in self.breaks), 1)

    @property
    def end(self) -> dt.datetime | None:
        return self.segments[-1].end if self.segments else None

    def as_dict(self) -> dict:
        def fmt(value: dt.datetime | None) -> str | None:
            return value.isoformat(timespec="seconds") if value else None

        return {
            "day": self.day.isoformat(),
            "camera": self.camera,
            "scheduled_start": fmt(self.scheduled_start),
            "arrival": fmt(self.arrival),
            "work_start": fmt(self.work_start),
            "late_minutes": self.late_minutes,
            "end": fmt(self.end),
            "worked_minutes": self.worked_minutes,
            "onsite_minutes": self.onsite_minutes,
            "break_minutes": self.break_minutes,
            "breaks": [{"start": fmt(b.start), "end": fmt(b.end)} for b in self.breaks],
            "segments": [{"start": fmt(s.start), "end": fmt(s.end)} for s in self.segments],
            "peak_people": self.peak_people,
            "samples": self.samples,
            "monitored_minutes": round(self.monitored_minutes, 1),
            "offline_minutes": round(self.offline_minutes, 1),
        }


def _as_sample(row, rules: Rules) -> Sample:
    ts = dt.datetime.fromisoformat(row["ts"])
    if row["kind"] == HEARTBEAT:
        return _empty_sample(ts)
    work, muster, rest = int(row["work"]), int(row["muster"]), int(row["rest"])
    return Sample(
        ts=ts,
        zone_counts={},
        work=work,
        muster=muster,
        rest=rest,
        total=int(row["total"]),
        motion_px_s=float(row["motion"]),
        work_occupied=work > 0,
        muster_occupied=muster > 0,
        rest_occupied=rest > 0,
    )


def _empty_sample(ts: dt.datetime) -> Sample:
    return Sample(
        ts=ts,
        zone_counts={},
        work=0,
        muster=0,
        rest=0,
        total=0,
        motion_px_s=0.0,
        work_occupied=False,
        muster_occupied=False,
        rest_occupied=False,
    )


def _fill_gap(
    previous: dt.datetime, current: dt.datetime, interval_s: float, max_points: int = 2000
) -> list[Sample]:
    gap = (current - previous).total_seconds()
    if gap <= interval_s * 1.5:
        return []
    step = max(interval_s, gap / max_points)
    out: list[Sample] = []
    ts = previous + dt.timedelta(seconds=step)
    while ts < current - dt.timedelta(seconds=interval_s / 2):
        out.append(_empty_sample(ts))
        ts += dt.timedelta(seconds=step)
    return out


def summarize_day(
    store: Store,
    day: dt.date,
    rules: Rules,
    schedule: Schedule,
    cameras: list[str] | None = None,
    start_overrides: dict[str, str] | None = None,
) -> list[CameraDaySummary]:
    names = cameras or store.cameras_for_day(day)
    out: list[CameraDaySummary] = []
    for name in names:
        rows = store.samples(day, name)
        scheduled = schedule.scheduled_start(day, (start_overrides or {}).get(name))
        summary = CameraDaySummary(day=day, camera=name, scheduled_start=scheduled)
        if not rows:
            out.append(summary)
            continue
        machine = CameraDay(day, name, rules, scheduled)
        points: list[tuple[dt.datetime, bool]] = []
        breaks: list[Span] = []
        pending_break: dt.datetime | None = None
        offline_limit = max(rules.sample_interval_s * 10, 60.0 * HEARTBEAT_GRACE)
        previous_ts: dt.datetime | None = None

        def feed(sample: Sample, counted: bool) -> None:
            nonlocal pending_break
            if counted:
                summary.samples += 1
                summary.peak_people = max(summary.peak_people, sample.onsite)
                if sample.total > 0:
                    if summary.first_seen is None:
                        summary.first_seen = sample.ts
                    summary.last_seen = sample.ts
            points.append((sample.ts, sample.onsite_occupied))
            for event in machine.update(sample):
                if event.kind == BREAK_START:
                    pending_break = event.ts
                elif event.kind == BREAK_END and pending_break is not None:
                    breaks.append(Span(pending_break, event.ts))
                    pending_break = None

        for row in rows:
            ts = dt.datetime.fromisoformat(row["ts"])
            if previous_ts is not None:
                gap = (ts - previous_ts).total_seconds()
                if gap > offline_limit:
                    summary.offline_minutes += gap / 60.0
                for filler in _fill_gap(previous_ts, ts, rules.sample_interval_s):
                    feed(filler, counted=False)
            previous_ts = ts
            feed(_as_sample(row, rules), counted=row["kind"] == PRESENCE)

        summary.arrival = machine.arrival_ts
        summary.work_start = machine.ready_ts
        summary.breaks = breaks
        summary.segments = [
            Span(a, b)
            for a, b in build_segments(points, rules.break_gap_s, rules.sample_interval_s)
        ]
        first = dt.datetime.fromisoformat(rows[0]["ts"])
        last = dt.datetime.fromisoformat(rows[-1]["ts"])
        summary.monitored_minutes = max(0.0, (last - first).total_seconds() / 60.0)
        out.append(summary)
    return out


def _hhmm(value: dt.datetime | None) -> str:
    return value.strftime("%H:%M:%S") if value else "--"


def _late(value: float | None, grace: int) -> str:
    if value is None:
        return "--"
    if value <= grace:
        return f"on time ({value:+.0f}m)" if value else "on time"
    return f"LATE +{value:.0f}m"


def render_text(summaries: list[CameraDaySummary], grace: int = 5) -> str:
    if not summaries:
        return "no data"
    lines: list[str] = []
    day = summaries[0].day
    lines.append(f"Crew start log — {day.isoformat()} ({day.strftime('%a')})")
    lines.append("")
    header = f"{'camera':<16}{'sched':>9}{'arrived':>10}{'started':>10}{'status':>18}{'end':>10}{'worked':>8}{'break':>7}{'peak':>6}"
    lines.append(header)
    lines.append("-" * len(header))
    for s in summaries:
        lines.append(
            f"{s.camera[:16]:<16}"
            f"{_hhmm(s.scheduled_start):>9}"
            f"{_hhmm(s.arrival):>10}"
            f"{_hhmm(s.work_start):>10}"
            f"{_late(s.late_minutes, grace):>18}"
            f"{_hhmm(s.end):>10}"
            f"{s.worked_minutes / 60.0:>7.2f}h"
            f"{s.break_minutes:>6.0f}m"
            f"{s.peak_people:>6}"
        )
    lines.append("")
    for s in summaries:
        if s.offline_minutes >= 5:
            lines.append(f"! {s.camera}: {s.offline_minutes:.0f} min with no camera coverage")
        if s.work_start is None and s.arrival is not None:
            lines.append(f"! {s.camera}: crew seen on site but work-zone start never confirmed")
        if s.breaks:
            pretty = ", ".join(f"{_hhmm(b.start)}-{_hhmm(b.end)} ({b.minutes:.0f}m)" for b in s.breaks)
            lines.append(f"  {s.camera} breaks: {pretty}")
    return "\n".join(lines).rstrip() + "\n"


def render_csv(summaries: list[CameraDaySummary]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "day",
            "camera",
            "scheduled_start",
            "arrival",
            "work_start",
            "late_minutes",
            "end",
            "worked_hours",
            "onsite_hours",
            "break_minutes",
            "peak_people",
            "offline_minutes",
        ]
    )
    for s in summaries:
        writer.writerow(
            [
                s.day.isoformat(),
                s.camera,
                _hhmm(s.scheduled_start),
                _hhmm(s.arrival),
                _hhmm(s.work_start),
                "" if s.late_minutes is None else f"{s.late_minutes:.1f}",
                _hhmm(s.end),
                f"{s.worked_minutes / 60.0:.2f}",
                f"{s.onsite_minutes / 60.0:.2f}",
                f"{s.break_minutes:.0f}",
                s.peak_people,
                f"{s.offline_minutes:.0f}",
            ]
        )
    return buf.getvalue()


def render_json(summaries: list[CameraDaySummary]) -> str:
    return json.dumps([s.as_dict() for s in summaries], indent=2)


def render_html(summaries: list[CameraDaySummary], grace: int = 5) -> str:
    day = summaries[0].day.isoformat() if summaries else "no data"
    rows = []
    for s in summaries:
        late = s.late_minutes
        cls = "ok" if late is not None and late <= grace else ("late" if late is not None else "unk")
        rows.append(
            "<tr>"
            f"<td>{html.escape(s.camera)}</td>"
            f"<td>{_hhmm(s.scheduled_start)}</td>"
            f"<td>{_hhmm(s.arrival)}</td>"
            f"<td class='{cls}'>{_hhmm(s.work_start)}</td>"
            f"<td class='{cls}'>{'--' if late is None else f'{late:+.0f} min'}</td>"
            f"<td>{_hhmm(s.end)}</td>"
            f"<td>{s.worked_minutes / 60.0:.2f} h</td>"
            f"<td>{s.break_minutes:.0f} m</td>"
            f"<td>{s.peak_people}</td>"
            f"<td>{s.offline_minutes:.0f} m</td>"
            "</tr>"
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Crew start log {day}</title>
<style>
body{{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;margin:2rem;color:#111}}
h1{{font-size:1.2rem}}
table{{border-collapse:collapse;width:100%;max-width:1000px}}
th,td{{padding:.4rem .6rem;border-bottom:1px solid #ddd;text-align:left;white-space:nowrap}}
th{{background:#f4f4f5;font-weight:600}}
td.late{{color:#b4232c;font-weight:600}}
td.ok{{color:#1a7f37}}
td.unk{{color:#6b7280}}
footer{{margin-top:1.5rem;color:#6b7280;font-size:12px}}
</style></head><body>
<h1>Crew start log — {day}</h1>
<table><thead><tr>
<th>Camera</th><th>Scheduled</th><th>Arrived</th><th>Work start</th><th>Delta</th>
<th>End</th><th>Worked</th><th>Breaks</th><th>Peak people</th><th>No coverage</th>
</tr></thead><tbody>
{''.join(rows) or '<tr><td colspan="10">no data</td></tr>'}
</tbody></table>
<footer>Zone-presence timing from camera feeds. Anonymous counts only — no identification.
Pair with badge or timesheet records before using for pay decisions.</footer>
</body></html>
"""


@dataclass
class RangeRow:
    camera: str
    days: int = 0
    days_late: int = 0
    late_total: float = 0.0
    worked_minutes: float = 0.0
    first_start: dt.datetime | None = None

    @property
    def avg_late(self) -> float | None:
        return round(self.late_total / self.days, 1) if self.days else None


def summarize_range(
    store: Store,
    start: dt.date,
    end: dt.date,
    rules: Rules,
    schedule: Schedule,
    grace: int = 5,
) -> tuple[list[CameraDaySummary], dict[str, RangeRow]]:
    all_days: list[CameraDaySummary] = []
    agg: dict[str, RangeRow] = {}
    day = start
    while day <= end:
        for s in summarize_day(store, day, rules, schedule):
            if not s.samples:
                continue
            all_days.append(s)
            row = agg.setdefault(s.camera, RangeRow(camera=s.camera))
            row.worked_minutes += s.worked_minutes
            late = s.late_minutes
            if late is not None:
                row.days += 1
                row.late_total += late
                if late > grace:
                    row.days_late += 1
        day += dt.timedelta(days=1)
    return all_days, agg


def render_range_text(
    start: dt.date, end: dt.date, rows: dict[str, RangeRow], days: list[CameraDaySummary], grace: int
) -> str:
    lines = [f"Crew start summary — {start.isoformat()} .. {end.isoformat()}", ""]
    header = f"{'camera':<16}{'days':>6}{'late days':>11}{'avg delta':>11}{'worked':>10}"
    lines.append(header)
    lines.append("-" * len(header))
    for name in sorted(rows):
        r = rows[name]
        avg = r.avg_late
        lines.append(
            f"{name[:16]:<16}{r.days:>6}{r.days_late:>11}"
            f"{('--' if avg is None else f'{avg:+.0f}m'):>11}{r.worked_minutes / 60.0:>9.1f}h"
        )
    lines.append("")
    lines.append(f"{'day':<12}{'camera':<16}{'sched':>9}{'started':>10}{'delta':>10}")
    for s in days:
        late = s.late_minutes
        flag = "" if late is None or late <= grace else "  <= late"
        lines.append(
            f"{s.day.isoformat():<12}{s.camera[:16]:<16}{_hhmm(s.scheduled_start):>9}"
            f"{_hhmm(s.work_start):>10}{('--' if late is None else f'{late:+.0f}m'):>10}{flag}"
        )
    return "\n".join(lines) + "\n"
