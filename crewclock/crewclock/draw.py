from __future__ import annotations

import datetime as dt

import cv2
import numpy as np

from .config import Camera
from .detect import Detection

ROLE_COLOR = {
    "work": (60, 200, 60),
    "muster": (240, 180, 40),
    "break": (160, 160, 160),
}


def zone_pixels(points: list[tuple[float, float]], width: int, height: int) -> np.ndarray:
    return np.array([[int(x * width), int(y * height)] for x, y in points], dtype=np.int32)


def annotate(
    frame: np.ndarray,
    camera: Camera,
    detections: list[Detection] | None = None,
    ts: dt.datetime | None = None,
    note: str = "",
) -> np.ndarray:
    out = frame.copy()
    h, w = out.shape[:2]
    overlay = out.copy()
    for zone in camera.zones:
        color = ROLE_COLOR.get(zone.role, (200, 200, 200))
        pts = zone_pixels(zone.points, w, h)
        cv2.fillPoly(overlay, [pts], color)
        cv2.polylines(out, [pts], True, color, 2)
        label = f"{zone.name} [{zone.role}]"
        cv2.putText(
            out, label, tuple(pts[0] + np.array([4, -6])), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1,
            cv2.LINE_AA,
        )
    cv2.addWeighted(overlay, 0.18, out, 0.82, 0, out)
    for det in detections or []:
        x1, y1, x2, y2 = (int(v) for v in det.xyxy)
        cv2.rectangle(out, (x1, y1), (x2, y2), (0, 120, 255), 2)
        tag = f"#{det.track_id}" if det.track_id is not None else f"{det.conf:.2f}"
        cv2.putText(out, tag, (x1, max(12, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 120, 255), 1, cv2.LINE_AA)
        cv2.circle(out, (int((x1 + x2) / 2), y2), 4, (0, 0, 255), -1)
    banner = []
    if ts is not None:
        banner.append(ts.strftime("%Y-%m-%d %H:%M:%S"))
    banner.append(camera.name)
    if note:
        banner.append(note)
    text = "  |  ".join(banner)
    cv2.rectangle(out, (0, 0), (w, 26), (20, 20, 20), -1)
    cv2.putText(out, text, (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (235, 235, 235), 1, cv2.LINE_AA)
    return out
