"""Cut + reframe to 9:16 + burn captions, with the encoder from the device switch.

Layouts:
  facecam  streamer's webcam on top, gameplay below (needs the facecam box)
  blur     whole 16:9 frame in the middle, blurred copy filling the background
  crop     plain centre crop to 9:16
  auto     facecam when a facecam box is configured, otherwise blur
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import List, Optional, Sequence

from .captions import Transcriber, Word, build_ass
from .config import Render
from .hardware import Profile

log = logging.getLogger(__name__)


def concat_segments(paths: Sequence[Path], out: Path) -> None:
    """Join .ts pieces byte-for-byte. MPEG-TS is made to be joined like this, and since the
    pieces keep the stream's continuous timestamps, audio and video stay exactly in sync."""
    with open(out, "wb") as dst:
        for p in paths:
            with open(p, "rb") as src:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    dst.write(chunk)


LAYOUTS = {
    "facecam":        "webcam on top (1/3), gameplay below; captions on the seam",
    "facecam_bottom": "gameplay on top, webcam below (1/3); captions on the seam",
    "pip":            "gameplay fills the screen, webcam as a framed picture-in-picture top-right",
    "blur":           "whole 16:9 frame in the middle, blurred copy as background",
    "focus":          "gameplay zoomed to fill ~55% of the height, blurred background (bigger action)",
    "cinematic":      "whole 16:9 frame on black with space for captions below",
    "crop":           "plain centre crop to 9:16 (fills the screen, loses the sides)",
}
NEEDS_FACECAM = {"facecam", "facecam_bottom", "pip"}


