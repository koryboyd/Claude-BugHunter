from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from .geometry import Point

ZONE_ROLES = ("work", "muster", "break")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class ConfigError(Exception):
    pass


@dataclass
class Zone:
    name: str
    role: str
    points: list[Point]
    min_people: int = 1

    def validate(self, ctx: str) -> None:
        if self.role not in ZONE_ROLES:
            raise ConfigError(f"{ctx}: zone '{self.name}' role '{self.role}' not in {ZONE_ROLES}")
        if len(self.points) < 3:
            raise ConfigError(f"{ctx}: zone '{self.name}' needs >= 3 points")
        for x, y in self.points:
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise ConfigError(f"{ctx}: zone '{self.name}' point ({x},{y}) not normalised 0..1")
        if self.min_people < 1:
            raise ConfigError(f"{ctx}: zone '{self.name}' min_people must be >= 1")


@dataclass
class Camera:
    name: str
    url: str
    zones: list[Zone] = field(default_factory=list)
    enabled: bool = True
    rotate: int = 0
    scheduled_start: str | None = None
    label: str = ""

    def validate(self) -> None:
        if not self.name:
            raise ConfigError("camera needs a name")
        if not self.url:
            raise ConfigError(f"camera '{self.name}' needs a url or file path")
        if self.rotate not in (0, 90, 180, 270):
            raise ConfigError(f"camera '{self.name}' rotate must be 0/90/180/270")
        if not self.zones:
            raise ConfigError(f"camera '{self.name}' has no zones (run: crewclock zone-tool)")
        if not any(z.role == "work" for z in self.zones):
            raise ConfigError(f"camera '{self.name}' needs at least one zone with role 'work'")
        seen: set[str] = set()
        for z in self.zones:
            if z.name in seen:
                raise ConfigError(f"camera '{self.name}' duplicate zone name '{z.name}'")
            seen.add(z.name)
            z.validate(f"camera '{self.name}'")
        if self.scheduled_start:
            parse_hhmm(self.scheduled_start, f"camera '{self.name}' scheduled_start")

    def zones_by_role(self, role: str) -> list[Zone]:
        return [z for z in self.zones if z.role == role]


@dataclass
class Detector:
    backend: str = "yolo"
    model: str = "yolo26n.pt"
    conf: float = 0.35
    iou: float = 0.5
    imgsz: int = 640
    device: str = ""
    tracker: str = "centroid"
    classes: list[int] = field(default_factory=lambda: [0])
    min_box_height_frac: float = 0.04

    def validate(self) -> None:
        if self.backend not in ("yolo", "hog"):
            raise ConfigError("detector.backend must be 'yolo' or 'hog'")
        if not (0.0 < self.conf < 1.0):
            raise ConfigError("detector.conf must be between 0 and 1")
        if self.imgsz < 160:
            raise ConfigError("detector.imgsz too small")
        if self.tracker.lower() not in ("", "none", "centroid", "bytetrack.yaml", "botsort.yaml"):
            raise ConfigError(
                "detector.tracker must be centroid (recommended for sampled frames),"
                " bytetrack.yaml or botsort.yaml"
            )


@dataclass
class Rules:
    sample_interval_s: float = 1.0
    start_hold_s: float = 120.0
    presence_ratio: float = 0.7
    require_activity: bool = True
    activity_px_per_s: float = 4.0
    activity_ratio: float = 0.25
    break_gap_s: float = 600.0
    end_gap_s: float = 1800.0
    arrival_hold_s: float = 10.0

    def validate(self) -> None:
        if self.sample_interval_s <= 0:
            raise ConfigError("rules.sample_interval_s must be > 0")
        if self.start_hold_s < self.sample_interval_s:
            raise ConfigError("rules.start_hold_s must be >= sample_interval_s")
        if not (0.0 < self.presence_ratio <= 1.0):
            raise ConfigError("rules.presence_ratio must be in (0,1]")
        if self.end_gap_s < self.break_gap_s:
            raise ConfigError("rules.end_gap_s must be >= break_gap_s")


@dataclass
class Schedule:
    timezone: str = "UTC"
    day_start_hour: int = 2
    grace_minutes: int = 5
    starts: dict[str, str] = field(default_factory=dict)

    def validate(self) -> None:
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigError(f"schedule.timezone '{self.timezone}' unknown: {exc}") from exc
        if not (0 <= self.day_start_hour <= 12):
            raise ConfigError("schedule.day_start_hour must be 0..12")
        for day, val in self.starts.items():
            if day not in WEEKDAYS:
                raise ConfigError(f"schedule.starts key '{day}' not in {WEEKDAYS}")
            if val:
                parse_hhmm(val, f"schedule.starts.{day}")

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def scheduled_start(self, day: dt.date, override: str | None = None) -> dt.datetime | None:
        key = WEEKDAYS[day.weekday()]
        raw = override or self.starts.get(key)
        if not raw:
            return None
        hh, mm = parse_hhmm(raw, f"schedule.starts.{key}")
        return dt.datetime.combine(day, dt.time(hh, mm), tzinfo=self.tz)


