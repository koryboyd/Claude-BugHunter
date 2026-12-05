from __future__ import annotations

from dataclasses import dataclass


Point = tuple[float, float]


def point_in_polygon(pt: Point, poly: list[Point]) -> bool:
    if len(poly) < 3:
        return False
    x, y = pt
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            denom = yj - yi
            if denom != 0.0 and x < xi + (y - yi) * (xj - xi) / denom:
                inside = not inside
        j = i
    return inside


def polygon_area(poly: list[Point]) -> float:
    if len(poly) < 3:
        return 0.0
    s = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def feet_anchor(xyxy: tuple[float, float, float, float], width: int, height: int) -> Point:
    x1, y1, x2, y2 = xyxy
    cx = (x1 + x2) / 2.0
    fy = y2
    if width <= 0 or height <= 0:
        return (0.0, 0.0)
    return (min(max(cx / width, 0.0), 1.0), min(max(fy / height, 0.0), 1.0))


def center_anchor(xyxy: tuple[float, float, float, float], width: int, height: int) -> Point:
    x1, y1, x2, y2 = xyxy
    if width <= 0 or height <= 0:
        return (0.0, 0.0)
    return (((x1 + x2) / 2.0) / width, ((y1 + y2) / 2.0) / height)


@dataclass(frozen=True)
class Box:
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def xyxy(self) -> tuple[float, float, float, float]:
        return (self.x1, self.y1, self.x2, self.y2)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)
