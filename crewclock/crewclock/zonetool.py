from __future__ import annotations

import base64
import datetime as dt
import json
from pathlib import Path

import cv2
import numpy as np

HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>crewclock zones — __CAMERA__</title>
<style>
body{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;margin:1rem;background:#111;color:#eee}
h1{font-size:1rem;margin:0 0 .5rem}
#wrap{position:relative;display:inline-block;max-width:100%}
canvas{border:1px solid #444;max-width:100%;cursor:crosshair}
.row{margin:.5rem 0;display:flex;gap:.5rem;align-items:center;flex-wrap:wrap}
button{background:#2b6cb0;color:#fff;border:0;padding:.4rem .7rem;border-radius:4px;cursor:pointer}
button.secondary{background:#444}
input,select{background:#222;color:#eee;border:1px solid #444;border-radius:4px;padding:.3rem}
pre{background:#000;border:1px solid #333;padding:.75rem;white-space:pre;overflow:auto;max-height:40vh}
small{color:#9aa}
</style></head><body>
<h1>__CAMERA__ — click the ground where the crew works, then Close zone</h1>
<div class="row">
  <label>zone name <input id="zname" value="work_area"></label>
  <label>role
    <select id="zrole">
      <option value="work">work (boots on, counts as started)</option>
      <option value="muster">muster (yard, truck, gate — arrival only)</option>
      <option value="break">break (smoko, lunch — not worked time)</option>
    </select>
  </label>
  <label>min people <input id="zmin" type="number" value="1" min="1" style="width:4rem"></label>
  <button onclick="closeZone()">Close zone</button>
  <button class="secondary" onclick="undo()">Undo point</button>
  <button class="secondary" onclick="reset()">Clear all</button>
  <button onclick="copyYaml()">Copy YAML</button>
</div>
<div id="wrap"><canvas id="c"></canvas></div>
<p><small>Trace where feet land, not where heads are. 3+ points per zone. Normalised coordinates, so it survives a resolution change.</small></p>
<pre id="out"></pre>
<script>
const img = new Image();
img.src = "data:image/jpeg;base64,__IMAGE__";
const camera = __CAMERA_JSON__;
const url = __URL_JSON__;
const rotate = __ROTATE__;
const c = document.getElementById('c'), ctx = c.getContext('2d');
let pts = [], zones = [];
const COLORS = {work:'#3cc83c', muster:'#f0b428', break:'#a0a0a0'};
img.onload = () => { c.width = img.width; c.height = img.height; draw(); };
c.addEventListener('click', e => {
  const r = c.getBoundingClientRect();
  pts.push([ (e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height ]);
  draw();
});
function poly(points, color, label, fill) {
  if (!points.length) return;
  ctx.beginPath();
  points.forEach((p, i) => { const x = p[0]*c.width, y = p[1]*c.height; i ? ctx.lineTo(x,y) : ctx.moveTo(x,y); });
  if (fill) { ctx.closePath(); ctx.fillStyle = color + '33'; ctx.fill(); }
  ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.stroke();
  points.forEach(p => { ctx.fillStyle = color; ctx.beginPath(); ctx.arc(p[0]*c.width, p[1]*c.height, 4, 0, 7); ctx.fill(); });
  if (label) { ctx.fillStyle = color; ctx.font = '16px sans-serif';
    ctx.fillText(label, points[0][0]*c.width + 6, points[0][1]*c.height - 6); }
}
function draw() {
  ctx.drawImage(img, 0, 0);
  zones.forEach(z => poly(z.points, COLORS[z.role] || '#fff', z.name + ' [' + z.role + ']', true));
  poly(pts, '#ff4d4d', '', false);
  render();
}
function closeZone() {
  if (pts.length < 3) { alert('need at least 3 points'); return; }
  zones.push({ name: document.getElementById('zname').value.trim() || ('zone' + (zones.length+1)),
               role: document.getElementById('zrole').value,
               min_people: parseInt(document.getElementById('zmin').value || '1', 10),
               points: pts.map(p => [ +p[0].toFixed(4), +p[1].toFixed(4) ]) });
  pts = []; draw();
}
function undo() { pts.pop(); draw(); }
function reset() { pts = []; zones = []; draw(); }
function yaml() {
  let s = 'cameras:\\n  - name: ' + camera + '\\n    url: "' + url + '"\\n';
  if (rotate) s += '    rotate: ' + rotate + '\\n';
  s += '    zones:\\n';
  zones.forEach(z => {
    s += '      - name: ' + z.name + '\\n        role: ' + z.role + '\\n';
    if (z.min_people > 1) s += '        min_people: ' + z.min_people + '\\n';
    s += '        points:\\n';
    z.points.forEach(p => { s += '          - [' + p[0] + ', ' + p[1] + ']\\n'; });
  });
  return s;
}
function render() { document.getElementById('out').textContent = zones.length ? yaml() : '(no zones yet)'; }
function copyYaml() { navigator.clipboard.writeText(yaml()).then(() => alert('YAML copied')); }
</script></body></html>
"""


def write_zone_tool(
    out_dir: Path, camera_name: str, url: str, frame: np.ndarray, rotate: int = 0
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    jpg_path = out_dir / f"{camera_name}_{stamp}.jpg"
    cv2.imwrite(str(jpg_path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if not ok:
        raise RuntimeError("failed to encode frame")
    page = (
        HTML.replace("__IMAGE__", base64.b64encode(buf.tobytes()).decode("ascii"))
        .replace("__CAMERA_JSON__", json.dumps(camera_name))
        .replace("__URL_JSON__", json.dumps(url))
        .replace("__ROTATE__", str(int(rotate)))
        .replace("__CAMERA__", camera_name)
    )
    html_path = out_dir / f"{camera_name}_zones_{stamp}.html"
    html_path.write_text(page, encoding="utf-8")
    return html_path, jpg_path
