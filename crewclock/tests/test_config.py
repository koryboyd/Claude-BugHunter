import datetime as dt

import pytest

from crewclock.config import Camera, ConfigError, Schedule, Zone, day_of, load_config, parse_hhmm

GOOD = """
schedule:
  timezone: America/Chicago
  starts: {mon: "04:30", fri: "05:00"}
cameras:
  - name: yard
    url: rtsp://cam/1
    zones:
      - name: pad
        role: work
        points: [[0.1,0.6],[0.9,0.6],[0.9,0.95],[0.1,0.95]]
"""


def write(tmp_path, text):
    p = tmp_path / "config.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_load_good_config(tmp_path):
    cfg = load_config(write(tmp_path, GOOD))
    assert [c.name for c in cfg.cameras] == ["yard"]
    assert cfg.schedule.timezone == "America/Chicago"
    assert cfg.db_path == tmp_path / "crewclock.db"
    assert cfg.detector.tracker == "centroid"


def test_missing_work_zone_rejected(tmp_path):
    bad = GOOD.replace("role: work", "role: muster")
    with pytest.raises(ConfigError, match="work"):
        load_config(write(tmp_path, bad))


def test_unknown_key_rejected(tmp_path):
    bad = GOOD + "\nrules:\n  bogus: 1\n"
    with pytest.raises(ConfigError, match="unknown keys"):
        load_config(write(tmp_path, bad))


def test_bad_timezone_rejected(tmp_path):
    bad = GOOD.replace("America/Chicago", "Mars/Olympus")
    with pytest.raises(ConfigError, match="timezone"):
        load_config(write(tmp_path, bad))


def test_points_must_be_normalised(tmp_path):
    bad = GOOD.replace("[0.9,0.95]", "[90,95]")
    with pytest.raises(ConfigError, match="normalised"):
        load_config(write(tmp_path, bad))


def test_zone_needs_three_points(tmp_path):
    bad = GOOD.replace("[[0.1,0.6],[0.9,0.6],[0.9,0.95],[0.1,0.95]]", "[[0.1,0.6],[0.9,0.6]]")
    with pytest.raises(ConfigError, match="3 points"):
        load_config(write(tmp_path, bad))


def test_scheduled_start_per_weekday():
    s = Schedule(timezone="America/Chicago", starts={"mon": "04:30"})
    monday = dt.date(2026, 12, 7)
    assert s.scheduled_start(monday).strftime("%H:%M") == "04:30"
    assert s.scheduled_start(dt.date(2026, 12, 8)) is None
    assert s.scheduled_start(dt.date(2026, 12, 8), "06:15").strftime("%H:%M") == "06:15"


def test_day_of_uses_day_start_hour():
    assert day_of(dt.datetime(2026, 12, 5, 1, 30), 2) == dt.date(2026, 12, 4)
    assert day_of(dt.datetime(2026, 12, 5, 4, 30), 2) == dt.date(2026, 12, 5)


def test_parse_hhmm_rejects_junk():
    with pytest.raises(ConfigError):
        parse_hhmm("25:00", "x")
    with pytest.raises(ConfigError):
        parse_hhmm("abc", "x")


def test_duplicate_zone_names_rejected():
    cam = Camera(
        name="yard",
        url="rtsp://x",
        zones=[
            Zone("a", "work", [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]),
            Zone("a", "muster", [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]),
        ],
    )
    with pytest.raises(ConfigError, match="duplicate zone"):
        cam.validate()
