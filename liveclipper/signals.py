"""Turning raw signals into "something just happened".

audio_levels(): loudness per second of a segment (screams, explosions, crashes).
SpikeDetector: compares chat rate and loudness with the stream's own recent
baseline (median + MAD, robust to the spikes themselves), so a quiet streamer
and a screaming one are judged against themselves, not a fixed number.
"""
from __future__ import annotations

import logging
import subprocess
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional, Tuple

import numpy as np

log = logging.getLogger(__name__)

SR = 16000


def audio_levels(path: Path, start_wall: float, duration: float) -> List[Tuple[float, float]]:
    """[(wall_time, dBFS)] for each 1s window. Streams the audio, so an 8-hour VOD
    uses a few KB of RAM, not gigabytes. Empty if the file has no audio."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path),
           "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return []
    levels, i = [], 0
    chunk = SR * 2  # one second of s16 mono
    while True:
        raw = proc.stdout.read(chunk)
        if not raw or len(raw) < chunk // 4:
            break
        win = np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(win ** 2)) + 1e-9)
        levels.append((i + 0.5, 20 * np.log10(rms)))
        i += 1
    proc.wait()
    if not levels:
        return []
    # map decoded seconds onto the segment's wall-clock span (handles tiny drift)
    scale = duration / len(levels) if duration > 0 else 1.0
    return [(start_wall + t * scale, db) for t, db in levels]


@dataclass
class Highlight:
    channel: str
    peak_time: float
    score: float
    chat_z: float
    audio_z: float
    reasons: List[str] = field(default_factory=list)


class _Baseline:
    """Rolling per-second series with a robust z-score."""

    def __init__(self, seconds: int, min_spread: float, rel_spread: float = 0.0):
        self.values: Deque[Tuple[int, float]] = deque()
        self.seconds = seconds
        # smallest "normal variation" allowed, so a near-silent / near-empty baseline
        # doesn't turn every tiny bump into a huge z-score
        self.min_spread, self.rel_spread = min_spread, rel_spread

    def add(self, sec: int, value: float) -> None:
        self.values.append((sec, value))
        while self.values and self.values[0][0] < sec - self.seconds:
            self.values.popleft()

    def z(self, value: float, min_samples: int) -> float:
        if len(self.values) < min_samples:
            return 0.0
        arr = np.fromiter((v for _, v in self.values), dtype=np.float64)
        med = float(np.median(arr))
        mad = float(np.median(np.abs(arr - med))) * 1.4826
        floor = max(mad, self.rel_spread * abs(med), self.min_spread)
        return (value - med) / floor


class SpikeDetector:
    """Feed it chat messages and audio levels; it calls on_highlight(Highlight)."""

    def __init__(self, channel: str, det, on_highlight: Callable[[Highlight], None],
                 has_chat: bool = True):
        self.channel, self.det, self.on_highlight = channel, det, on_highlight
        self.has_chat = has_chat
        self._chat: Dict[int, float] = {}
        self._audio: Dict[int, float] = {}
        self._chat_base = _Baseline(det.baseline_seconds, min_spread=1.0, rel_spread=0.15)  # msgs/s
        self._audio_base = _Baseline(det.baseline_seconds, min_spread=2.0)  # dB
        # on-screen events (WASTED red flash / grayscale death screen)
        self._screen: Dict[int, Tuple[float, float]] = {}
        # spreads set so ordinary scene changes (neon streets, sunsets, night) stay below threshold;
        # a WASTED red flash (redness ~1.0 -> ~2.8) or a grayscale screen (sat -> ~0) is far above
        self._red_base = _Baseline(det.baseline_seconds, min_spread=0.15)   # redness ratio
        self._sat_base = _Baseline(det.baseline_seconds, min_spread=0.08)   # saturation 0..1
        self._prev_screen_z = 0.0
        self.has_screen = False
        self._lock = threading.Lock()
        self._last_clip = -1e18
        self._candidate: Optional[Highlight] = None
        self._evaluated_until: Optional[int] = None

    def add_chat(self, t: float, weight: float) -> None:
        with self._lock:
            s = int(t)
            self._chat[s] = self._chat.get(s, 0.0) + weight
            self.chat_messages = getattr(self, "chat_messages", 0) + 1

    def status(self) -> str:
        """One-line health summary: is chat arriving, how loud is the stream, best recent score."""
        with self._lock:
            n = getattr(self, "chat_messages", 0)
            self.chat_messages = 0
            audio = [v for _, v in list(self._audio_base.values)[-60:]]
            best = getattr(self, "best_score", 0.0)
            self.best_score = 0.0
        a = f"{sum(audio) / len(audio):.0f} dB" if audio else "no audio yet"
        chat = f"{n} chat msgs" if self.has_chat else "chat off"
        scr = ""
        if self.has_screen:
            scr = f", screen best {getattr(self, 'best_screen', 0.0):.1f}"
            self.best_screen = 0.0
        return f"last min: {chat}, audio {a}{scr}, best score {best:.1f} (clip at {self.det.threshold})"

    def add_audio(self, t: float, db: float) -> None:
        with self._lock:
            self._audio[int(t)] = db

    def add_screen(self, t: float, redness: float, saturation: float) -> None:
        """One sampled frame; per second we keep the most red / least saturated frame."""
        with self._lock:
            self.has_screen = True
            sec = int(t)
            old = self._screen.get(sec)
            if old is None:
                self._screen[sec] = (redness, saturation)
            else:
                self._screen[sec] = (max(old[0], redness), min(old[1], saturation))

    def tick(self, now: float) -> None:
        """Evaluate every fully-known second up to `now - lag` (audio arrives per segment)."""
        with self._lock:
            ready = int(now) - 1
            if self._audio:
                ready = min(ready, max(self._audio))  # wait for audio to catch up
            if self._evaluated_until is None:
                self._evaluated_until = min(ready, min(self._audio) if self._audio else ready) - 1
            for sec in range(self._evaluated_until + 1, ready + 1):
                self._evaluate(sec)
            self._evaluated_until = max(self._evaluated_until, ready)
            for d in (self._chat, self._audio, self._screen):  # drop old raw data
                for k in [k for k in d if k < ready - self.det.baseline_seconds - 10]:
                    del d[k]

    def _evaluate(self, sec: int) -> None:
        d = self.det
        # chat: 3-second smoothed rate, so one fast typer can't trigger a clip
        chat = sum(self._chat.get(s, 0.0) for s in range(sec - 2, sec + 1)) / 3.0
        audio = self._audio.get(sec)
        cz = self._chat_base.z(chat, d.min_baseline_samples) if self.has_chat else 0.0
        az = self._audio_base.z(audio, d.min_baseline_samples) if audio is not None else 0.0
        self._chat_base.add(sec, chat)
        if audio is not None:
            self._audio_base.add(sec, audio)

        # screen: whole picture suddenly red (GTA 6 WASTED) or drained of colour (GTA 5 style)
        sz, kind = 0.0, ""
        scr = self._screen.get(sec)
        if scr is not None:
            red, sat = scr
            rz = self._red_base.z(red, d.min_baseline_samples)
            gz = -self._sat_base.z(sat, d.min_baseline_samples)  # saturation DROP is the event
            self._red_base.add(sec, red)
            self._sat_base.add(sec, sat)
            raw = max(rz, gz)
            kind = "red flash" if rz >= gz else "grayscale"
            # must last 2 seconds: a one-frame muzzle flash or cut is not a death screen
            sz = min(raw, self._prev_screen_z, 6.0)
            self._prev_screen_z = raw
            self.best_screen = max(getattr(self, "best_screen", 0.0), sz)

        cw = d.chat_weight if self.has_chat else 0.0
        aw = d.audio_weight if self.has_chat else 1.0
        sw = d.screen_weight if self.has_screen else 0.0
        # positive spikes only; a sudden quiet moment is not a highlight
        score = cw * max(cz, 0.0) + aw * max(az, 0.0) + sw * max(sz, 0.0)
        self.best_score = max(getattr(self, "best_score", 0.0), score)

        cand = self._candidate
        if cand and sec - cand.peak_time > d.peak_wait_seconds:
            self._fire(cand)
            cand = None
        # a clear death/arrest screen is strong evidence: allow it sooner after the previous clip
        cooldown = min(15, d.cooldown_seconds) if sz >= 4.0 else d.cooldown_seconds
        if score >= d.threshold and sec - self._last_clip >= cooldown:
            if cand is None or score > cand.score:
                reasons = []
                if cz >= 1.5:
                    reasons.append(f"chat +{cz:.1f}σ")
                if az >= 1.5:
                    reasons.append(f"audio +{az:.1f}σ")
                if sz >= 2.0:
                    reasons.append(f"screen {kind} +{sz:.1f}σ (WASTED/BUSTED?)")
                self._candidate = Highlight(self.channel, float(sec), round(score, 2),
                                            round(cz, 2), round(az, 2), reasons)

    def _fire(self, h: Highlight) -> None:
        self._candidate = None
        self._last_clip = h.peak_time
        log.info("[%s] HIGHLIGHT score=%.1f chat_z=%.1f audio_z=%.1f %s",
                 h.channel, h.score, h.chat_z, h.audio_z, " ".join(h.reasons))
        try:
            self.on_highlight(h)
        except Exception:
            log.exception("on_highlight failed")

    def flush(self) -> None:
        """At stream end: fire a pending candidate."""
        with self._lock:
            if self._candidate:
                self._fire(self._candidate)
