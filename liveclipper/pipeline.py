"""Wiring: recorder + chat + audio -> detector -> cutter -> render queue -> review folder."""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List, Optional

from .captions import Transcriber
from .chat import TwitchChat, YouTubeChat
from .config import Channel, Config
from .hardware import Profile
from .recorder import Recorder, Segment
from .render import concat_segments, render_clip
from .screen import frame_stats, screen_events_enabled
from .signals import Highlight, SpikeDetector, audio_levels

log = logging.getLogger(__name__)


@dataclass
class ClipJob:
    channel: Channel
    highlight: Highlight
    source: Path          # concatenated raw video covering the clip
    offset: float         # where the clip starts inside `source`
    duration: float
    started_wall: float   # wall-clock time of the clip's first frame
    cleanup: bool = True  # delete `source` after rendering (False for user files)
    label: Optional[str] = None  # folder name override (offline mode)
    source_url: Optional[str] = None  # past streams: link to the moment in the original stream


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", s).strip("-") or "clip"


class RenderWorker:
    """One worker for all channels: the GPU does one clip at a time, which on an
    8 GB card is faster overall than several fighting over VRAM."""

    def __init__(self, cfg: Config, profile: Profile):
        self.cfg, self.profile = cfg, profile
        self.q: "queue.Queue[Optional[ClipJob]]" = queue.Queue()
        self.transcriber = (Transcriber(profile.whisper_model, profile.whisper_device, profile.whisper_compute)
                            if cfg.render.captions else None)
        self.pending = Path(cfg.output_dir) / "pending"
        self.done = 0
        self._thread = threading.Thread(target=self._run, name="render", daemon=True)

    def start(self):
        self._thread.start()

    def submit(self, job: ClipJob):
        self.q.put(job)

    def close(self, wait: bool = True):
        self.q.put(None)
        if wait:
            self._thread.join()

    def _run(self):
        while True:
            job = self.q.get()
            if job is None:
                return
            try:
                self._render(job)
            except Exception:
                log.exception("[%s] render failed", job.channel.name)
            finally:
                if job.cleanup:
                    job.source.unlink(missing_ok=True)

    def _render(self, job: ClipJob):
        stamp = job.label or time.strftime("%Y%m%d-%H%M%S", time.localtime(job.started_wall))
        folder = self.pending / f"{_slug(job.channel.name)}_{stamp}"
        t0 = time.time()
        if self.cfg.render.renderer == "openshorts":
            from .openshorts_client import OpenShorts
            os_ = OpenShorts(self.cfg.openshorts_url, self.cfg.openshorts_key)
            folder.mkdir(parents=True, exist_ok=True)
            trimmed = folder / "source.mp4"
            import subprocess
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{job.offset:.3f}",
                            "-i", str(job.source), "-t", f"{job.duration:.3f}", "-c", "copy", str(trimmed)],
                           check=True, capture_output=True)
            status = os_.wait(os_.process_file(trimmed, clip_min=10, clip_max=int(job.duration) + 1))
            clips = os_.download_clips(status, folder)
            words = []
            if clips:
                clips[0].rename(folder / "clip.mp4")
        else:
            _, words = render_clip(job.source, job.offset, job.duration, folder, self.profile, self.cfg.render,
                                   layout=job.channel.layout, facecam=job.channel.facecam,
                                   transcriber=self.transcriber, language=job.channel.language,
                                   font=job.channel.font, script=job.channel.script,
                                   captions=job.channel.captions)
        meta = {
            "channel": job.channel.name, "platform": job.channel.platform,
            "clip_start": job.label or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(job.started_wall)),
            "duration": round(job.duration, 1), "score": job.highlight.score,
            "chat_z": job.highlight.chat_z, "audio_z": job.highlight.audio_z,
            "reasons": job.highlight.reasons, "device": self.profile.mode,
            "transcript": " ".join(w.text for w in words),
            "render_seconds": round(time.time() - t0, 1),
            "suggested_title": suggest_title(job.channel.name, words, job.channel.game),
        }
        if job.source_url:
            meta["source_url"] = job.source_url
        (folder / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        self.done += 1
        log.info("[%s] clip ready -> %s (%.1fs render)", job.channel.name, folder, meta["render_seconds"])
        yt = self.cfg.youtube
        if yt.enabled and yt.auto_upload and job.channel.upload:
            import shutil
            from .youtube import upload_clip
            dest = Path(self.cfg.output_dir) / "approved" / folder.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(dest))
            threading.Thread(target=upload_clip, args=(dest, self.cfg, job.channel),
                             name="upload", daemon=True).start()


