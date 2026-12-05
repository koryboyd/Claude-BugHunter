from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from .config import Detector

log = logging.getLogger("crewclock.detect")


@dataclass(frozen=True)
class Detection:
    xyxy: tuple[float, float, float, float]
    conf: float
    track_id: int | None = None


class CentroidTracker:
    def __init__(self) -> None:
        self._next_id = 1
        self._prev: list[tuple[int, tuple[float, float]]] = []

    def assign(self, dets: list[Detection]) -> list[Detection]:
        out: list[Detection] = []
        used: set[int] = set()
        current: list[tuple[int, tuple[float, float]]] = []
        for det in dets:
            x1, y1, x2, y2 = det.xyxy
            c = ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
            best, best_d = None, 1e18
            for tid, prev_c in self._prev:
                if tid in used:
                    continue
                d = (prev_c[0] - c[0]) ** 2 + (prev_c[1] - c[1]) ** 2
                if d < best_d:
                    best, best_d = tid, d
            reach = max(1.0, (x2 - x1)) * 3.0
            if best is not None and best_d <= reach * reach:
                tid = best
            else:
                tid = self._next_id
                self._next_id += 1
            used.add(tid)
            current.append((tid, c))
            out.append(Detection(xyxy=det.xyxy, conf=det.conf, track_id=tid))
        self._prev = current
        return out


class BaseDetector:
    name = "base"

    def detect(self, frame: np.ndarray) -> list[Detection]:
        raise NotImplementedError

    def close(self) -> None:
        return None


class YoloDetector(BaseDetector):
    name = "yolo"

    def __init__(self, cfg: Detector) -> None:
        from ultralytics import YOLO

        self.cfg = cfg
        self.model = YOLO(cfg.model)
        self._track_failed = False
        self._fallback_tracker = CentroidTracker()

    def detect(self, frame: np.ndarray) -> list[Detection]:
        kwargs = dict(
            conf=self.cfg.conf,
            iou=self.cfg.iou,
            imgsz=self.cfg.imgsz,
            classes=list(self.cfg.classes),
            verbose=False,
        )
        if self.cfg.device:
            kwargs["device"] = self.cfg.device
        if self.cfg.tracker.lower() in ("", "none", "centroid"):
            results = self.model.predict(frame, **kwargs)
        elif not self._track_failed:
            try:
                results = self.model.track(
                    frame, persist=True, tracker=self.cfg.tracker, **kwargs
                )
            except Exception as exc:
                log.warning("tracker unavailable (%s), falling back to plain detection", exc)
                self._track_failed = True
                results = self.model.predict(frame, **kwargs)
        else:
            results = self.model.predict(frame, **kwargs)
        dets = _from_results(results, frame.shape[0], self.cfg.min_box_height_frac)
        if dets and dets[0].track_id is None:
            dets = self._fallback_tracker.assign(dets)
        return dets


def _from_results(results, frame_h: int, min_h_frac: float) -> list[Detection]:
    out: list[Detection] = []
    if not results:
        return out
    boxes = getattr(results[0], "boxes", None)
    if boxes is None or len(boxes) == 0:
        return out
    xyxy = boxes.xyxy.cpu().numpy()
    conf = boxes.conf.cpu().numpy()
    ids = boxes.id.cpu().numpy().astype(int) if getattr(boxes, "id", None) is not None else None
    min_h = min_h_frac * max(frame_h, 1)
    for i in range(len(xyxy)):
        x1, y1, x2, y2 = (float(v) for v in xyxy[i][:4])
        if (y2 - y1) < min_h:
            continue
        out.append(
            Detection(
                xyxy=(x1, y1, x2, y2),
                conf=float(conf[i]),
                track_id=int(ids[i]) if ids is not None else None,
            )
        )
    return out


class HogDetector(BaseDetector):
    name = "hog"

    def __init__(self, cfg: Detector) -> None:
        import cv2

        self.cfg = cfg
        self.cv2 = cv2
        self.hog = cv2.HOGDescriptor()
        self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        self._tracker = CentroidTracker()

    def detect(self, frame: np.ndarray) -> list[Detection]:
        h, w = frame.shape[:2]
        scale = 640.0 / max(w, 1)
        small = self.cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1.0 else frame
        inv = 1.0 / scale if scale < 1.0 else 1.0
        rects, weights = self.hog.detectMultiScale(small, winStride=(8, 8), padding=(8, 8), scale=1.05)
        dets: list[Detection] = []
        min_h = self.cfg.min_box_height_frac * max(h, 1)
        for (x, y, bw, bh), weight in zip(rects, weights if len(weights) else [0.0] * len(rects)):
            conf = float(weight) if float(weight) else 0.5
            if conf < self.cfg.conf:
                continue
            box = (x * inv, y * inv, (x + bw) * inv, (y + bh) * inv)
            if (box[3] - box[1]) < min_h:
                continue
            dets.append(Detection(xyxy=box, conf=conf, track_id=None))
        return self._tracker.assign(dets)


def build_detector(cfg: Detector) -> BaseDetector:
    if cfg.backend == "hog":
        return HogDetector(cfg)
    try:
        return YoloDetector(cfg)
    except ImportError as exc:
        log.warning("ultralytics unavailable (%s); using HOG fallback", exc)
        return HogDetector(cfg)
