# crewclock

Watches the cameras you already have and logs **when the crew actually starts work** — boots on the ground,
in the work area, moving — not when the first truck rolls through the gate. Writes a timestamped log, a
daily sheet (text / CSV / JSON / HTML) and an annotated snapshot for every transition it records, so a
"4:30 start" that really began at 5:07 is visible and evidenced.

It counts people in zones you draw. It does **not** identify anybody: no faces, no names, no biometrics —
anonymous person counts and anonymous short-lived track numbers only.

## Before you run it

Camera monitoring of staff is regulated nearly everywhere (US state law, UK/EU GDPR + works-council rules,
AU surveillance acts). Two things keep this boring and usable: tell the crew in writing that the cameras are
being used for start-time logging, and treat the output as a prompt to go look, not as a pay deduction on its
own. `NOTICE-WORKERS.md` is a template notice. Pair the log with the timesheet or badge data before anything
goes near somebody's pay — crewclock tells you *the work area was occupied and busy at 05:07*, not *who* was
in it.

## Install

```bash
git clone <your-repo> crewclock && cd crewclock
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
```

Python 3.10+. CPU is fine: one frame per second per camera on a 4-core box is roughly 10 % CPU per feed with
the default `yolo26n` model. First run downloads the model (~5 MB).

## Quick start

```bash
crewclock init                      # writes config.yaml
$EDITOR config.yaml                 # put your RTSP urls in
crewclock zone-tool                 # grabs a frame per camera, writes an HTML page
# open the HTML page, click round the work area, pick the role, press "Close zone",
# copy the YAML it prints into config.yaml
crewclock doctor --probe            # config + model + one frame per camera
crewclock run                       # watch (Ctrl-C to stop, or run it under systemd)
```

Then, any time:

```bash
crewclock report today
crewclock report yesterday --format html --out /srv/www/crew.html
crewclock range --days 14
crewclock events yesterday
```

```
Crew start log — 2026-12-04 (Fri)

camera              sched   arrived   started            status       end  worked  break  peak
----------------------------------------------------------------------------------------------
yard             04:30:00  04:10:00  05:02:00         LATE +32m  06:59:50   2.49h    20m     2

  yard breaks: 05:59:50-06:20:00 (20m)
```

## Zones

Each camera gets one or more polygons, in normalised coordinates, each with a role:

| role | meaning |
| --- | --- |
| `work` | boots-on area. Sustained, *moving* presence here is what sets the start time. |
| `muster` | car park, gate, smoko hut, truck. Presence here is **arrival** only — never a start. |
| `break` | lunch room / designated break area. Not counted as work. |

Trace where **feet** land, not where heads are: a person is placed by the bottom-centre of their box, so a
tall figure standing just outside the line is not counted in. `min_people: 2` on a zone means it only counts
as occupied with two or more people in it (useful for a two-man crew rule).

## How "started work" is decided

Per camera, once a day (the day runs from `day_start_hour`, default 02:00, so an early shift stays on one day):

1. **ARRIVAL** — first sustained sighting anywhere on site (`arrival_hold_s`, default 10 s).
2. **WORK_START** — the work zone stays occupied for `start_hold_s` (default 120 s) in at least
   `presence_ratio` (70 %) of the samples, **and**, when `require_activity` is on, people in it are actually
   moving (`activity_px_per_s`, normalised so distance from the camera does not matter). The timestamp is
   backdated to the beginning of that run, so the two-minute confirmation does not cost anyone two minutes —
   but never backdated into a period where someone was just standing still in frame.
3. **BREAK_START / BREAK_END** — zone empty longer than `break_gap_s` (10 min), then occupied again.
4. **WORK_END** — zone empty longer than `end_gap_s` (30 min); timestamped at the last sighting.
5. **RETURN** — people come back after an end was called.

Tuning, in `rules:`

