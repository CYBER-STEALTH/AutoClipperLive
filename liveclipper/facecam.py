"""Facecam finder: drag a box over the streamer's webcam and get facecam: [x, y, w, h].

Grabs a few frames from a stream link (live or past), a video file, or a config.yaml
channel, opens http://localhost:8766, and lets you draw the box. It shows the numbers,
previews the facecam / facecam_bottom / pip layouts with that box, and can write the
box (and layout) straight into the channel's entry in config.yaml.
Standard library + ffmpeg + yt-dlp only.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional

from .config import Channel, Config

log = logging.getLogger(__name__)
FF = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]


# ---------------------------------------------------------------- frames
def direct_url(url: str, height: int = 720) -> str:
    """Media URL ffmpeg can read (yt-dlp -g). Works for live and past streams."""
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "-g", "--no-warnings", "-f",
                        f"bv*[height<={height}]/b[height<={height}]/bv*/b", url],
                       capture_output=True, text=True, timeout=120)
    lines = [l for l in r.stdout.splitlines() if l.startswith("http")]
    if r.returncode != 0 or not lines:
        raise RuntimeError((r.stderr or "yt-dlp found no video").strip().splitlines()[-1])
    return lines[0]


def grab_frames(src: str, out: Path, n: int = 6) -> List[Path]:
    """n frames spread over a video / past stream, or n frames over ~n*7 s of a live stream."""
    from .offline import probe_duration
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("frame_*.jpg"):
        old.unlink()
    try:
        dur = probe_duration(src) if not src.startswith("http") else _probe_url(src)
    except Exception:
        dur = 0.0
    frames: List[Path] = []
    if dur > 30:
        for i in range(n):
            t = dur * (0.1 + 0.8 * i / max(1, n - 1))
            f = out / f"frame_{i + 1}.jpg"
            subprocess.run(FF + ["-ss", f"{t:.1f}", "-i", src, "-frames:v", "1", "-q:v", "3", str(f)],
                           capture_output=True, timeout=120)
            if f.exists():
                frames.append(f)
    else:  # live (or very short): sample the next ~40 s
        log.info("live stream: sampling frames for about %d seconds...", n * 7)
        subprocess.run(FF + ["-i", src, "-t", str(n * 7), "-vf", "fps=1/7", "-q:v", "3",
                             str(out / "frame_%d.jpg")], capture_output=True, timeout=n * 7 + 120)
        frames = sorted(out.glob("frame_*.jpg"), key=lambda p: int(p.stem.split("_")[1]))[:n]
    if not frames:
        raise RuntimeError("could not grab any frame from the video")
    return frames


def _probe_url(url: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", url],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(json.loads(r.stdout or "{}").get("format", {}).get("duration") or 0)
    except ValueError:
        return 0.0


def resolve(cfg: Config, source: Optional[str], name: Optional[str]):
    """-> (video source for ffmpeg, Channel or None, human label)."""
    known = {c.name.lower(): c for c in cfg.channels}
    ch = known.get((name or "").lower())
    if source and source.lower() in known and not Path(source).exists():
        ch, source = known[source.lower()], None
    if source and Path(source).exists():
        return str(Path(source).resolve()), ch, Path(source).name
    if source:  # a link: live or past stream
        return direct_url(source), ch, source
    if not ch:
        raise SystemExit("Give a stream link, a video file, or a channel name from config.yaml.")
    try:  # live right now?
        return direct_url(ch.stream_url()), ch, f"{ch.name} (live)"
    except Exception:
        from .past import list_past
        vids = list_past(ch, 1)
        if not vids:
            raise SystemExit(f"{ch.name} is not live and has no past streams to grab frames from.")
        log.info("%s is not live - using its last stream: %s", ch.name, vids[0]["title"])
        return direct_url(vids[0]["url"]), ch, f"{ch.name}: {vids[0]['title']}"


# ---------------------------------------------------------------- config.yaml
def save_to_config(path: Path, channel: str, box: List[float], layout: Optional[str]) -> str:
    """Write facecam (and layout) into the channel's block, keeping every other line and comment."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    start = next((i for i, l in enumerate(lines)
                  if re.match(rf"\s*-\s*name:\s*['\"]?{re.escape(channel)}['\"]?\s*(#.*)?$", l, re.I)), None)
    if start is None:
        raise ValueError(f"channel '{channel}' not found in {path}")
    item_indent = len(lines[start]) - len(lines[start].lstrip())
    key_indent = " " * (item_indent + 2)
    end = start + 1
    while end < len(lines):
        l = lines[end]
        ind = len(l) - len(l.lstrip())
        if l.strip() and not l.lstrip().startswith("#") and ind <= item_indent:
            break
        end += 1
    shutil.copy(path, path.with_suffix(".yaml.bak"))
    vals = ", ".join(f"{v:.3f}" for v in box)
    cam_line = f"{key_indent}facecam: [{vals}]   # webcam box, set with facecam finder\n"

    def put(key: str, new_line: str, after: str = "name"):
        nonlocal end
        for i in range(start, end):
            if re.match(rf"\s*{key}:", lines[i]) and i != start:
                lines[i] = new_line
                return
        anchor = start
        for i in range(start, end):
            if re.match(rf"\s*(-\s*)?{after}:", lines[i]):
                anchor = i
        lines.insert(anchor + 1, new_line)
        end += 1

    if layout:
        put("layout", f"{key_indent}layout: {layout}\n")
    put("facecam", cam_line, after="layout")
    path.write_text("".join(lines), encoding="utf-8")
    return cam_line.strip()


