"""Config: one YAML file (see config.example.yaml)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import yaml


@dataclass
class Channel:
    name: str                              # twitch login, or a label for youtube/file sources
    platform: str = "twitch"               # twitch | youtube | file
    url: Optional[str] = None              # required for youtube/file; twitch builds its own
    layout: str = "auto"                   # auto | facecam | facecam_bottom | pip | blur | focus | cinematic | crop
    facecam: Optional[List[float]] = None  # [x, y, w, h] as fractions of the source frame
    language: Optional[str] = None         # whisper language hint ("en", "hi"); None = detect
    font: Optional[str] = None             # caption font override, e.g. "Nirmala UI" for Hindi (Devanagari)
    game: str = "GTA 6"                    # used in the suggested clip title
    script: str = "native"                 # captions: native (as Whisper writes) | hinglish (Hindi in Latin letters)
    screen_events: Optional[bool] = None   # watch for WASTED/BUSTED screens; default: on when game mentions GTA
    captions: Optional[bool] = None        # per-channel override of render.captions (false = no captions)
    display_name: Optional[str] = None     # how the streamer is credited in uploads, e.g. "CarryMinati"
    upload: bool = True                    # false = never upload this channel's clips (not cleared to post)

    def stream_url(self) -> str:
        if self.platform == "twitch":
            return self.url or f"https://www.twitch.tv/{self.name}"
        if not self.url:
            raise ValueError(f"channel {self.name}: platform {self.platform} needs a url")
        return self.url


@dataclass
class Detection:
    chat_weight: float = 1.0
    audio_weight: float = 0.7
    screen_weight: float = 1.0      # on-screen events (WASTED red flash / grayscale death screen)
    threshold: float = 3.0          # combined z-score that counts as a highlight
    baseline_seconds: int = 300     # rolling window the "normal" level is measured over
    min_baseline_samples: int = 30  # don't trigger in the first ~30s of a stream
    cooldown_seconds: int = 45      # min gap between two clips of one channel
    peak_wait_seconds: float = 6.0  # after crossing threshold, wait this long for the peak
    pre_roll: float = 25.0          # seconds before the peak (the fail/crash happens before chat reacts)
    post_roll: float = 7.0          # seconds after the peak (the reaction)
    hype_words: List[str] = field(default_factory=lambda: [
        "KEKW", "LUL", "LULW", "OMEGALUL", "LMAO", "LMFAO", "ICANT", "PogU", "Pog", "POGGERS",
        "NOOO", "HOLY", "WTF", "BRUH", "DEAD", "CLIP", "CLIPIT", "W", "L", "??", "!!", "💀", "😂"])


@dataclass
class Render:
    width: int = 1080
    height: int = 1920
    captions: bool = True
    caption_words: int = 3          # words on screen at once
    font: str = "Arial Black"
    font_size: int = 86
    highlight_color: str = "&H0000E5FF"  # ASS BGR: yellow
    handle: str = ""                # e.g. "@gta6clipsdaily" small text, deters re-uploads
    renderer: str = "local"         # local | openshorts


@dataclass
class YouTubeUpload:
    enabled: bool = False           # show "Approve & Upload" on the review page
    privacy: str = "public"         # public | unlisted | private
    daily_limit: int = 10           # your own cap per day, so the channel isn't flagged as spam
    auto_upload: bool = False       # true = upload every new clip without review (not recommended)
    title_template: str = "{hook} | {channel}"
    extra_description: str = ""     # added on top of every description (your links, campaign tag...)


@dataclass
class Config:
    channels: List[Channel] = field(default_factory=list)
    device: str = "auto"            # auto | gpu | cpu
    gpu_whisper_model: str = "large-v3-turbo"
    cpu_whisper_model: str = "small"
    quality: int = 21
    output_dir: str = "output"
    buffer_dir: str = "buffer"
    buffer_seconds: int = 180       # rolling recording kept on disk per channel
    segment_seconds: int = 4
    stream_quality: str = "best"
    twitch_oauth: Optional[str] = None  # optional, avoids some ads for subs; never required
    openshorts_url: str = "http://localhost:8000"
    openshorts_key: Optional[str] = None
    secrets_dir: str = "secrets"
    detection: Detection = field(default_factory=Detection)
    render: Render = field(default_factory=Render)
    youtube: YouTubeUpload = field(default_factory=YouTubeUpload)

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        try:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            where = f" near line {mark.line + 1}" if mark else ""
            raise SystemExit(f"{path} has a formatting error{where}. Usually it's indentation: every "
                             "'- name:' under channels must start with exactly 2 spaces, and the lines "
                             "below it with 4.") from None
        cfg = cls(**{k: v for k, v in data.items() if k not in ("channels", "detection", "render", "youtube")})
        cfg.channels = [Channel(**c) for c in data.get("channels") or []]
        cfg.detection = Detection(**(data.get("detection") or {}))
        cfg.render = Render(**(data.get("render") or {}))
        cfg.youtube = YouTubeUpload(**(data.get("youtube") or {}))
        return cfg
