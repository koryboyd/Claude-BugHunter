from __future__ import annotations

import datetime as dt
import json
import logging
import signal
import threading
import time
from pathlib import Path

import cv2

from .capture import build_source
from .config import Camera, Config, day_of
from .detect import Detection, build_detector
from .draw import annotate
from .geometry import feet_anchor, point_in_polygon
from .state import CameraDay, Event, MotionTracker, Sample
from .store import HEARTBEAT, PRESENCE, Store

log = logging.getLogger("crewclock.service")
SNAPSHOT_KINDS = ("ARRIVAL", "WORK_START", "WORK_END", "RETURN")


def zone_counts(
    camera: Camera, detections: list[Detection], width: int, height: int
) -> tuple[dict[str, int], int, int, int, bool, bool, bool]:
    counts = {z.name: 0 for z in camera.zones}
    for det in detections:
        anchor = feet_anchor(det.xyxy, width, height)
        for zone in camera.zones:
            if point_in_polygon(anchor, zone.points):
                counts[zone.name] += 1
    def role_total(role: str) -> int:
        return sum(c for z, c in counts.items() if _role(camera, z) == role)

    def role_occupied(role: str) -> bool:
        return any(
            counts[z.name] >= z.min_people for z in camera.zones if z.role == role
        )

    return (
        counts,
        role_total("work"),
        role_total("muster"),
        role_total("break"),
        role_occupied("work"),
        role_occupied("muster"),
        role_occupied("break"),
    )


def _role(camera: Camera, zone_name: str) -> str:
    for z in camera.zones:
        if z.name == zone_name:
            return z.role
    return ""