| setting | default | raise it when | lower it when |
| --- | --- | --- | --- |
| `start_hold_s` | 120 | someone walking through trips a start | starts are logged minutes late |
| `presence_ratio` | 0.7 | detections flicker and the start fires early | the crew keeps stepping out of frame |
| `require_activity` | true | — | work in this zone is genuinely static (a bench, a booth) |
| `activity_px_per_s` | 4.0 | camera shake or compression noise reads as movement | slow close-up work reads as standing still |
| `break_gap_s` | 600 | people disappear behind a vehicle a lot | you want short absences off the clock |
| `end_gap_s` | 1800 | the crew leaves the frame mid-shift | the day should close sooner |
| `sample_interval_s` | 1.0 | CPU is tight (try 2–5 s) | you need second-accurate timing |

## Reports

`report` recomputes the day from the stored samples rather than trusting the live run, so a restart,
a crash or a camera dropout mid-shift cannot leave a half-written day — and changing a threshold and
re-running `report` re-derives history under the new rule.

- `--format text|csv|json|html`, `--out FILE`
- `range --days 14` / `range --since 2026-12-01 --to 2026-12-14` for "how late, how often"
- `events DATE` for the raw audit trail, with the snapshot path for each transition
- `status.json` is rewritten every two seconds while `run` is going — a live view of each camera

Minutes are reported two ways: **worked** (sum of occupied stretches, breaks removed) and **on site**
(first to last sighting). Days where coverage was lost are flagged with `no coverage` minutes, so an
offline camera never silently reads as "nobody showed up".

## Recorded footage

Point a camera's `url` at a file and give a start time, and crewclock treats the recording as if it were live
at those timestamps — good for backfilling from NVR exports, or for tuning the thresholds against a morning
you already know the truth about:

```bash
crewclock run --replay-base 2026-12-04T04:00:00     # files run as fast as the CPU allows
crewclock run --replay-base 2026-12-04T04:00:00 --realtime
```

## Running it for real

```bash
sudo cp examples/crewclock.service /etc/systemd/system/
sudo systemctl enable --now crewclock
```

`examples/daily-report.sh` mails yesterday's sheet from cron. `crewclock prune` drops samples, events and
snapshots older than `retention_days` (default 60) — run it weekly.

## Accuracy and limits

- A person is a person: the log says *the work area was busy*, not who was in it. Per-person hours need a
  badge, a clock-in or a manual check — deliberately, both for the law and because faces at 4 a.m. in the
  rain are not reliable.
- Dark, wet, backlit or heavily compressed feeds lose detections. Check a morning's snapshots before
  trusting the numbers; raise `conf` if you get false positives, lower it if people are missed.
- A zone that includes the car park, or a camera that sees the road, will log the public as the crew.
- IR cut-over at dawn, wipers, spider webs on the lens and auto-exposure hunting all cause flicker;
  `presence_ratio` is what absorbs it.
- One camera, one story. Two cameras on the same crew produce two independent logs; read them together.

## Data it keeps

SQLite (`crewclock.db`): one row per analysed second in which anyone was visible (counts only, no images),
a heartbeat row each minute otherwise, and one row per logged transition. JPEG snapshots only at transitions,
only if `storage.snapshots` is on. No video is recorded or re-encoded. Everything older than
`retention_days` goes when you run `prune`.

## Troubleshooting

| symptom | fix |
| --- | --- |
| `cannot open stream` | test the url with `ffplay`; use the camera's sub-stream (640×480 is plenty) |
| stream opens, stalls after minutes | the sub-stream is usually more stable; crewclock reconnects with backoff and logs it |
| CPU pinned | raise `sample_interval_s` to 2–5, or drop `imgsz` to 480 |
| nobody detected | people too small in frame — lower `min_box_height_frac`, zoom the camera, or use `yolo26s.pt` |
| start logged on a passer-by | shrink the work zone, raise `start_hold_s`, or set `min_people: 2` |
| no start logged though they were there | they were static: lower `activity_px_per_s`, or set `require_activity: false` |
| `lap` / tracker errors | the default `tracker: centroid` needs nothing extra; ByteTrack only suits ≥5 fps sampling |

## Tests

```bash
pip install -e '.[dev]' && pytest -q
```
