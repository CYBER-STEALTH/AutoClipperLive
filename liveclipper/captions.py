"""Word-level captions: faster-whisper -> ASS subtitles, TikTok style
(2-3 big words on screen, the word being spoken highlighted)."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

log = logging.getLogger(__name__)


@dataclass
class Word:
    start: float
    end: float
    text: str


class Transcriber:
    """Loads the Whisper model once and shares it (GPU memory is precious on 8 GB)."""

    def __init__(self, model: str, device: str, compute_type: str):
        self.model_name, self.device, self.compute_type = model, device, compute_type
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        if self._model is None:
            from .hardware import add_nvidia_dll_dirs
            add_nvidia_dll_dirs()
            from faster_whisper import WhisperModel
            log.info("Loading Whisper %s on %s (%s)...", self.model_name, self.device, self.compute_type)
            try:
                self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type)
            except Exception as e:
                if self.device == "cuda":
                    log.warning("Whisper on CUDA failed (%s); falling back to CPU int8 'small'.", e)
                    self.model_name, self.device, self.compute_type = "small", "cpu", "int8"
                    self._model = WhisperModel("small", device="cpu", compute_type="int8")
                else:
                    raise
        return self._model

    def words(self, audio_path: Path, language: Optional[str] = None) -> List[Word]:
        audio = load_wav(audio_path)
        if audio.size == 0:
            return []
        with self._lock:
            model = self._load()
            segments, info = model.transcribe(
                audio, language=language, word_timestamps=True,
                vad_filter=True, beam_size=5, condition_on_previous_text=False)
            out = []
            for seg in segments:
                for w in seg.words or []:
                    text = w.word.strip()
                    if text:
                        out.append(Word(float(w.start), float(w.end), text))
            return out


def load_wav(path: Path):
    """16 kHz mono 16-bit WAV (made by render.extract_audio) -> float32 array.
    Passing samples straight to faster-whisper skips its PyAV decoder, whose
    API changes between versions (PyAV 19 broke faster-whisper 1.2.1)."""
    import wave
    import numpy as np
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1 or w.getframerate() != 16000:
            raise ValueError(f"{path}: expected 16 kHz mono 16-bit WAV")
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _ts(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


def build_ass(words: List[Word], width: int, height: int, caption_y: int, *,
              font: str = "Arial Black", font_size: int = 86, per_screen: int = 3,
              highlight: str = "&H0000E5FF", handle: str = "", duration: float = 0.0) -> str:
    """ASS file text. Each word gets an event showing its group, with itself highlighted."""
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{font},{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,6,2,5,60,60,0,1",
        f"Style: Handle,{font},40,&H80FFFFFF,&H80FFFFFF,&H80000000,&H00000000,"
        "-1,0,0,0,100,100,0,0,1,2,0,8,20,20,40,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    x = width // 2
    groups: List[List[Word]] = []
    for w in words:
        # new group when full, or after a pause, so captions follow the speech rhythm
        if not groups or len(groups[-1]) >= per_screen or w.start - groups[-1][-1].end > 0.6:
            groups.append([w])
        else:
            groups[-1].append(w)
    for g in groups:
        for i, w in enumerate(g):
            start = w.start
            end = g[i + 1].start if i + 1 < len(g) else max(w.end, w.start + 0.25)
            parts = []
            for j, other in enumerate(g):
                t = _esc(other.text.upper())
                parts.append(f"{{\\c{highlight}\\fscx108\\fscy108}}{t}{{\\r}}" if j == i else t)
            pop = r"\t(0,80,\fscx104\fscy104)" if i == 0 else ""
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,"
                         f"{{\\an5\\pos({x},{caption_y}){pop}}}" + " ".join(parts))
    if handle:
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(max(duration, 1))},Handle,,0,0,0,,{_esc(handle)}")
    return "\n".join(lines) + "\n"
