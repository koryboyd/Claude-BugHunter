from __future__ import annotations

import datetime as dt
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "rtsp_transport;tcp|stimeout;10000000|reorder_queue_size;0",
)

import cv2  # noqa: E402
import numpy as np  # noqa: E402

log = logging.getLogger("crewclock.capture")

_ROTATE = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


def _rotate(frame: np.ndarray, rotate: int) -> np.ndarray:
    code = _ROTATE.get(rotate)
    return frame if code is None else cv2.rotate(frame, code)


def is_file_source(url: str) -> bool:
    if "://" in url:
        return False
    return Path(url).expanduser().exists()


def _open(url: str) -> cv2.VideoCapture:
    src: object = url
    if url.isdigit():
        src = int(url)
    cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG) if isinstance(src, str) else cv2.VideoCapture(src)
    if isinstance(src, str) and not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(src)
    try:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    except cv2.error:
        pass
    return cap


def grab_single(url: str, rotate: int = 0, timeout_s: float = 20.0) -> np.ndarray | None:
    cap = _open(url)
    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline:
            ok, frame = cap.read()
            if ok and frame is not None:
                return _rotate(frame, rotate)
            time.sleep(0.2)
        return None
    finally:
        cap.release()


class StreamSource:
    def __init__(
        self,
        name: str,
        url: str,
        sample_interval_s: float = 1.0,
        rotate: int = 0,
        tz: dt.tzinfo | None = None,
        max_backoff_s: float = 30.0,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.name = name
        self.url = url
        self.sample_interval_s = max(0.05, sample_interval_s)
        self.rotate = rotate
        self.tz = tz
        self.max_backoff_s = max_backoff_s
        self.stop_event = stop_event
        self.reconnects = 0
        self.frames = 0
        self.last_frame_at: dt.datetime | None = None
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def stopped(self) -> bool:
        return self._stop or (self.stop_event is not None and self.stop_event.is_set())

    def _now(self) -> dt.datetime:
        return dt.datetime.now(tz=self.tz)

    def frames_iter(self) -> Iterator[tuple[dt.datetime, np.ndarray]]:
        backoff = 1.0
        while not self.stopped():
            cap = _open(self.url)
            if not cap.isOpened():
                cap.release()
                self.reconnects += 1
                log.warning("[%s] cannot open stream, retry in %.0fs", self.name, backoff)
                self._sleep(backoff)
                backoff = min(self.max_backoff_s, backoff * 2)
                continue
            fps = cap.get(cv2.CAP_PROP_FPS)
            if not fps or fps != fps or fps <= 0 or fps > 240:
                fps = 15.0
            skip = max(1, int(round(fps * self.sample_interval_s)))
            backoff = 1.0
            fails = 0
            log.info("[%s] stream open (fps~%.1f, 1 sample / %d frames)", self.name, fps, skip)
            try:
                while not self.stopped():
                    for _ in range(skip - 1):
                        if not cap.grab():
                            fails += 1
                            break
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        fails += 1
                        if fails >= 5:
                            log.warning("[%s] stream stalled, reconnecting", self.name)
                            break
                        self._sleep(0.5)
                        continue
                    fails = 0
                    self.frames += 1
                    ts = self._now()
                    self.last_frame_at = ts
                    yield ts, _rotate(frame, self.rotate)
            finally:
                cap.release()
            if not self.stopped():
                self.reconnects += 1
                self._sleep(min(self.max_backoff_s, backoff))

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self.stopped() and time.monotonic() < end:
            time.sleep(min(0.25, max(0.0, end - time.monotonic())))


class FileSource:
    def __init__(
        self,
        name: str,
        path: str,
        base_time: dt.datetime,
        sample_interval_s: float = 1.0,
        rotate: int = 0,
        realtime: bool = False,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.name = name
        self.path = path
        self.base_time = base_time
        self.sample_interval_s = max(0.05, sample_interval_s)
        self.rotate = rotate
        self.realtime = realtime
        self.stop_event = stop_event
        self.reconnects = 0
        self.frames = 0
        self.last_frame_at: dt.datetime | None = None
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def stopped(self) -> bool:
        return self._stop or (self.stop_event is not None and self.stop_event.is_set())

    def frames_iter(self) -> Iterator[tuple[dt.datetime, np.ndarray]]:
        cap = _open(self.path)
        if not cap.isOpened():
            cap.release()
            raise RuntimeError(f"[{self.name}] cannot open file {self.path}")
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not fps or fps != fps or fps <= 0 or fps > 240:
            fps = 25.0
        skip = max(1, int(round(fps * self.sample_interval_s)))
        idx = 0
        try:
            while not self.stopped():
                ok = cap.grab()
                if not ok:
                    break
                if idx % skip == 0:
                    ok, frame = cap.retrieve()
                    if ok and frame is not None:
                        pos = cap.get(cv2.CAP_PROP_POS_MSEC)
                        offset = (pos / 1000.0) if pos and pos > 0 else (idx / fps)
                        ts = self.base_time + dt.timedelta(seconds=offset)
                        self.frames += 1
                        self.last_frame_at = ts
                        yield ts, _rotate(frame, self.rotate)
                        if self.realtime:
                            time.sleep(self.sample_interval_s)
                idx += 1
        finally:
            cap.release()


def build_source(
    name: str,
    url: str,
    sample_interval_s: float,
    rotate: int,
    tz: dt.tzinfo | None,
    replay_base: dt.datetime | None = None,
    realtime: bool = False,
    stop_event: threading.Event | None = None,
) -> StreamSource | FileSource:
    if replay_base is not None and is_file_source(url):
        return FileSource(
            name,
            url,
            replay_base,
            sample_interval_s,
            rotate,
            realtime=realtime,
            stop_event=stop_event,
        )
    return StreamSource(name, url, sample_interval_s, rotate, tz, stop_event=stop_event)
