"""The device switch: auto | gpu | cpu.

gpu  = GPU + CPU hybrid. Whisper runs on CUDA (float16) and clips are encoded
       with NVENC; recording, chat, audio analysis and filters stay on the CPU.
cpu  = CPU only. libx264 encoding and Whisper int8 with a smaller model.
auto = gpu when both CUDA (for Whisper) and NVENC (for ffmpeg) actually work,
       otherwise cpu. "Actually work" means a real test, not just "compiled in".
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from typing import List

log = logging.getLogger(__name__)

MODES = ("auto", "gpu", "cpu")


@dataclass(frozen=True)
class Profile:
    mode: str                      # resolved: "gpu" or "cpu"
    video_encoder: str
    encoder_args: List[str] = field(default_factory=list)
    whisper_device: str = "cpu"
    whisper_compute: str = "int8"
    whisper_model: str = "small"

    def describe(self) -> str:
        return (f"{self.mode.upper()} mode: encode={self.video_encoder}, "
                f"whisper={self.whisper_model} on {self.whisper_device} ({self.whisper_compute})")


@lru_cache(maxsize=1)
def nvenc_works(ffmpeg: str = "ffmpeg") -> bool:
    """Encode a few frames with h264_nvenc. Compiled-in is not enough; a driver/GPU must exist."""
    if not shutil.which(ffmpeg):
        return False
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
           "-i", "color=c=black:s=256x256:d=0.2", "-c:v", "h264_nvenc", "-f", "null", "-"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def add_nvidia_dll_dirs() -> None:
    """Windows: CUDA libraries pip-installed into the venv (nvidia-cublas-cu12,
    nvidia-cudnn-cu12) live in site-packages/nvidia/*/bin; make them loadable,
    so nothing has to be installed system-wide."""
    import os
    import sys
    import sysconfig
    if sys.platform != "win32":
        return
    base = os.path.join(sysconfig.get_paths()["purelib"], "nvidia")
    if not os.path.isdir(base):
        return
    for name in os.listdir(base):
        d = os.path.join(base, name, "bin")
        if os.path.isdir(d):
            try:
                os.add_dll_directory(d)
            except OSError:
                pass
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


@lru_cache(maxsize=1)
def cuda_works() -> bool:
    """True when CTranslate2 (faster-whisper's engine) can see a CUDA device."""
    add_nvidia_dll_dirs()
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:  # not installed, no driver, broken CUDA libs
        return False


def resolve(mode: str = "auto", gpu_model: str = "large-v3-turbo",
            cpu_model: str = "small", nvenc_preset: str = "p5", quality: int = 21) -> Profile:
    mode = (mode or "auto").lower()
    if mode not in MODES:
        raise ValueError(f"device must be one of {MODES}, got {mode!r}")

    gpu_profile = Profile(
        mode="gpu", video_encoder="h264_nvenc",
        encoder_args=["-preset", nvenc_preset, "-rc", "vbr", "-cq", str(quality), "-b:v", "0"],
        whisper_device="cuda", whisper_compute="float16", whisper_model=gpu_model)
    cpu_profile = Profile(
        mode="cpu", video_encoder="libx264",
        encoder_args=["-preset", "veryfast", "-crf", str(quality)],
        whisper_device="cpu", whisper_compute="int8", whisper_model=cpu_model)

    if mode == "cpu":
        return cpu_profile

    has_nvenc, has_cuda = nvenc_works(), cuda_works()
    if mode == "gpu":
        missing = [n for n, ok in (("NVENC (NVIDIA driver for ffmpeg)", has_nvenc),
                                   ("CUDA for Whisper (CUDA 12 + cuDNN 9)", has_cuda)) if not ok]
        if missing:
            raise RuntimeError("device=gpu but not available: " + ", ".join(missing)
                               + ". Use device=auto to fall back to CPU automatically.")
        return gpu_profile

    # auto: use whatever half of the GPU works; full GPU when both do.
    if has_nvenc and has_cuda:
        return gpu_profile
    if has_nvenc or has_cuda:
        log.warning("Partial GPU support (nvenc=%s, cuda=%s); using GPU where it works.", has_nvenc, has_cuda)
        return Profile(
            mode="gpu" if has_nvenc else "cpu",
            video_encoder=gpu_profile.video_encoder if has_nvenc else cpu_profile.video_encoder,
            encoder_args=gpu_profile.encoder_args if has_nvenc else cpu_profile.encoder_args,
            whisper_device="cuda" if has_cuda else "cpu",
            whisper_compute="float16" if has_cuda else "int8",
            whisper_model=gpu_model if has_cuda else cpu_model)
    return cpu_profile
