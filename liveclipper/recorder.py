"""Rolling live recorder.

streamlink pulls the live stream, ffmpeg copies it (no re-encode, ~1% CPU) into
short .ts segments, and we keep only the last `buffer_seconds` on disk. Every
segment is stamped with the wall-clock time it covers, so a chat spike at
21:14:07 can be mapped straight onto the right seconds of video.
"""
from __future__ import annotations

import csv
import logging
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

log = logging.getLogger(__name__)


@dataclass
class Segment:
    path: Path
    wall_start: float
    wall_end: float

    @property
    def duration(self) -> float:
        return self.wall_end - self.wall_start


class Recorder:
    def __init__(self, name: str, source: str, platform: str, workdir: Path,
                 segment_seconds: int = 4, buffer_seconds: int = 180,
                 quality: str = "best", twitch_oauth: Optional[str] = None,
                 on_segment: Optional[Callable[[Segment], None]] = None,
                 retry_seconds: int = 60):
        self.name, self.source, self.platform = name, source, platform
        self.segment_seconds, self.buffer_seconds = segment_seconds, buffer_seconds
        self.quality, self.twitch_oauth = quality, twitch_oauth
        self.on_segment = on_segment
        self.retry_seconds = retry_seconds
        self.root = Path(workdir) / name
        self.segments: List[Segment] = []
        self._pins: dict[str, int] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._procs: List[subprocess.Popen] = []
        self.live = False

    # ---------------------------------------------------------------- control
    def start(self) -> threading.Thread:
        t = threading.Thread(target=self._run, name=f"rec-{self.name}", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()
        self._kill()

    def wait_finished(self, timeout: float | None = None) -> None:
        """For file sources: block until the file has been fully read."""
        end = None if timeout is None else time.time() + timeout
        while self.live or not self.segments:
            if end and time.time() > end:
                return
            if self._stop.is_set():
                return
            time.sleep(0.2)

    # ------------------------------------------------------- segment access
    def window(self, start: float, end: float) -> List[Segment]:
        with self._lock:
            return [s for s in self.segments if s.wall_end > start and s.wall_start < end]

    def covered_until(self) -> float:
        with self._lock:
            return self.segments[-1].wall_end if self.segments else 0.0

    def pin(self, segs: List[Segment]) -> None:
        with self._lock:
            for s in segs:
                self._pins[s.path.name] = self._pins.get(s.path.name, 0) + 1

    def unpin(self, segs: List[Segment]) -> None:
        with self._lock:
            for s in segs:
                n = self._pins.get(s.path.name, 0) - 1
                if n <= 0:
                    self._pins.pop(s.path.name, None)
                else:
                    self._pins[s.path.name] = n

    # --------------------------------------------------------------- internals
    def _commands(self, run_dir: Path):
        # No -reset_timestamps: pieces keep the stream's own continuous clock, so joining
        # them back byte-for-byte gives perfectly synced audio/video (resetting each piece
        # made audio drift a few ms at every join, ~70+ ms over a 30 s clip).
        seg_args = ["-f", "segment", "-segment_time", str(self.segment_seconds),
                    "-segment_list", str(run_dir / "list.csv"),
                    "-segment_list_type", "csv", "-segment_list_flags", "+live",
                    str(run_dir / "seg_%06d.ts")]
        ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        if self.platform == "file":
            return None, ff + ["-re", "-i", self.source, "-map", "0:v:0", "-map", "0:a:0?",
                               "-c:v", "libx264", "-preset", "ultrafast", "-g", "60",
                               "-c:a", "aac"] + seg_args
        sl = [sys.executable, "-m", "streamlink", "--stdout", "--loglevel", "warning",
              "--stream-segment-threads", "2"]
        if self.platform == "twitch":
            sl += ["--twitch-disable-ads", "--twitch-low-latency"]
            if self.twitch_oauth:
                sl += ["--twitch-api-header", f"Authorization=OAuth {self.twitch_oauth}"]
        sl += [self.source, f"{self.quality},best"]
        return sl, ff + ["-i", "pipe:0", "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"] + seg_args

    def _clear_stale_runs(self) -> None:
        """Delete recordings left behind by an earlier session (stopped mid-stream),
        so restarts don't pile up ~100 MB each in buffer/."""
        if self.root.exists():
            for old in self.root.iterdir():
                if old.is_dir():
                    shutil.rmtree(old, ignore_errors=True)

    def _run(self) -> None:
        self._clear_stale_runs()
        while not self._stop.is_set():
            run_dir = self.root / time.strftime("%Y%m%d-%H%M%S")
            run_dir.mkdir(parents=True, exist_ok=True)
            sl_cmd, ff_cmd = self._commands(run_dir)
            try:
                if sl_cmd:
                    sl = subprocess.Popen(sl_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    ff = subprocess.Popen(ff_cmd, stdin=sl.stdout, stderr=subprocess.PIPE)
                    sl.stdout.close()  # ffmpeg owns the pipe now
                    self._procs = [sl, ff]
                else:
                    ff = subprocess.Popen(ff_cmd, stderr=subprocess.PIPE)
                    self._procs = [ff]
            except FileNotFoundError as e:
                log.error("[%s] cannot start recorder: %s", self.name, e)
                return
            log.info("[%s] recording %s", self.name, self.source)
            self.live = True
            self._follow(run_dir, ff)
            self.live = False
            err = (ff.stderr.read() or b"").decode(errors="replace").strip() if ff.stderr else ""
            sl_err = ""
            if sl_cmd:
                sl = self._procs[0]
                try:
                    sl.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    sl.kill()
                sl_err = (sl.stderr.read() or b"").decode(errors="replace").strip() if sl.stderr else ""
            if self.platform == "file" or self._stop.is_set():
                if err:
                    log.debug("[%s] ffmpeg: %s", self.name, err[-500:])
                return
            if not self.segments or self.segments[-1].wall_end < time.time() - 30:
                # streamlink's own last line says why: "No playable streams found", "is offline", ...
                reason = (sl_err.splitlines() or err.splitlines() or ["no output"])[-1][:200]
                log.info("[%s] not recording (%s); retrying in %ss", self.name, reason, self.retry_seconds)
            if not any(run_dir.glob("seg_*.ts")):
                shutil.rmtree(run_dir, ignore_errors=True)  # nothing recorded on this attempt
            self._stop.wait(self.retry_seconds)

    def _follow(self, run_dir: Path, ff: subprocess.Popen) -> None:
        list_path, seen = run_dir / "list.csv", 0
        while True:
            done = ff.poll() is not None
            if list_path.exists():
                rows = list(csv.reader(list_path.read_text(encoding="utf-8").splitlines()))
                now = time.time()
                for row in rows[seen:]:
                    if len(row) < 3:
                        continue
                    dur = max(0.1, float(row[2]) - float(row[1]))
                    seg = Segment(run_dir / row[0], now - dur, now)
                    with self._lock:
                        # keep segments contiguous: never start before the previous one ended
                        if self.segments and seg.wall_start < self.segments[-1].wall_end:
                            seg.wall_start = self.segments[-1].wall_end
                            seg.wall_end = max(seg.wall_end, seg.wall_start + dur)
                        self.segments.append(seg)
                    if self.on_segment:
                        try:
                            self.on_segment(seg)
                        except Exception:
                            log.exception("[%s] on_segment failed", self.name)
                seen = len(rows)
                self._evict()
            if done or self._stop.is_set():
                return
            time.sleep(0.5)

    def _evict(self) -> None:
        cutoff = time.time() - self.buffer_seconds
        with self._lock:
            keep = []
            for s in self.segments:
                if s.wall_end < cutoff and s.path.name not in self._pins:
                    s.path.unlink(missing_ok=True)
                else:
                    keep.append(s)
            self.segments = keep

    def _kill(self) -> None:
        for p in self._procs:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