@dataclass
class Storage:
    db: str = "crewclock.db"
    snapshot_dir: str = "snapshots"
    snapshots: bool = True
    retention_days: int = 60
    log_samples: bool = True
    status_file: str = "status.json"


@dataclass
class Config:
    cameras: list[Camera]
    detector: Detector = field(default_factory=Detector)
    rules: Rules = field(default_factory=Rules)
    schedule: Schedule = field(default_factory=Schedule)
    storage: Storage = field(default_factory=Storage)
    root: Path = field(default_factory=Path.cwd)

    def validate(self) -> None:
        if not self.cameras:
            raise ConfigError("no cameras configured")
        names: set[str] = set()
        for cam in self.cameras:
            if cam.name in names:
                raise ConfigError(f"duplicate camera name '{cam.name}'")
            names.add(cam.name)
            cam.validate()
        self.detector.validate()
        self.rules.validate()
        self.schedule.validate()

    @property
    def enabled_cameras(self) -> list[Camera]:
        return [c for c in self.cameras if c.enabled]

    def path(self, value: str) -> Path:
        p = Path(value).expanduser()
        return p if p.is_absolute() else (self.root / p)

    @property
    def db_path(self) -> Path:
        return self.path(self.storage.db)

    @property
    def snapshot_path(self) -> Path:
        return self.path(self.storage.snapshot_dir)

    @property
    def status_path(self) -> Path:
        return self.path(self.storage.status_file)


def parse_hhmm(value: str, ctx: str) -> tuple[int, int]:
    try:
        parts = str(value).strip().split(":")
        hh, mm = int(parts[0]), int(parts[1])
    except (ValueError, IndexError) as exc:
        raise ConfigError(f"{ctx}: '{value}' is not HH:MM") from exc
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ConfigError(f"{ctx}: '{value}' out of range")
    return hh, mm


def _points(raw: object, ctx: str) -> list[Point]:
    if not isinstance(raw, list):
        raise ConfigError(f"{ctx}: points must be a list of [x, y] pairs")
    out: list[Point] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ConfigError(f"{ctx}: bad point {item!r}, expected [x, y]")
        out.append((float(item[0]), float(item[1])))
    return out


def _dataclass_from(cls, raw: object, ctx: str):
    if raw is None:
        return cls()
    if not isinstance(raw, dict):
        raise ConfigError(f"{ctx}: expected a mapping")
    known = {f.name for f in cls.__dataclass_fields__.values()}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"{ctx}: unknown keys {sorted(unknown)}")
    return cls(**raw)


def load_config(path: str | Path) -> Config:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise ConfigError(f"config not found: {p}")
    with p.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a mapping")

    cams_raw = raw.get("cameras") or []
    if not isinstance(cams_raw, list):
        raise ConfigError("cameras must be a list")
    cameras: list[Camera] = []
    for i, cr in enumerate(cams_raw):
        if not isinstance(cr, dict):
            raise ConfigError(f"cameras[{i}] must be a mapping")
        zones_raw = cr.get("zones") or []
        if not isinstance(zones_raw, list):
            raise ConfigError(f"cameras[{i}].zones must be a list")
        zones = []
        for j, zr in enumerate(zones_raw):
            if not isinstance(zr, dict):
                raise ConfigError(f"cameras[{i}].zones[{j}] must be a mapping")
            zones.append(
                Zone(
                    name=str(zr.get("name") or f"zone{j}"),
                    role=str(zr.get("role") or "work"),
                    points=_points(zr.get("points"), f"cameras[{i}].zones[{j}]"),
                    min_people=int(zr.get("min_people", 1)),
                )
            )
        cameras.append(
            Camera(
                name=str(cr.get("name") or ""),
                url=str(cr.get("url") or ""),
                zones=zones,
                enabled=bool(cr.get("enabled", True)),
                rotate=int(cr.get("rotate", 0)),
                scheduled_start=cr.get("scheduled_start"),
                label=str(cr.get("label") or ""),
            )
        )

    cfg = Config(
        cameras=cameras,
        detector=_dataclass_from(Detector, raw.get("detector"), "detector"),
        rules=_dataclass_from(Rules, raw.get("rules"), "rules"),
        schedule=_dataclass_from(Schedule, raw.get("schedule"), "schedule"),
        storage=_dataclass_from(Storage, raw.get("storage"), "storage"),
        root=p.parent,
    )
    cfg.validate()
    return cfg


def day_of(ts: dt.datetime, day_start_hour: int) -> dt.date:
    return (ts - dt.timedelta(hours=day_start_hour)).date()
