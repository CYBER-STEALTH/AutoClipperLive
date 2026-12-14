"""Hand-off to OpenShorts (self-hosted at localhost:8000, or the hosted API with a key).

Used for:
  * VODs: `liveclipper vod <url>` -> OpenShorts picks moments from a whole stream.
  * live clips with render.renderer=openshorts -> its reframing, hooks and captions
    instead of the built-in local renderer.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional

import requests

log = logging.getLogger(__name__)


class OpenShorts:
    def __init__(self, base_url: str = "http://localhost:8000", api_key: Optional[str] = None):
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def health(self) -> bool:
        try:
            return requests.get(f"{self.base}/health", timeout=5).ok
        except requests.RequestException:
            return False

    def process_url(self, url: str, target_clips: int = 10, clip_min: int = 15, clip_max: int = 60) -> str:
        r = requests.post(f"{self.base}/api/process", headers=self.headers, timeout=60, json={
            "url": url, "acknowledged": True, "output_format": "vertical",
            "target_clips": target_clips, "clip_min_seconds": clip_min, "clip_max_seconds": clip_max})
        r.raise_for_status()
        return r.json()["job_id"]

    def process_file(self, path: Path, clip_min: int = 15, clip_max: int = 60) -> str:
        with open(path, "rb") as fh:
            r = requests.post(f"{self.base}/api/process", headers=self.headers, timeout=600,
                              files={"file": (path.name, fh, "video/mp4")},
                              data={"acknowledged": "true", "output_format": "vertical",
                                    "target_clips": "1", "clip_min_seconds": str(clip_min),
                                    "clip_max_seconds": str(clip_max)})
        r.raise_for_status()
        return r.json()["job_id"]

    def wait(self, job_id: str, timeout: float = 3600, poll: float = 5) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            r = requests.get(f"{self.base}/api/status/{job_id}", headers=self.headers, timeout=30)
            r.raise_for_status()
            data = r.json()
            if data.get("status") in ("completed", "failed", "error", "cancelled"):
                return data
            time.sleep(poll)
        raise TimeoutError(f"OpenShorts job {job_id} still running after {timeout}s")

    def download_clips(self, status: dict, dest: Path) -> list[Path]:
        dest.mkdir(parents=True, exist_ok=True)
        saved = []
        for i, clip in enumerate(((status.get("result") or {}).get("clips")) or []):
            url = clip.get("download_url") or clip.get("video_url")
            if not url:
                continue
            if url.startswith("/"):
                url = self.base + url
            out = dest / f"clip_{i:02d}.mp4"
            with requests.get(url, headers=self.headers, stream=True, timeout=300) as r:
                r.raise_for_status()
                with open(out, "wb") as fh:
                    for chunk in r.iter_content(1 << 20):
                        fh.write(chunk)
            saved.append(out)
        return saved
