from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
from pathlib import Path

from . import __version__
from .config import Config, ConfigError, day_of, load_config
from .report import (
    render_csv,
    render_html,
    render_json,
    render_range_text,
    render_text,
    summarize_day,
    summarize_range,
)
from .store import Store

EXAMPLE_CONFIG = """# crewclock configuration
# Zone points are normalised (0..1) image coordinates — use: crewclock zone-tool
schedule:
  timezone: America/Chicago
  day_start_hour: 2          # a "day" runs 02:00 -> 02:00 so early shifts stay together
  grace_minutes: 5
  starts:                    # scheduled start per weekday, blank = no expectation
    mon: "04:30"
    tue: "04:30"
    wed: "04:30"
    thu: "04:30"
    fri: "04:30"
    sat: ""
    sun: ""

detector:
  backend: yolo              # yolo (accurate) | hog (no torch needed, weak)
  model: yolo26n.pt          # yolo26s.pt is slower and more accurate
  conf: 0.35
  imgsz: 640
  device: ""                 # "" auto, "cpu", "0" for first GPU
  tracker: centroid          # centroid matches 1-frame-per-second sampling;
                             # bytetrack.yaml/botsort.yaml only if you sample >5 fps
  min_box_height_frac: 0.04  # ignore boxes shorter than 4% of frame height

rules:
  sample_interval_s: 1.0     # one analysed frame per second per camera
  start_hold_s: 120          # work zone must stay occupied this long to count as started
  presence_ratio: 0.7        # fraction of samples in that window that must show people
  require_activity: true     # ignore people standing still (sitting in the truck, on the phone)
  activity_px_per_s: 4.0     # movement threshold, normalised to a 200px-tall person
  activity_ratio: 0.25
  break_gap_s: 600           # zone empty 10 min -> break
  end_gap_s: 1800            # zone empty 30 min -> end of work
  arrival_hold_s: 10

storage:
  db: crewclock.db
  snapshot_dir: snapshots
  snapshots: true            # save an annotated JPEG for each logged transition
  retention_days: 60
  log_samples: true
  status_file: status.json

cameras:
  - name: yard
    url: "rtsp://user:pass@192.168.1.20:554/Streaming/Channels/101"
    rotate: 0
    zones:
      - name: work_area
        role: work
        min_people: 1
        points:
          - [0.15, 0.55]
          - [0.85, 0.52]
          - [0.95, 0.95]
          - [0.05, 0.95]
      - name: parking
        role: muster
        points:
          - [0.02, 0.35]
          - [0.45, 0.33]
          - [0.45, 0.50]
          - [0.02, 0.52]
"""


def _log_setup(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("ultralytics").setLevel(logging.ERROR)


def _parse_date(value: str, cfg: Config) -> dt.date:
    now = dt.datetime.now(tz=cfg.schedule.tz)
    today = day_of(now, cfg.schedule.day_start_hour)
    if value in ("today", ""):
        return today
    if value == "yesterday":
        return today - dt.timedelta(days=1)
    return dt.date.fromisoformat(value)


def _write_out(text: str, out: str | None) -> None:
    if out:
        path = Path(out).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path}")
    else:
        sys.stdout.write(text)


def cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.config).expanduser()
    if path.exists() and not args.force:
        print(f"{path} exists (use --force to overwrite)", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(EXAMPLE_CONFIG, encoding="utf-8")
    print(f"wrote {path}\nnext: edit the camera urls, then run: crewclock zone-tool -c {path}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    print(f"config ok: {len(cfg.cameras)} camera(s), {len(cfg.enabled_cameras)} enabled")
    print(f"timezone {cfg.schedule.timezone}, db {cfg.db_path}")
    for cam in cfg.cameras:
        roles = ", ".join(f"{z.name}:{z.role}" for z in cam.zones)
        print(f"  - {cam.name} [{'on' if cam.enabled else 'off'}] zones: {roles}")
    try:
        from .detect import build_detector

        det = build_detector(cfg.detector)
        print(f"detector ok: {det.name} ({cfg.detector.model})")
        det.close()
    except Exception as exc:
        print(f"detector FAILED: {exc}", file=sys.stderr)
        return 2
    if args.probe:
        from .capture import grab_single

        for cam in cfg.enabled_cameras:
            frame = grab_single(cam.url, cam.rotate, timeout_s=args.timeout)
            if frame is None:
                print(f"  - {cam.name}: NO FRAME from {cam.url}", file=sys.stderr)
            else:
                print(f"  - {cam.name}: frame {frame.shape[1]}x{frame.shape[0]}")
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    from .capture import grab_single
    from .draw import annotate
    import cv2

    cfg = load_config(args.config)
    out_dir = cfg.snapshot_path / "setup"
    out_dir.mkdir(parents=True, exist_ok=True)
    rc = 0
    for cam in cfg.cameras:
        if args.camera and cam.name != args.camera:
            continue
        frame = grab_single(cam.url, cam.rotate, timeout_s=args.timeout)
        if frame is None:
            print(f"{cam.name}: no frame", file=sys.stderr)
            rc = 1
            continue
        stamp = dt.datetime.now(tz=cfg.schedule.tz)
        image = annotate(frame, cam, None, stamp, "zones")
        path = out_dir / f"{cam.name}_{stamp.strftime('%Y%m%d-%H%M%S')}.jpg"
        cv2.imwrite(str(path), image)
        print(f"{cam.name}: {path}")
    return rc


def cmd_zone_tool(args: argparse.Namespace) -> int:
    from .capture import grab_single
    from .zonetool import write_zone_tool

    cfg = load_config(args.config) if Path(args.config).exists() else None
    targets: list[tuple[str, str, int]] = []
    if args.url:
        targets.append((args.name or "camera1", args.url, args.rotate))
    elif cfg is not None:
        for cam in cfg.cameras:
            if args.camera and cam.name != args.camera:
                continue
            targets.append((cam.name, cam.url, cam.rotate))
    if not targets:
        print("nothing to do: pass --url or create a config first", file=sys.stderr)
        return 1
    out_dir = (cfg.snapshot_path / "setup") if cfg else Path("snapshots/setup")
    rc = 0
    for name, url, rotate in targets:
        frame = grab_single(url, rotate, timeout_s=args.timeout)
        if frame is None:
            print(f"{name}: no frame from {url}", file=sys.stderr)
            rc = 1
            continue
        html_path, jpg_path = write_zone_tool(out_dir, name, url, frame, rotate)
        print(f"{name}: open {html_path}  (still frame: {jpg_path})")
    return rc


def cmd_run(args: argparse.Namespace) -> int:
    from .service import Service

    cfg = load_config(args.config)
    replay_base = None
    if args.replay_base:
        replay_base = dt.datetime.fromisoformat(args.replay_base)
        if replay_base.tzinfo is None:
            replay_base = replay_base.replace(tzinfo=cfg.schedule.tz)
    service = Service(cfg, replay_base=replay_base, realtime=args.realtime)
    status = service.run(duration_s=args.duration, install_signals=not args.no_signals)
    if args.print_status:
        print(json.dumps(status, indent=2))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    day = _parse_date(args.date, cfg)
    store = Store(cfg.db_path)
    try:
        summaries = summarize_day(
            store,
            day,
            cfg.rules,
            cfg.schedule,
            cameras=[args.camera] if args.camera else None,
        )
    finally:
        store.close()
    grace = cfg.schedule.grace_minutes
    if args.format == "csv":
        text = render_csv(summaries)
    elif args.format == "json":
        text = render_json(summaries)
    elif args.format == "html":
        text = render_html(summaries, grace)
    else:
        text = render_text(summaries, grace)
    _write_out(text, args.out)
    return 0


def cmd_range(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    end = _parse_date(args.to, cfg)
    start = _parse_date(args.since, cfg) if args.since else end - dt.timedelta(days=int(args.days) - 1)
    store = Store(cfg.db_path)
    try:
        days, rows = summarize_range(
            store, start, end, cfg.rules, cfg.schedule, cfg.schedule.grace_minutes
        )
    finally:
        store.close()
    if args.format == "csv":
        text = render_csv(days)
    elif args.format == "json":
        text = render_json(days)
    else:
        text = render_range_text(start, end, rows, days, cfg.schedule.grace_minutes)
    _write_out(text, args.out)
    return 0


def cmd_events(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    day = _parse_date(args.date, cfg)
    store = Store(cfg.db_path)
    try:
        rows = store.events(day, args.camera)
        for row in rows:
            ts = dt.datetime.fromisoformat(row["ts"]).strftime("%H:%M:%S")
            snap = f"  {row['snapshot']}" if row["snapshot"] else ""
            print(f"{ts}  {row['camera']:<14}{row['kind']:<12}{row['meta']}{snap}")
        if not rows:
            print(f"no events for {day.isoformat()}")
    finally:
        store.close()
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    keep = args.days if args.days is not None else cfg.storage.retention_days
    cutoff = day_of(dt.datetime.now(tz=cfg.schedule.tz), cfg.schedule.day_start_hour) - dt.timedelta(
        days=keep
    )
    store = Store(cfg.db_path)
    try:
        counts = store.prune(cutoff)
    finally:
        store.close()
    removed = 0
    snap_root = cfg.snapshot_path
    if snap_root.exists():
        for child in sorted(snap_root.iterdir()):
            if not child.is_dir() or child.name == "setup":
                continue
            try:
                if dt.date.fromisoformat(child.name) < cutoff:
                    for f in child.glob("*"):
                        f.unlink()
                        removed += 1
                    child.rmdir()
            except ValueError:
                continue
    print(f"pruned before {cutoff.isoformat()}: {counts}, snapshots removed: {removed}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="crewclock",
        description="Log when the crew actually starts work, from your camera feeds.",
    )
    p.add_argument("--version", action="version", version=f"crewclock {__version__}")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("-c", "--config", default="config.yaml", help="path to config.yaml")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "-c", "--config", default=argparse.SUPPRESS, help="path to config.yaml"
    )
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("init", parents=[common], help="write a starter config.yaml")
    sp.add_argument("--force", action="store_true")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("doctor", parents=[common], help="validate config, detector and cameras")
    sp.add_argument("--probe", action="store_true", help="also pull one frame per camera")
    sp.add_argument("--timeout", type=float, default=20.0)
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("snapshot", parents=[common], help="save a frame per camera with zones drawn on")
    sp.add_argument("--camera")
    sp.add_argument("--timeout", type=float, default=20.0)
    sp.set_defaults(func=cmd_snapshot)

    sp = sub.add_parser("zone-tool", parents=[common], help="generate an HTML page for drawing zones")
    sp.add_argument("--camera")
    sp.add_argument("--url", help="draw zones for a url that is not in the config yet")
    sp.add_argument("--name", help="camera name to use with --url")
    sp.add_argument("--rotate", type=int, default=0)
    sp.add_argument("--timeout", type=float, default=20.0)
    sp.set_defaults(func=cmd_zone_tool)

    sp = sub.add_parser("run", parents=[common], help="watch the cameras and log start times")
    sp.add_argument("--duration", type=float, help="stop after N seconds (default: run forever)")
    sp.add_argument(
        "--replay-base",
        help="treat file sources as recorded footage starting at this time, e.g. 2026-12-05T04:00",
    )
    sp.add_argument("--realtime", action="store_true", help="replay files at wall-clock speed")
    sp.add_argument("--print-status", action="store_true")
    sp.add_argument("--no-signals", action="store_true", help=argparse.SUPPRESS)
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("report", parents=[common], help="start times for one day")
    sp.add_argument("date", nargs="?", default="today", help="YYYY-MM-DD | today | yesterday")
    sp.add_argument("--camera")
    sp.add_argument("--format", choices=("text", "csv", "json", "html"), default="text")
    sp.add_argument("--out")
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("range", parents=[common], help="summary across several days")
    sp.add_argument("--since", help="first day (YYYY-MM-DD)")
    sp.add_argument("--to", default="today")
    sp.add_argument("--days", type=int, default=7)
    sp.add_argument("--format", choices=("text", "csv", "json"), default="text")
    sp.add_argument("--out")
    sp.set_defaults(func=cmd_range)

    sp = sub.add_parser("events", parents=[common], help="raw event log for a day")
    sp.add_argument("date", nargs="?", default="today")
    sp.add_argument("--camera")
    sp.set_defaults(func=cmd_events)

    sp = sub.add_parser("prune", parents=[common], help="delete old samples, events and snapshots")
    sp.add_argument("--days", type=int, help="keep this many days (default: storage.retention_days)")
    sp.set_defaults(func=cmd_prune)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _log_setup(args.verbose)
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except FileNotFoundError as exc:
        print(f"not found: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