# ---------------------------------------------------------------- preview
def preview(frame: Path, box: List[float], out: Path, cfg: Config) -> List[str]:
    from .render import layout_filter
    W, H = cfg.render.width, cfg.render.height
    made = []
    for name in ("facecam", "facecam_bottom", "pip"):
        graph, cap_y = layout_filter(name, W, H, box)
        graph = (graph[:-3] + f"[pre];[pre]drawbox=x=120:y={cap_y - 4}:w={W - 240}:h=8:"
                 f"color=white@0.8:t=fill,scale=360:-2[v]")
        png = out / f"preview_{name}.png"
        r = subprocess.run(FF + ["-i", str(frame), "-frames:v", "1", "-filter_complex", graph,
                                 "-map", "[v]", str(png)], capture_output=True)
        if r.returncode == 0:
            made.append(png.name)
    return made


# ---------------------------------------------------------------- page
PAGE = r"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Facecam finder</title><style>
body{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:14px}
h1{font-size:19px;margin:0 0 4px} .sub{color:#999;font-size:13px;margin-bottom:10px}
#thumbs{display:flex;gap:8px;overflow-x:auto;margin-bottom:10px} #thumbs img{height:70px;border-radius:6px;cursor:pointer;opacity:.6;border:2px solid transparent}
#thumbs img.on{opacity:1;border-color:#f1c40f}
#wrap{position:relative;display:inline-block;max-width:100%;touch-action:none;user-select:none;cursor:crosshair}
#frame{display:block;max-width:100%;max-height:72vh;border-radius:6px}
#box{position:absolute;border:2px solid #f1c40f;background:rgba(241,196,15,.12);cursor:move;display:none;box-shadow:0 0 0 9999px rgba(0,0,0,.45)}
#box i{position:absolute;width:14px;height:14px;background:#f1c40f;border-radius:3px}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:10px 0}
input[type=number]{width:76px;background:#222;color:#eee;border:1px solid #444;border-radius:6px;padding:6px}
select{background:#222;color:#eee;border:1px solid #444;border-radius:6px;padding:6px}
code{background:#222;padding:8px 10px;border-radius:6px;font-size:15px;display:inline-block}
button{border:0;border-radius:8px;padding:9px 14px;font-weight:600;cursor:pointer;background:#444;color:#fff}
.y{background:#f1c40f;color:#111} .g{background:#2ecc71;color:#111}
#prev{display:flex;gap:12px;flex-wrap:wrap;margin-top:8px} #prev figure{margin:0;text-align:center;font-size:13px;color:#aaa}
#prev img{width:200px;border-radius:8px} #msg{font-size:14px;margin-left:6px}
</style>
<h1>Facecam finder</h1><div class=sub id=src></div>
<div id=thumbs></div>
<div class=sub>Pick a frame where the webcam is clearly visible, then drag a box over it (drag inside to move, yellow corner to resize).</div>
<div id=wrap><img id=frame draggable=false><div id=box><i style="right:-8px;bottom:-8px;cursor:nwse-resize" data-h=se></i><i style="left:-8px;top:-8px;cursor:nwse-resize" data-h=nw></i><i style="right:-8px;top:-8px;cursor:nesw-resize" data-h=ne></i><i style="left:-8px;bottom:-8px;cursor:nesw-resize" data-h=sw></i></div></div>
<div class=row>x <input type=number id=x step=0.001 min=0 max=1> y <input type=number id=y step=0.001 min=0 max=1>
 w <input type=number id=w step=0.001 min=0 max=1> h <input type=number id=h step=0.001 min=0 max=1>
 <span class=sub id=px></span></div>
<div class=row><code id=yaml>facecam: [ ]</code><button onclick="copyYaml()">Copy</button></div>
<div class=row><button class=y onclick="doPreview()">Preview layouts</button>
 <span id=saveArea>channel <select id=chan></select> layout <select id=lay><option value="">keep current</option><option>facecam</option><option>facecam_bottom</option><option>pip</option></select>
 <button class=g onclick="save()">Save to config.yaml</button></span><span id=msg></span></div>
<div id=prev></div>
<script>
let S, cur=0, B=null; const $=id=>document.getElementById(id), img=$('frame'), box=$('box');
async function load(){S=await (await fetch('/state')).json(); $('src').textContent='Source: '+S.label+'  ·  '+S.frames.length+' frames';
 $('thumbs').innerHTML=S.frames.map((f,i)=>`<img src="/f/${f}?t=${S.t}" onclick="pick(${i})">`).join('');
 $('chan').innerHTML=S.channels.map(c=>`<option ${c===S.channel?'selected':''}>${c}</option>`).join('');
 if(!S.channels.length) $('saveArea').style.display='none';
 if(S.box) B=S.box.slice(); pick(0)}
function pick(i){cur=i; [...$('thumbs').children].forEach((e,j)=>e.className=j===i?'on':''); img.src='/f/'+S.frames[i]+'?t='+S.t; img.onload=draw}
function clamp(v){return Math.min(1,Math.max(0,v))}
function draw(){if(!B){box.style.display='none';return} const W=img.clientWidth,H=img.clientHeight;
 box.style.display='block'; box.style.left=B[0]*W+'px'; box.style.top=B[1]*H+'px'; box.style.width=B[2]*W+'px'; box.style.height=B[3]*H+'px';
 ['x','y','w','h'].forEach((k,i)=>{if(document.activeElement!==$(k))$(k).value=B[i].toFixed(3)});
 $('yaml').textContent='facecam: ['+B.map(v=>v.toFixed(3)).join(', ')+']';
 $('px').textContent=img.naturalWidth?`= ${Math.round(B[0]*img.naturalWidth)},${Math.round(B[1]*img.naturalHeight)} ${Math.round(B[2]*img.naturalWidth)}×${Math.round(B[3]*img.naturalHeight)} px of ${img.naturalWidth}×${img.naturalHeight}`:''}
['x','y','w','h'].forEach((k,i)=>$(k).oninput=()=>{B=B||[0,0,.2,.2]; B[i]=clamp(+$(k).value||0); draw()});
let drag=null;
$('wrap').onpointerdown=e=>{const r=img.getBoundingClientRect(), px=(e.clientX-r.left)/r.width, py=(e.clientY-r.top)/r.height;
 const h=e.target.dataset.h; $('wrap').setPointerCapture(e.pointerId);
 if(h) drag={mode:h,start:B.slice(),px,py}; else if(e.target===box) drag={mode:'move',start:B.slice(),px,py};
 else {B=[px,py,0,0]; drag={mode:'new',ox:px,oy:py}} draw()};
$('wrap').onpointermove=e=>{if(!drag)return; const r=img.getBoundingClientRect(), px=clamp((e.clientX-r.left)/r.width), py=clamp((e.clientY-r.top)/r.height);
 if(drag.mode==='new'){B=[Math.min(px,drag.ox),Math.min(py,drag.oy),Math.abs(px-drag.ox),Math.abs(py-drag.oy)]}
 else if(drag.mode==='move'){const s=drag.start; B=[clamp(s[0]+px-drag.px),clamp(s[1]+py-drag.py),s[2],s[3]]; B[0]=Math.min(B[0],1-B[2]); B[1]=Math.min(B[1],1-B[3])}
 else {let [x,y,w,h]=drag.start, x2=x+w, y2=y+h; if(drag.mode.includes('e'))x2=px; if(drag.mode.includes('w'))x=px; if(drag.mode.includes('s'))y2=py; if(drag.mode.includes('n'))y=py;
  B=[Math.min(x,x2),Math.min(y,y2),Math.abs(x2-x),Math.abs(y2-y)]} draw()};
$('wrap').onpointerup=()=>{drag=null; if(B&&(B[2]<.01||B[3]<.01))B=null; draw()};
window.onresize=draw;
function copyYaml(){navigator.clipboard.writeText($('yaml').textContent); msg('Copied')}
function msg(t,c){$('msg').textContent=t; $('msg').style.color=c||'#aaa'}
async function post(u,d){const r=await fetch(u,{method:'POST',body:JSON.stringify(d)}); return [r.ok, await r.json()]}
async function doPreview(){if(!B)return msg('Draw a box first','#e74c3c'); msg('Rendering previews...');
 const [ok,j]=await post('/preview',{frame:cur,box:B}); if(!ok)return msg(j.error,'#e74c3c'); msg('');
 $('prev').innerHTML=j.files.map(f=>`<figure><img src="/f/${f}?t=${Date.now()}"><figcaption>${f.replace('preview_','').replace('.png','')}</figcaption></figure>`).join('')}
async function save(){if(!B)return msg('Draw a box first','#e74c3c'); const [ok,j]=await post('/save',{channel:$('chan').value,layout:$('lay').value,box:B});
 msg(ok?'Saved: '+j.line+'  (backup: config.yaml.bak)':j.error, ok?'#2ecc71':'#e74c3c')}
load();
</script>"""


def serve(cfg: Config, config_path: Path, source: Optional[str], name: Optional[str], frames: int = 6,
          port: int = 8766, host: str = "127.0.0.1", open_browser: bool = True) -> None:
    src, ch, label = resolve(cfg, source, name)
    work = Path(cfg.output_dir) / "facecam" / re.sub(r"[^A-Za-z0-9_-]+", "_", (ch.name if ch else "video"))
    log.info("grabbing %d frames from %s ...", frames, label)
    shots = grab_frames(src, work, frames)
    state = {"label": label, "frames": [p.name for p in shots], "t": int(time.time()),
             "channel": ch.name if ch else (cfg.channels[0].name if cfg.channels else None),
             "channels": [c.name for c in cfg.channels], "box": (ch.facecam if ch and ch.facecam else None)}

    class H(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/state":
                self._json(state)
            elif self.path.startswith("/f/"):
                f = work / Path(self.path[3:].split("?")[0]).name
                if not f.exists():
                    return self.send_error(404)
                data = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png" if f.suffix == ".png" else "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_error(404)

        def do_POST(self):
            try:
                data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                box = [max(0.0, min(1.0, float(v))) for v in data.get("box") or []]
                if len(box) != 4 or box[2] < 0.01 or box[3] < 0.01:
                    return self._json({"error": "draw a box first"}, 400)
                if self.path == "/preview":
                    frame = work / state["frames"][int(data.get("frame") or 0)]
                    self._json({"files": preview(frame, box, work, cfg)})
                elif self.path == "/save":
                    line = save_to_config(config_path, data["channel"], box, data.get("layout") or None)
                    for c in cfg.channels:
                        if c.name == data["channel"]:
                            c.facecam = box
                            if data.get("layout"):
                                c.layout = data["layout"]
                    log.info("saved %s for %s", line, data["channel"])
                    self._json({"line": line})
                else:
                    self.send_error(404)
            except Exception as e:
                self._json({"error": str(e)}, 400)

    srv = ThreadingHTTPServer((host, port), H)
    url = f"http://localhost:{port}"
    print(f"Facecam finder: {url}   (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
