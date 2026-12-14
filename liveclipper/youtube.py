"""YouTube Shorts uploader: official YouTube Data API v3, plain `requests`, no extra packages.

One-time setup (see README): create a Google Cloud project, enable "YouTube Data API v3",
make an OAuth client of type "Desktop app", download its JSON as secrets/client_secret.json,
then run `run.bat youtube-login`. The login token is saved in secrets/youtube_token.json
and refreshed automatically.

Uploads are resumable and sent in chunks, so a dropped connection resumes where it
stopped instead of starting over (useful on slow home internet).
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets as pysecrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlencode, urlparse

import requests

log = logging.getLogger(__name__)

# overridable so the tests can point at a stand-in server
AUTH_URL = os.environ.get("AUTOCLIPPER_GOOGLE_AUTH", "https://accounts.google.com/o/oauth2/v2/auth")
TOKEN_URL = os.environ.get("AUTOCLIPPER_GOOGLE_TOKEN", "https://oauth2.googleapis.com/token")
API = os.environ.get("AUTOCLIPPER_YT_API", "https://www.googleapis.com")
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
CHUNK = 8 * 1024 * 1024  # 8 MB
_sleep = time.sleep      # retry back-off (patched to no-op in tests)


class YouTubeError(RuntimeError):
    pass


class YouTube:
    def __init__(self, secrets_dir: str | Path = "secrets"):
        self.dir = Path(secrets_dir)
        self.client_file = self.dir / "client_secret.json"
        self.token_file = self.dir / "youtube_token.json"
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ auth
    def _client(self) -> dict:
        if not self.client_file.exists():
            raise YouTubeError(f"{self.client_file} not found. Download your OAuth client "
                               "(type: Desktop app) from Google Cloud and save it there.")
        data = json.loads(self.client_file.read_text(encoding="utf-8"))
        return data.get("installed") or data.get("web") or data

    def logged_in(self) -> bool:
        return self.token_file.exists()

    def login(self, open_browser: bool = True, timeout: float = 300) -> dict:
        """Browser sign-in (OAuth for installed apps, with PKCE); saves a refresh token."""
        c = self._client()
        verifier = base64.urlsafe_b64encode(pysecrets.token_bytes(48)).rstrip(b"=").decode()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = pysecrets.token_urlsafe(16)
        result: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                q = parse_qs(urlparse(self.path).query)
                if q.get("state", [""])[0] == state:
                    result["code"] = q.get("code", [""])[0]
                    result["error"] = q.get("error", [""])[0]
                ok = bool(result.get("code"))
                body = ("<h2>AutoClipper is connected to YouTube. You can close this tab.</h2>" if ok
                        else "<h2>Sign-in did not complete. Close this tab and try again.</h2>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)

        srv = HTTPServer(("127.0.0.1", 0), Handler)
        redirect = f"http://127.0.0.1:{srv.server_port}"
        url = AUTH_URL + "?" + urlencode({
            "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code",
            "scope": SCOPES, "access_type": "offline", "prompt": "consent", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256"})
        self.last_auth_url = url
        print("Opening Google sign-in in your browser. If it doesn't open, visit:\n" + url)
        if open_browser:
            webbrowser.open(url)
        srv.timeout = 1
        end = time.time() + timeout
        while "code" not in result and time.time() < end:
            srv.handle_request()
        srv.server_close()
        if not result.get("code"):
            raise YouTubeError(f"sign-in failed or timed out ({result.get('error') or 'no response'})")
        r = requests.post(TOKEN_URL, timeout=30, data={
            "code": result["code"], "client_id": c["client_id"], "client_secret": c.get("client_secret", ""),
            "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier})
        if not r.ok:
            raise YouTubeError(f"token exchange failed: {r.status_code} {r.text[:300]}")
        tok = r.json()
        tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
        self.dir.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps(tok, indent=2), encoding="utf-8")
        return tok

    def _token(self) -> str:
        with self._lock:
            if not self.token_file.exists():
                raise YouTubeError("Not signed in to YouTube. Run: run.bat youtube-login")
            tok = json.loads(self.token_file.read_text(encoding="utf-8"))
            if time.time() < tok.get("expires_at", 0):
                return tok["access_token"]
            if not tok.get("refresh_token"):
                raise YouTubeError("YouTube sign-in expired. Run: run.bat youtube-login")
            c = self._client()
            r = requests.post(TOKEN_URL, timeout=30, data={
                "client_id": c["client_id"], "client_secret": c.get("client_secret", ""),
                "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
            if r.status_code in (400, 401):
                raise YouTubeError("YouTube sign-in expired or was revoked. Run: run.bat youtube-login "
                                   "(Google ends 'Testing' sign-ins after 7 days; see README).")
            r.raise_for_status()
            new = r.json()
            tok["access_token"] = new["access_token"]
            tok["expires_at"] = time.time() + int(new.get("expires_in", 3600)) - 60
            self.token_file.write_text(json.dumps(tok, indent=2), encoding="utf-8")
            return tok["access_token"]

    def _h(self) -> dict:
        return {"Authorization": f"Bearer {self._token()}"}

    # ---------------------------------------------------------------- upload
    def upload(self, video: Path, title: str, description: str, tags: list[str],
               privacy: str = "public", category: str = "20", publish_at: str | None = None) -> dict:
        """Upload a Short. Returns {"id", "url", "privacy_requested", "privacy_actual"}."""
        size = video.stat().st_size
        meta = {
            "snippet": {"title": title[:100], "description": description[:4900],
                        "tags": tags[:30], "categoryId": category},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False,
                       "containsSyntheticMedia": False},
        }
        if publish_at:  # scheduled: private until YouTube publishes it at publish_at (RFC3339)
            meta["status"]["privacyStatus"] = "private"
            meta["status"]["publishAt"] = publish_at
        r = requests.post(f"{API}/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                          headers={**self._h(), "Content-Type": "application/json; charset=UTF-8",
                                   "X-Upload-Content-Length": str(size),
                                   "X-Upload-Content-Type": "video/mp4"},
                          data=json.dumps(meta), timeout=60)
        if not r.ok:
            raise YouTubeError(_explain(r))
        session = r.headers["Location"]

        sent, failures, done = 0, 0, None
        with open(video, "rb") as fh:
            while done is None:
                fh.seek(sent)
                chunk = fh.read(CHUNK)
                end = sent + len(chunk) - 1
                try:
                    r = requests.put(session, data=chunk, timeout=300, headers={
                        **self._h(), "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {sent}-{end}/{size}"})
                except requests.RequestException as e:
                    r, err = None, e
                if r is not None and r.status_code in (200, 201):
                    done = r.json()
                    break
                if r is not None and r.status_code == 308:  # chunk stored; continue after what Google has
                    sent = _next_byte(r, sent + len(chunk))
                    failures = 0
                    continue
                if r is not None and r.status_code not in (500, 502, 503, 504):
                    raise YouTubeError(_explain(r))
                failures += 1
                if failures > 8:
                    raise YouTubeError(f"upload kept failing: {err if r is None else r.status_code}")
                _sleep(min(2 ** failures, 60))
                sent = self._resume_point(session, size)  # ask Google how much arrived
        vid = done["id"]
        actual = (done.get("status") or {}).get("privacyStatus")
        try:
            actual = self.privacy_of(vid) or actual
        except Exception:
            pass
        return {"id": vid, "url": f"https://youtube.com/shorts/{vid}",
                "privacy_requested": "private" if publish_at else privacy, "privacy_actual": actual,
                "publish_at": publish_at}

    def set_thumbnail(self, video_id: str, image: Path) -> None:
        """Custom thumbnail (JPG/PNG, max 2 MB). Needs a verified channel; Shorts may also need YPP access."""
        data = Path(image).read_bytes()
        ctype = "image/png" if str(image).lower().endswith(".png") else "image/jpeg"
        r = requests.post(f"{API}/upload/youtube/v3/thumbnails/set?videoId={video_id}&uploadType=media",
                          headers={**self._h(), "Content-Type": ctype}, data=data, timeout=120)
        if not r.ok:
            raise YouTubeError(_explain(r))

    def _resume_point(self, session: str, size: int) -> int:
        try:
            r = requests.put(session, timeout=60, headers={**self._h(), "Content-Length": "0",
                                                           "Content-Range": f"bytes */{size}"})
        except requests.RequestException:
            return 0
        if r.status_code == 308:
            return _next_byte(r, 0)
        return 0

    def privacy_of(self, video_id: str) -> Optional[str]:
        r = requests.get(f"{API}/youtube/v3/videos", params={"part": "status", "id": video_id},
                         headers=self._h(), timeout=30)
        r.raise_for_status()
        items = r.json().get("items") or []
        return items[0]["status"].get("privacyStatus") if items else None


def _next_byte(r, default: int) -> int:
    rng = r.headers.get("Range")  # "bytes=0-8388607"
    if rng and "-" in rng:
        return int(rng.split("-")[-1]) + 1
    return default if rng else 0


def _explain(r) -> str:
    try:
        err = r.json().get("error", {})
        reason = (err.get("errors") or [{}])[0].get("reason", "")
        msg = err.get("message", r.text[:200])
    except ValueError:
        reason, msg = "", r.text[:200]
    hints = {
        "quotaExceeded": "daily YouTube upload quota used up; it resets at midnight Pacific time",
        "uploadLimitExceeded": "this YouTube channel hit its upload limit for today",
        "youtubeSignupRequired": "this Google account has no YouTube channel yet; create one first",
        "forbidden": "the signed-in account can't upload to this channel",
    }
    return f"YouTube refused the upload ({r.status_code} {reason}): {hints.get(reason, msg)}"


# ------------------------------------------------------------- metadata
def build_metadata(meta: dict, channel, cfg_youtube) -> tuple[str, str, list[str]]:
    """Title, description and tags for a clip, always crediting the streamer."""
    name = getattr(channel, "display_name", None) or meta.get("channel") or "streamer"
    game = getattr(channel, "game", None) or "GTA 6"
    hook = (meta.get("transcript") or "").strip()
    hook = " ".join(hook.split()[:8])
    if len(hook) > 60:
        hook = hook[:60].rsplit(" ", 1)[0]
    title = cfg_youtube.title_template.format(hook=hook.upper() if hook else f"{name} in {game}",
                                              channel=name, game=game).strip(" |-")
    title = title.replace("<", "").replace(">", "")
    if "#shorts" not in title.lower() and len(title) <= 90:
        title += " #shorts"
    url = getattr(channel, "url", None) or ""
    game_tag = "#" + "".join(ch for ch in game.lower() if ch.isalnum())
    chan_tag = "#" + "".join(ch for ch in name.lower() if ch.isalnum())
    desc = (f"Clip from {name}'s live stream{': ' + url if url else ''}\n"
            f"All credit to {name}. Watch the full stream on their channel.\n\n"
            f"{game_tag} {chan_tag} #shorts #gaming")
    if cfg_youtube.extra_description:
        desc = cfg_youtube.extra_description.strip() + "\n\n" + desc
    tags = [name, game, f"{name} {game}", "shorts", "gaming", "live stream clips"]
    return title, desc, tags


def write_json_atomic(path: Path, data: dict) -> None:
    """Write via a temp file + rename, so a reader never sees a half-written file."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class UploadLog:
    """Counts uploads per day (YouTube's own daily limits, plus your cap)."""

    def __init__(self, path: Path):
        self.path = path

    def today(self) -> int:
        if not self.path.exists():
            return 0
        day = time.strftime("%Y-%m-%d")
        return sum(1 for line in self.path.read_text(encoding="utf-8").splitlines() if line.startswith(day))

    def add(self, folder: str, url: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{folder}\t{url}\n")


def upload_clip(folder: Path, cfg, channel=None) -> dict:
    """Upload one clip folder (clip.mp4 + meta.json) and write upload.json next to it."""
    yt_cfg = cfg.youtube
    status_file = folder / "upload.json"
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8")) if (folder / "meta.json").exists() else {}
    if channel is None:
        channel = {c.name.lower(): c for c in cfg.channels}.get((meta.get("channel") or "").lower())
    ulog = UploadLog(Path(cfg.output_dir) / "uploads.log")

    def save(d):
        write_json_atomic(status_file, d)
        return d

    if ulog.today() >= yt_cfg.daily_limit:
        return save({"state": "skipped", "reason": f"daily limit of {yt_cfg.daily_limit} uploads reached"})
    title, desc, tags = build_metadata(meta, channel, yt_cfg)
    save({"state": "uploading", "title": title, "started": time.strftime("%H:%M:%S")})
    try:
        res = YouTube(cfg.secrets_dir).upload(folder / "clip.mp4", title, desc, tags, yt_cfg.privacy)
    except Exception as e:
        log.error("[upload] %s failed: %s", folder.name, e)
        return save({"state": "failed", "title": title, "reason": str(e)})
    ulog.add(folder.name, res["url"])
    out = {"state": "uploaded", "title": title, **res}
    if res.get("privacy_actual") and res["privacy_actual"] != res["privacy_requested"]:
        out["warning"] = (f"YouTube set it to '{res['privacy_actual']}' instead of '{res['privacy_requested']}'. "
                          "Uploads from an unaudited API project can be locked private; publish it in YouTube "
                          "Studio, or apply for the YouTube API audit (see README).")
        log.warning("[upload] %s: %s", folder.name, out["warning"])
    log.info("[upload] %s -> %s", folder.name, res["url"])
    return save(out)