def suggest_title(channel: str, words, game: str = "GTA 6") -> str:
    text = " ".join(w.text for w in words).strip()
    hook = (text[:60].rsplit(" ", 1)[0] + "...") if len(text) > 60 else text
    base = f"{channel} | {game}"
    tag = "#" + "".join(ch for ch in game.lower() if ch.isalnum())
    return f'"{hook}" 💀 {base}' if hook else f"{base} 💀 {tag} #shorts"


class ChannelWatcher:
    """Everything for one live channel."""

    def __init__(self, cfg: Config, channel: Channel, renderer: RenderWorker):
        self.cfg, self.channel, self.renderer = cfg, channel, renderer
        det = cfg.detection
        self.has_chat = channel.platform in ("twitch", "youtube")
        self.detector = SpikeDetector(channel.name, det, self._on_highlight, has_chat=self.has_chat)
        self._seg_q: "queue.Queue[Segment]" = queue.Queue()
        self.recorder = Recorder(channel.name, channel.stream_url(), channel.platform, Path(cfg.buffer_dir),
                                 cfg.segment_seconds, cfg.buffer_seconds, cfg.stream_quality,
                                 cfg.twitch_oauth, on_segment=self._seg_q.put)
        self.chat = None
        if channel.platform == "twitch":
            self.chat = TwitchChat(channel.name, self.detector.add_chat, det.hype_words)
        elif channel.platform == "youtube":
            self.chat = YouTubeChat(channel.stream_url(), self.detector.add_chat, det.hype_words,
                                    workdir=str(Path(cfg.buffer_dir) / channel.name))
        self.screen = screen_events_enabled(channel)
        self._stop = threading.Event()
        self._cuts: List[threading.Thread] = []

    def start(self):
        self.recorder.start()
        if self.chat:
            self.chat.start()
        threading.Thread(target=self._analyse, name=f"audio-{self.channel.name}", daemon=True).start()
        threading.Thread(target=self._ticker, name=f"tick-{self.channel.name}", daemon=True).start()

    def stop(self):
        self._stop.set()
        if self.chat:
            self.chat.stop()
        self.recorder.stop()

    def drain(self):
        """File sources: after the file ends, let detection and pending cuts finish."""
        self.recorder.wait_finished()
        time.sleep(2)
        while not self._seg_q.empty():
            time.sleep(0.2)
        self.detector.tick(time.time() + 1)
        self.detector.flush()
        for t in list(self._cuts):
            t.join()

    def _analyse(self):
        while not self._stop.is_set():
            try:
                seg = self._seg_q.get(timeout=0.5)
            except queue.Empty:
                continue
            for t, db in audio_levels(seg.path, seg.wall_start, seg.duration):
                self.detector.add_audio(t, db)
            if self.screen:
                for t, red, sat in frame_stats(seg.path, seg.wall_start, seg.duration):
                    self.detector.add_screen(t, red, sat)

    def _ticker(self):
        last_status = time.time()
        while not self._stop.is_set():
            self.detector.tick(time.time())
            if time.time() - last_status >= 60 and self.recorder.live:
                log.info("[%s] %s", self.channel.name, self.detector.status())
                last_status = time.time()
            self._stop.wait(1.0)

    def _on_highlight(self, h: Highlight):
        t = threading.Thread(target=self._cut, args=(h,), name=f"cut-{self.channel.name}", daemon=True)
        self._cuts.append(t)
        t.start()

    def _cut(self, h: Highlight):
        d = self.cfg.detection
        start, end = h.peak_time - d.pre_roll, h.peak_time + d.post_roll
        early = self.recorder.window(start, end)
        self.recorder.pin(early)  # don't let the rolling buffer delete them while we wait
        try:
            deadline = time.time() + d.post_roll + 3 * self.cfg.segment_seconds + 20
            while self.recorder.covered_until() < end and time.time() < deadline and self.recorder.live:
                time.sleep(0.5)
            segs = self.recorder.window(start, end)
            if not segs:
                log.warning("[%s] highlight at %s but no video in buffer", self.channel.name, h.peak_time)
                return
            self.recorder.pin(segs)
            try:
                src = Path(self.cfg.buffer_dir) / self.channel.name / f"cut_{int(h.peak_time)}.ts"
                concat_segments([s.path for s in segs], src)
            finally:
                self.recorder.unpin(segs)
            clip_start = max(start, segs[0].wall_start)
            clip_end = min(end, segs[-1].wall_end)
            self.renderer.submit(ClipJob(self.channel, h, src, clip_start - segs[0].wall_start,
                                         clip_end - clip_start, clip_start))
        finally:
            self.recorder.unpin(early)
