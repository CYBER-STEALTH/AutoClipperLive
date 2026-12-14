"""Review page: watch each pending clip, then Approve, Approve & Upload, or Reject.
Approved clips move to output/approved/, rejected to output/rejected/.
With youtube.enabled, "Approve & Upload" posts the clip as a YouTube Short in the
background and the card shows its progress and link.
Standard library only; open http://localhost:8765 (add --lan to reach it from your phone)."""
from __future__ import annotations

import html
import json
import shutil
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>AutoClipper review</title><style>
body{{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:16px}}
h1{{font-size:20px}} .grid{{display:flex;flex-wrap:wrap;gap:16px}}
.card{{background:#1d1d1d;border-radius:12px;padding:10px;width:300px}}
video{{width:100%;border-radius:8px;background:#000;aspect-ratio:9/16}}
.meta{{font-size:13px;color:#aaa;margin:6px 0}} .t{{font-weight:600;font-size:14px}}
.st{{font-size:13px;margin:6px 0;padding:6px 8px;border-radius:6px;background:#262626}}
.ok-t{{color:#2ecc71}} .bad-t{{color:#e74c3c}} .warn-t{{color:#f1c40f}}
button{{border:0;border-radius:8px;padding:8px 12px;font-weight:600;cursor:pointer;margin:4px 6px 0 0}}
.ok{{background:#2ecc71}} .up{{background:#e62117;color:#fff}} .no{{background:#444;color:#fff}} a{{color:#8ab4f8}}
</style><h1>{heading} · <a href="/">pending ({n})</a> · <a href="/?show=approved">approved ({na})</a> · {uploads}</h1>
<div class=grid>{cards}</div>
<script>
async function act(id,a){{await fetch('/'+a+'/'+encodeURIComponent(id),{{method:'POST'}});
  if(a==='upload'){{location.href='/?show=approved'}} else document.getElementById(id).remove()}}
setTimeout(()=>{{if(document.querySelector('[data-uploading]'))location.reload()}},5000);
</script>"""


def _channel_cfg(cfg, name):
    if cfg is None:
        return None
    return {c.name.lower(): c for c in cfg.channels}.get((name or "").lower())


def _upload_status(folder: Path) -> str:
    from .youtube import read_json
    u = read_json(folder / "upload.json")
    state = u.get("state")
    if state == "uploading":
        return "<div class=st data-uploading>⏳ Uploading to YouTube...</div>"
    if state == "uploaded":
        warn = f"<div class=warn-t>⚠ {html.escape(u['warning'])}</div>" if u.get("warning") else ""
        return (f"<div class=st><span class=ok-t>✔ Uploaded</span> · "
                f"<a href=\"{html.escape(u['url'])}\" target=_blank>{html.escape(u['url'])}</a>{warn}</div>")
    if state in ("failed", "skipped"):
        return f"<div class=st><span class=bad-t>✖ {state.title()}:</span> {html.escape(u.get('reason', ''))}</div>"
    return ""


def make_handler(root: Path, cfg=None):
    yt_on = bool(cfg and cfg.youtube.enabled)

    def start_upload(folder: Path):
        from .youtube import upload_clip, write_json_atomic
        write_json_atomic(folder / "upload.json", {"state": "uploading"})
        threading.Thread(target=upload_clip, args=(folder, cfg), name="upload", daemon=True).start()

    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/?") or self.path == "/":
                show = "approved" if "show=approved" in self.path else "pending"
                body = self._page(show).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def do_POST(self):
            parts = self.path.strip("/").split("/", 1)
            if len(parts) == 2 and parts[0] in ("approve", "reject", "upload"):
                name = Path(unquote(parts[1])).name  # no path tricks
                src = root / "pending" / name
                approved = root / "approved" / name
                if parts[0] == "upload" and not yt_on:
                    self.send_response(400); self.end_headers(); return
                if src.is_dir():
                    dest = root / ("rejected" if parts[0] == "reject" else "approved")
                    dest.mkdir(exist_ok=True)
                    shutil.move(str(src), str(dest / name))
                    if parts[0] == "upload":
                        start_upload(dest / name)
                    self.send_response(204); self.end_headers(); return
                if parts[0] == "upload" and approved.is_dir():  # retry from the approved tab
                    start_upload(approved)
                    self.send_response(204); self.end_headers(); return
            self.send_response(404)
            self.end_headers()

        def _page(self, show: str) -> str:
            folder = root / show
            items = sorted((p for p in folder.glob("*") if (p / "clip.mp4").exists()),
                           key=lambda p: p.stat().st_mtime, reverse=True) if folder.exists() else []
            cards = []
            for p in items:
                try:
                    m = json.loads((p / "meta.json").read_text(encoding="utf-8"))
                except Exception:
                    m = {}
                ch = _channel_cfg(cfg, m.get("channel"))
                may_upload = yt_on and (ch is None or ch.upload)
                esc = html.escape(p.name)
                btns = ""
                if show == "pending":
                    btns = f"<button class=ok onclick=\"act('{esc}','approve')\">Approve</button>"
                    if may_upload:
                        btns += f"<button class=up onclick=\"act('{esc}','upload')\">Approve &amp; Upload</button>"
                    btns += f"<button class=no onclick=\"act('{esc}','reject')\">Reject</button>"
                elif may_upload:
                    from .youtube import read_json
                    state = read_json(p / "upload.json").get("state")
                    if state in (None, "failed", "skipped"):
                        label = "Upload" if state is None else "Retry upload"
                        btns = f"<button class=up onclick=\"act('{esc}','upload')\">{label}</button>"
                if yt_on and ch is not None and not ch.upload:
                    btns += "<div class=meta>Uploads off for this channel (upload: false)</div>"
                cards.append(
                    f"<div class=card id=\"{esc}\">"
                    f"<video src=\"/{show}/{quote(p.name)}/clip.mp4\" controls preload=metadata "
                    f"poster=\"/{show}/{quote(p.name)}/thumb.jpg\"></video>"
                    f"<div class=t>{html.escape(m.get('suggested_title', p.name))}</div>"
                    f"<div class=meta>{html.escape(m.get('channel', ''))} · {html.escape(str(m.get('clip_start', '')))}"
                    f" · score {m.get('score', '?')} · {html.escape(' '.join(m.get('reasons', [])))}</div>"
                    f"{_upload_status(p)}{btns}</div>")
            count = lambda d: len(list((root / d).glob("*"))) if (root / d).exists() else 0
            if yt_on:
                from .youtube import UploadLog
                done = UploadLog(root / "uploads.log").today()
                uploads = f"YouTube: {done}/{cfg.youtube.daily_limit} today"
            else:
                uploads = "YouTube uploads off"
            return PAGE.format(heading="Pending clips" if show == "pending" else "Approved clips",
                               n=count("pending"), na=count("approved"), uploads=uploads,
                               cards="".join(cards) or "<p>Nothing here yet.</p>")
    return H


def serve(output_dir: str, port: int = 8765, host: str = "127.0.0.1", cfg=None):
    root = Path(output_dir)
    (root / "pending").mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer((host, port), make_handler(root, cfg))
    print(f"Review clips at http://localhost:{port}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
