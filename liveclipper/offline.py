"""Offline mode: same detector, run over a saved recording / downloaded VOD.

Much faster than real time (no waiting for the stream). If you pass the VOD URL,
the chat replay is pulled with chat-downloader so chat spikes count too.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import List, Optional

from .config import Channel, Config
from .pipeline import ClipJob, RenderWorker
from .signals import Highlight, SpikeDetector, audio_levels
from .chat import message_weight

log = logging.getLogger(__name__)


def probe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True).stdout
    return float(json.loads(out or "{}").get("format", {}).get("duration") or 0)


def chat_replay(url: str, hype_words) -> List[tuple]:
    try:
        from chat_downloader import ChatDownloader
    except ImportError:
        log.warning("chat replay needs `pip install chat-downloader`; using audio only")
        return []
    out = []
    try:
        for m in ChatDownloader().get_chat(url):
            t = m.get("time_in_seconds")
            if t is not None and t >= 0:
                out.append((float(t), message_weight(m.get("message") or "", hype_words)))
    except Exception as e:
        log.warning("chat replay failed (%s); using audio only", e)
    log.info("chat replay: %d messages", len(out))
    return out


def run_file(cfg: Config, path: Path, channel: Channel, renderer: RenderWorker,
             chat_url: Optional[str] = None, max_clips: int = 20, chat: Optional[List[tuple]] = None,
             time_offset: float = 0.0, label_prefix: str = "", source_url: Optional[str] = None) -> List[Highlight]:
    """chat: preloaded [(second, weight)] (past streams); time_offset: where `path` starts inside the
    original stream, so folder names and source links show the real stream time."""
    duration = probe_duration(path)
    if chat is None:
        chat = chat_replay(chat_url, cfg.detection.hype_words) if chat_url else []
    found: List[Highlight] = []
    det = SpikeDetector(channel.name, cfg.detection, found.append, has_chat=bool(chat))
    for t, w in chat:
        det.add_chat(t, w)
    log.info("analysing audio of %s (%.0f min)...", path.name, duration / 60)
    for t, db in audio_levels(path, 0.0, duration):
        det.add_audio(t, db)
    from .screen import frame_stats, screen_events_enabled
    if screen_events_enabled(channel):
        log.info("scanning the picture for WASTED/BUSTED screens...")
        for t, red, sat in frame_stats(path, 0.0, duration):
            det.add_screen(t, red, sat)
    det.tick(duration + 1)
    det.flush()
    found.sort(key=lambda h: h.score, reverse=True)
    found = found[:max_clips]
    log.info("%d highlights found", len(found))
    d = cfg.detection
    for h in sorted(found, key=lambda h: h.peak_time):
        start = max(0.0, h.peak_time - d.pre_roll)
        end = min(duration, h.peak_time + d.post_roll)
        t = int(start + time_offset)
        label = f"{label_prefix}{t // 3600}h{t % 3600 // 60:02d}m{t % 60:02d}s"
        src = None
        if source_url:
            from .past import at_time
            src = at_time(source_url, start + time_offset)
        renderer.submit(ClipJob(channel, h, path, start, end - start, start, cleanup=False, label=label,
                                source_url=src))
    return found
