"""Past streams: clip a finished stream (Twitch VOD / YouTube past live) after it ended.

yt-dlp lists a channel's past streams, downloads one (or only part of it with
--from/--to), and pulls its chat replay. The video then goes through the same
detector as live mode (chat spikes + loudness + WASTED/BUSTED screens) and the
same 9:16 render with subtitles. Clips land in output/pending like live clips.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import List, Optional, Tuple

from .chat import message_weight, parse_ytdlp_chat_line
from .config import Channel, Config

log = logging.getLogger(__name__)
DOWNLOADS = Path("downloads")


def parse_time(s: Optional[str]) -> Optional[float]:
    """'1:20:00', '80:00', '4800', '1h20m', '90m' -> seconds."""
    if not s:
        return None
    s = s.strip().lower()
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", s)
    if m and any(m.groups()):
        h, mi, se = (int(x or 0) for x in m.groups())
        return float(h * 3600 + mi * 60 + se)
    t = 0.0
    for part in s.split(":"):
        t = t * 60 + float(part)
    return t


def hms(t: float) -> str:
    t = int(t or 0)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def stamp(t: float) -> str:
    t = int(t)
    return f"{t // 3600}h{t % 3600 // 60:02d}m{t % 60:02d}s"


def at_time(url: str, t: float) -> str:
    """Link that opens the stream at second t (works on YouTube and Twitch)."""
    url = re.sub(r"[?&]t=[^&]*", "", url)
    return f"{url}{'&' if '?' in url else '?'}t={stamp(t)}"


def _ydl(**opts):
    import yt_dlp
    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, **opts})


def streams_page(ch: Channel) -> str:
    """Where a channel's finished streams are listed."""
    if ch.platform == "twitch":
        login = ch.name
        if ch.url:
            login = ch.url.rstrip("/").split("/")[-1]
        return f"https://www.twitch.tv/{login}/videos?filter=archives&sort=time"
    url = re.sub(r"/(live|streams|videos|featured)/?$", "", ch.stream_url().rstrip("/"))
    return url + "/streams"


def list_past(ch: Channel, n: int = 5) -> List[dict]:
    """Newest n finished streams of a channel: [{id, url, title, duration}]."""
    info = _ydl(extract_flat="in_playlist", playlistend=n + 10).extract_info(streams_page(ch), download=False)
    out = []
    for e in info.get("entries") or []:
        if e.get("live_status") in ("is_live", "is_upcoming") or not e.get("duration"):
            continue  # still live / scheduled: those are for `run.bat live`
        url = e.get("url") or e.get("webpage_url") or ""
        if not url.startswith("http"):
            url = (f"https://www.youtube.com/watch?v={e['id']}" if ch.platform != "twitch"
                   else f"https://www.twitch.tv/videos/{str(e['id']).lstrip('v')}")
        out.append({"id": e.get("id"), "url": url, "title": e.get("title") or "", "duration": e.get("duration")})
        if len(out) >= n:
            break
    return out


def match_channel(cfg: Config, info: dict, name: Optional[str]) -> Channel:
    """The config.yaml channel this video belongs to (keeps its layout, facecam, language...)."""
    known = {c.name.lower(): c for c in cfg.channels}
    if name and name.lower() in known:
        return known[name.lower()]
    keys = {str(info.get(k) or "").lower().strip("/") for k in
            ("uploader_id", "channel_id", "uploader_url", "channel_url", "uploader", "channel")} - {""}
    for c in cfg.channels:
        hay = f"{c.name} {c.url or ''} {c.display_name or ''}".lower()
        if any(k and (k in hay or k.lstrip("@") == c.name.lower()) for k in keys):
            return c
    platform = "twitch" if "twitch" in str(info.get("extractor_key", "")).lower() else "youtube"
    who = info.get("uploader") or info.get("channel") or name or "past"
    log.info("%s is not in config.yaml - using layout auto (add it there for its facecam/language)", who)
    return Channel(name=re.sub(r"[^A-Za-z0-9_-]+", "", who.lower()) or "past", platform=platform,
                   url=info.get("webpage_url"), display_name=who)


def chat_replay(url: str, platform: str, hype_words, workdir: Path) -> List[Tuple[float, float]]:
    """[(second_in_stream, weight)] from the stream's chat replay; [] if it has none."""
    out: List[Tuple[float, float]] = []
    if platform == "youtube":  # yt-dlp saves the whole replay as one JSON-lines file
        workdir.mkdir(parents=True, exist_ok=True)
        for f in workdir.glob("*.live_chat.json"):
            f.unlink()
        log.info("downloading chat replay...")
        subprocess.run([sys.executable, "-m", "yt_dlp", "--skip-download", "--write-subs",
                        "--sub-langs", "live_chat", "--quiet", "--no-warnings",
                        "-o", str(workdir / "chat.%(ext)s"), url])
        for f in workdir.glob("*.live_chat.json"):
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        ms = (json.loads(line).get("replayChatItemAction") or {}).get("videoOffsetTimeMsec")
                    except ValueError:
                        continue
                    text = parse_ytdlp_chat_line(line)
                    if ms is not None and text is not None:
                        out.append((int(ms) / 1000.0, message_weight(text, hype_words)))
    else:  # Twitch VOD chat: chat-downloader
        from .offline import chat_replay as cd_replay
        out = cd_replay(url, hype_words)
    log.info("chat replay: %d messages%s", len(out), "" if out else " (clipping on audio + screen only)")
    return out