def layout_filter(layout: str, W: int, H: int, facecam: Optional[List[float]]) -> tuple[str, int]:
    """(filtergraph from [0:v] to [v], caption y position).
    auto = facecam when a facecam box is configured, otherwise blur."""
    if layout == "auto":
        layout = "facecam" if facecam else "blur"
    if layout not in LAYOUTS:
        raise ValueError(f"unknown layout {layout!r}; choose from: auto, {', '.join(LAYOUTS)}")
    if layout in NEEDS_FACECAM and (not facecam or len(facecam) != 4):
        # don't lose the clip over a config gap: render it with blur and say what's missing
        log.warning("layout '%s' needs facecam: [x, y, w, h] in config.yaml; using 'blur' for this clip", layout)
        layout = "blur"

    def cam(w_expr: str, h_expr: str, label: str) -> str:
        fx, fy, fw, fh = facecam
        return (f"crop=iw*{fw}:ih*{fh}:iw*{fx}:ih*{fy},"
                f"scale={w_expr}:{h_expr}:force_original_aspect_ratio=increase,crop={w_expr}:{h_expr}[{label}]")

    if layout in ("facecam", "facecam_bottom"):
        cam_h = int(H * 0.333) // 2 * 2
        game_h = H - cam_h
        g = (f"[0:v]split=2[c][g];[c]{cam(W, cam_h, 'cam')};"
             f"[g]scale={W}:{game_h}:force_original_aspect_ratio=increase,crop={W}:{game_h}[game];")
        if layout == "facecam":
            return g + "[cam][game]vstack=inputs=2,setsar=1[v]", cam_h
        return g + "[game][cam]vstack=inputs=2,setsar=1[v]", game_h

    if layout == "pip":
        fx, fy, fw, fh = facecam
        pw = int(W * 0.40) // 2 * 2
        g = (f"[0:v]split=2[g][c];"
             f"[g]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}[game];"
             f"[c]crop=iw*{fw}:ih*{fh}:iw*{fx}:ih*{fy},scale={pw}:-2,"
             f"pad=iw+12:ih+12:6:6:white[cam];"
             f"[game][cam]overlay=W-w-36:150,setsar=1[v]")
        return g, int(H * 0.72)

    if layout == "crop":
        return (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[v]",
                int(H * 0.70))

    if layout in ("blur", "focus"):
        bg = (f"[bg]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},"
              f"boxblur=10:2,scale={W}:{H},eq=brightness=-0.12[bgb];")
        if layout == "blur":
            # fit the whole frame inside 9:16 keeping its shape: a 16:9 stream becomes a band
            # in the middle, a vertical (Shorts live) stream simply fills the screen
            fg = f"[fg]scale={W}:{H}:force_original_aspect_ratio=decrease[fgs];"
            fg_h = int(W * 9 / 16) // 2 * 2
        else:
            fg_h = int(H * 0.55) // 2 * 2
            fg = (f"[fg]scale={W}:{fg_h}:force_original_aspect_ratio=increase,"
                  f"crop={W}:{fg_h}[fgs];")
        g = (f"[0:v]split=2[bg][fg];{bg}{fg}"
             f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1[v]")
        return g, min(H - 160, (H + fg_h) // 2 + 110)

    # cinematic
    fg_h = int(W * 9 / 16) // 2 * 2
    top = (H - fg_h) // 2 - 120
    return (f"[0:v]scale={W}:{fg_h},pad={W}:{H}:0:{top}:black,setsar=1[v]",
            top + fg_h + 170)


def extract_audio(src: Path, offset: float, duration: float, out: Path) -> bool:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{offset:.3f}", "-i", str(src),
           "-t", f"{duration:.3f}", "-vn", "-ac", "1", "-ar", "16000", str(out)]
    r = subprocess.run(cmd, capture_output=True)
    return r.returncode == 0 and out.exists() and out.stat().st_size > 1000


def render_clip(src: Path, offset: float, duration: float, workdir: Path, profile: Profile,
                rcfg: Render, layout: str = "auto", facecam: Optional[List[float]] = None,
                transcriber: Optional[Transcriber] = None, language: Optional[str] = None,
                font: Optional[str] = None, script: str = "native",
                captions: Optional[bool] = None) -> tuple[Path, List[Word]]:
    workdir.mkdir(parents=True, exist_ok=True)
    W, H = rcfg.width, rcfg.height
    graph, cap_y = layout_filter(layout, W, H, facecam)

    words: List[Word] = []
    want_captions = rcfg.captions if captions is None else captions
    if want_captions and transcriber is not None:
        wav = workdir / "audio.wav"
        if extract_audio(src, offset, duration, wav):
            try:
                words = transcriber.words(wav, language)
            except Exception as e:
                log.warning("captions skipped: %s", e)
            if script == "hinglish" and words:
                from .hinglish import word_to_hinglish
                words = [Word(w.start, w.end, word_to_hinglish(w.text)) for w in words]
            wav.unlink(missing_ok=True)

    vf_out = "[v]"
    if words or rcfg.handle:
        (workdir / "captions.ass").write_text(
            build_ass(words, W, H, cap_y, font=font or rcfg.font, font_size=rcfg.font_size,
                      per_screen=rcfg.caption_words, highlight=rcfg.highlight_color,
                      handle=rcfg.handle, duration=duration), encoding="utf-8")
        # relative path + cwd=workdir: avoids ffmpeg filter escaping hell with Windows drive letters
        graph += ";[v]ass=captions.ass[vs]"
        vf_out = "[vs]"

    out = workdir / "clip.mp4"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{offset:.3f}", "-i", str(src.resolve()), "-t", f"{duration:.3f}",
           "-filter_complex", graph, "-map", vf_out, "-map", "0:a:0?",
           "-c:v", profile.video_encoder, *profile.encoder_args, "-pix_fmt", "yuv420p",
           # aresample async: keep audio locked to the video clock (fills tiny stream gaps);
           # loudnorm works at 192 kHz internally, so resample back to a standard 48 kHz
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
           "-af", "aresample=async=1:first_pts=0,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000",
           "-movflags", "+faststart", "clip.mp4"]
    r = subprocess.run(cmd, capture_output=True, cwd=str(workdir))
    if r.returncode != 0:
        raise RuntimeError("ffmpeg render failed: " + r.stderr.decode(errors="replace")[-800:])

    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss",
                    f"{min(duration * 0.75, duration - 0.5):.2f}", "-i", "clip.mp4", "-frames:v", "1",
                    "-vf", "scale=360:-2", "thumb.jpg"], capture_output=True, cwd=str(workdir))
    return out, words