class CameraWorker(threading.Thread):
    def __init__(
        self,
        cfg: Config,
        camera: Camera,
        store: Store,
        stop: threading.Event,
        replay_base: dt.datetime | None = None,
        realtime: bool = False,
        heartbeat_s: float = 60.0,
        detector_factory=None,
    ) -> None:
        super().__init__(name=f"cam-{camera.name}", daemon=True)
        self.detector_factory = detector_factory or build_detector
        self.cfg = cfg
        self.camera = camera
        self.store = store
        self.stop = stop
        self.replay_base = replay_base
        self.realtime = realtime
        self.heartbeat_s = heartbeat_s
        self.day: dt.date | None = None
        self.machine: CameraDay | None = None
        self.motion = MotionTracker()
        self.error: str | None = None
        self.last_sample: Sample | None = None
        self.frames = 0
        self.source = None
        self._last_heartbeat: dt.datetime | None = None
        self._lock = threading.Lock()

    def status(self) -> dict:
        with self._lock:
            data: dict = {
                "camera": self.camera.name,
                "frames": self.frames,
                "error": self.error,
                "last_sample": None,
            }
            if self.last_sample is not None:
                s = self.last_sample
                data["last_sample"] = {
                    "ts": s.ts.isoformat(timespec="seconds"),
                    "work": s.work,
                    "muster": s.muster,
                    "break": s.rest,
                    "motion": round(s.motion_px_s, 1),
                }
            if self.machine is not None:
                data["day"] = self.machine.status()
            return data

    def _rehydrate(self, day: dt.date, machine: CameraDay) -> None:
        for row in self.store.events(day, self.camera.name):
            machine.mark_known(row["kind"], dt.datetime.fromisoformat(row["ts"]))
        if machine.arrival_ts or machine.ready_ts:
            log.info(
                "[%s] resuming %s (arrival=%s start=%s)",
                self.camera.name,
                day,
                machine.arrival_ts,
                machine.ready_ts,
            )

    def _machine_for(self, ts: dt.datetime) -> CameraDay:
        day = day_of(ts, self.cfg.schedule.day_start_hour)
        if self.machine is None or day != self.day:
            if self.machine is not None and self.day is not None:
                for event in self.machine.finalize(ts):
                    self._record(self.day, event, None)
            scheduled = self.cfg.schedule.scheduled_start(day, self.camera.scheduled_start)
            machine = CameraDay(day, self.camera.name, self.cfg.rules, scheduled)
            self._rehydrate(day, machine)
            self.machine = machine
            self.day = day
        return self.machine

    def _record(self, day: dt.date, event: Event, frame_bundle) -> None:
        snapshot = None
        if (
            frame_bundle is not None
            and self.cfg.storage.snapshots
            and event.kind in SNAPSHOT_KINDS
        ):
            snapshot = self._save_snapshot(day, event, *frame_bundle)
        inserted = self.store.add_event(day, event, snapshot)
        if inserted:
            log.info(
                "[%s] %s at %s %s",
                self.camera.name,
                event.kind,
                event.ts.strftime("%Y-%m-%d %H:%M:%S"),
                json.dumps(event.meta, default=str),
            )

    def _save_snapshot(self, day: dt.date, event: Event, frame, detections, ts) -> str | None:
        try:
            out_dir = self.cfg.snapshot_path / day.isoformat()
            out_dir.mkdir(parents=True, exist_ok=True)
            name = f"{self.camera.name}_{event.kind}_{event.ts.strftime('%H%M%S')}.jpg"
            path = out_dir / name
            note = f"{event.kind} @ {event.ts.strftime('%H:%M:%S')}"
            image = annotate(frame, self.camera, detections, ts, note)
            cv2.imwrite(str(path), image, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            return str(path.relative_to(self.cfg.root)) if path.is_relative_to(self.cfg.root) else str(path)
        except Exception as exc:
            log.warning("[%s] snapshot failed: %s", self.camera.name, exc)
            return None

    def run(self) -> None:
        try:
            detector = self.detector_factory(self.cfg.detector)
        except Exception as exc:
            self.error = f"detector: {exc}"
            log.error("[%s] detector init failed: %s", self.camera.name, exc)
            return
        source = build_source(
            self.camera.name,
            self.camera.url,
            self.cfg.rules.sample_interval_s,
            self.camera.rotate,
            self.cfg.schedule.tz,
            self.replay_base,
            self.realtime,
            stop_event=self.stop,
        )
        self.source = source
        try:
            for ts, frame in source.frames_iter():
                if self.stop.is_set():
                    break
                self._process(ts, frame, detector)
            self._finish(dt.datetime.now(tz=self.cfg.schedule.tz))
        except Exception as exc:
            self.error = str(exc)
            log.exception("[%s] worker crashed: %s", self.camera.name, exc)
        finally:
            source.stop()
            detector.close()

    def _process(self, ts: dt.datetime, frame, detector) -> None:
        height, width = frame.shape[:2]
        detections = detector.detect(frame)
        counts, work, muster, rest, w_occ, m_occ, r_occ = zone_counts(
            self.camera, detections, width, height
        )
        work_zone_names = {z.name for z in self.camera.zones if z.role == "work"}
        tracks = []
        for det in detections:
            anchor = feet_anchor(det.xyxy, width, height)
            in_work = any(
                point_in_polygon(anchor, z.points)
                for z in self.camera.zones
                if z.name in work_zone_names
            )
            if in_work:
                x1, y1, x2, y2 = det.xyxy
                tracks.append((det.track_id, (x1 + x2) / 2.0, y2, max(1.0, y2 - y1)))
        motion = self.motion.update(ts, tracks)
        sample = Sample(
            ts=ts,
            zone_counts=counts,
            work=work,
            muster=muster,
            rest=rest,
            total=len(detections),
            motion_px_s=motion,
            work_occupied=w_occ,
            muster_occupied=m_occ,
            rest_occupied=r_occ,
        )
        machine = self._machine_for(ts)
        day = machine.day
        events = machine.update(sample)
        with self._lock:
            self.frames += 1
            self.last_sample = sample
        if self.cfg.storage.log_samples:
            due = (
                self._last_heartbeat is None
                or (ts - self._last_heartbeat).total_seconds() >= self.heartbeat_s
            )
            if sample.total > 0:
                self.store.add_sample(
                    day, self.camera.name, ts, PRESENCE, work, muster, rest, sample.total, motion
                )
                self._last_heartbeat = ts
            elif due:
                self.store.add_sample(
                    day, self.camera.name, ts, HEARTBEAT, 0, 0, 0, 0, 0.0
                )
                self._last_heartbeat = ts
            if due:
                self.store.commit()
        for event in events:
            self._record(day, event, (frame, detections, ts))

    def _finish(self, now: dt.datetime) -> None:
        if self.machine is not None and self.day is not None:
            for event in self.machine.finalize(now):
                self._record(self.day, event, None)
        self.store.commit()


class Service:
    def __init__(
        self,
        cfg: Config,
        replay_base: dt.datetime | None = None,
        realtime: bool = False,
        detector_factory=None,
    ) -> None:
        self.cfg = cfg
        self.replay_base = replay_base
        self.realtime = realtime
        self.detector_factory = detector_factory
        self.stop = threading.Event()
        self.store = Store(cfg.db_path)
        self.workers: list[CameraWorker] = []

    def _install_signals(self) -> None:
        def handler(signum, _frame):
            log.info("signal %s received, shutting down", signum)
            self.stop.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, handler)
            except ValueError:
                pass

    def write_status(self) -> dict:
        data = {
            "updated": dt.datetime.now(tz=self.cfg.schedule.tz).isoformat(timespec="seconds"),
            "timezone": self.cfg.schedule.timezone,
            "cameras": [w.status() for w in self.workers],
        }
        try:
            path = self.cfg.status_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError as exc:
            log.warning("status write failed: %s", exc)
        return data

    def run(self, duration_s: float | None = None, install_signals: bool = True) -> dict:
        if install_signals:
            self._install_signals()
        self.workers = [
            CameraWorker(
                self.cfg,
                cam,
                self.store,
                self.stop,
                self.replay_base,
                self.realtime,
                detector_factory=self.detector_factory,
            )
            for cam in self.cfg.enabled_cameras
        ]
        for worker in self.workers:
            worker.start()
        deadline = None if duration_s is None else time.monotonic() + duration_s
        try:
            while not self.stop.is_set():
                if deadline is not None and time.monotonic() >= deadline:
                    break
                if not any(w.is_alive() for w in self.workers):
                    break
                self.write_status()
                time.sleep(2.0)
        finally:
            self.stop.set()
            for worker in self.workers:
                if worker.source is not None:
                    worker.source.stop()
            for worker in self.workers:
                worker.join(timeout=20.0)
            status = self.write_status()
            self.store.close()
        return status
