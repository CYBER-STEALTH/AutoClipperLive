"""On-screen game events, NVIDIA-Highlights style but without the game's help.

GTA's death/arrest screens change the whole picture at once:
  * GTA 6: the screen flashes red with "WASTED" in the middle
  * GTA 5 / 4 style: the picture drains to grayscale and slows down
Both are easy to measure on a tiny frame: how red the centre of the screen is
compared with green/blue, and how saturated it is. We sample 2 frames a second
at 160x90 (a few KB), so this costs almost nothing next to the recording.
The centre crop skips corners where webcams, alerts and chat overlays sit.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Tuple

import numpy as np

FPS = 2
W, H = 160, 90


def frame_stats(path: Path, start_wall: float, duration: float) -> List[Tuple[float, float, float]]:
    """[(wall_time, redness, saturation)] for each sampled frame (2 per second).

    redness    mean R / mean(G, B) over the screen centre; ~1.0 for normal footage,
               well above 1.5 when the whole screen is tinted red
    saturation mean HSV-style saturation, 0 (gray) .. 1 (vivid)
    """
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-an",
           "-vf", f"fps={FPS},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return []
    size = W * H * 3
    y0, y1, x0, x1 = int(H * 0.15), int(H * 0.85), int(W * 0.15), int(W * 0.85)
    stats, i = [], 0
    while True:
        raw = proc.stdout.read(size)
        if len(raw) < size:
            break
        f = np.frombuffer(raw, dtype=np.uint8).reshape(H, W, 3)[y0:y1, x0:x1].astype(np.float32)
        r, g, b = f[..., 0].mean(), f[..., 1].mean(), f[..., 2].mean()
        redness = (r + 8.0) / ((g + b) / 2.0 + 8.0)  # +8 keeps near-black frames near 1.0
        mx, mn = f.max(axis=2), f.min(axis=2)
        sat = float(np.mean((mx - mn) / (mx + 1.0)))
        stats.append((i / FPS, float(redness), sat))
        i += 1
    proc.wait()
    if not stats:
        return []
    span = len(stats) / FPS
    scale = duration / span if duration > 0 and span > 0 else 1.0
    return [(start_wall + t * scale, red, sat) for t, red, sat in stats]


def screen_events_enabled(channel) -> bool:
    """On for GTA channels unless the channel says otherwise."""
    if getattr(channel, "screen_events", None) is not None:
        return bool(channel.screen_events)
    return "gta" in (getattr(channel, "game", "") or "").lower()