def download(url: str, vid: str, quality: int, section: Optional[Tuple[float, float]]) -> Path:
    DOWNLOADS.mkdir(exist_ok=True)
    tag = f"_{int(section[0])}-{int(section[1])}" if section else ""
    done = DOWNLOADS / f"{vid}{tag}.mp4"
    if done.exists() and done.stat().st_size > 0:
        log.info("already downloaded: %s", done)
        return done
    cmd = [sys.executable, "-m", "yt_dlp", "-f", f"bv*[height<={quality}]+ba/b[height<={quality}]/b",
           "--merge-output-format", "mp4", "-N", "4", "--progress", "--newline", "--no-warnings",
           "-o", str(DOWNLOADS / f"{vid}{tag}.%(ext)s"), "--print", "after_move:filepath", url]
    if section:
        cmd += ["--download-sections", f"*{section[0]:.0f}-{section[1]:.0f}"]
    log.info("downloading video (≤%dp)%s...", quality, f" {hms(section[0])}-{hms(section[1])}" if section else "")
    r = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    lines = [l.strip() for l in (r.stdout or "").splitlines() if l.strip()]
    path = Path(lines[-1]) if lines else done
    if r.returncode != 0 or not path.exists():
        raise RuntimeError(f"yt-dlp could not download {url} (exit {r.returncode})")
    return path


def _done_file(cfg: Config) -> Path:
    return Path(cfg.output_dir) / "past_done.json"


def load_done(cfg: Config) -> dict:
    try:
        return json.loads(_done_file(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_past(cfg: Config, url: str, renderer, name: Optional[str] = None, start: Optional[float] = None,
             end: Optional[float] = None, max_clips: int = 20, quality: int = 1080,
             layout: Optional[str] = None, redo: bool = False) -> Optional[dict]:
    from .offline import run_file
    info = _ydl().extract_info(url, download=False, process=False)
    if info.get("live_status") in ("is_live", "is_upcoming"):
        log.warning("%s is still live / not started - use start-live.bat for that", url)
        return None
    vid = re.sub(r"[^A-Za-z0-9_-]+", "", f"{str(info.get('extractor_key', 'vod')).lower()}_{info.get('id')}")
    duration = float(info.get("duration") or 0)
    a = start or 0.0
    b = min(end, duration) if (end and duration) else (end or duration)
    section = (a, b) if (start or end) else None
    key = vid + (f"@{int(a)}-{int(b)}" if section else "")
    if key in load_done(cfg) and not redo:
        log.info("already clipped %s (%s) - skipping; add --redo to clip it again", info.get("title"), key)
        return None
    ch = match_channel(cfg, info, name)
    if layout:
        ch = replace(ch, layout=layout)
    web = info.get("webpage_url") or url
    log.info("[%s] %s  (%s%s)", ch.name, info.get("title"), hms(duration),
             f", clipping {hms(a)}-{hms(b)}" if section else "")
    chat = chat_replay(web, ch.platform, cfg.detection.hype_words, DOWNLOADS / f"{vid}_chat")
    if section:
        chat = [(t - a, w) for t, w in chat if a <= t <= b]
    path = download(web, vid, quality, section)
    day = info.get("upload_date") or time.strftime("%Y%m%d")
    found = run_file(cfg, path, ch, renderer, chat=chat, max_clips=max_clips, time_offset=a,
                     label_prefix=f"{day}_", source_url=web)
    return {"key": key, "path": str(path), "title": info.get("title"), "url": web, "clips": len(found)}


def finish(cfg: Config, results: List[Optional[dict]], keep: bool = False) -> None:
    """After every clip is rendered: remember which streams are done, delete the downloads."""
    done = load_done(cfg)
    for r in results:
        if not r:
            continue
        done[r["key"]] = {"title": r["title"], "url": r["url"], "clips": r["clips"],
                          "clipped": time.strftime("%Y-%m-%d %H:%M")}
        if not keep:
            try:
                Path(r["path"]).unlink()
            except OSError as e:
                log.warning("could not delete %s (%s)", r["path"], e)
    if results:
        _done_file(cfg).parent.mkdir(parents=True, exist_ok=True)
        _done_file(cfg).write_text(json.dumps(done, indent=2, ensure_ascii=False), encoding="utf-8")
