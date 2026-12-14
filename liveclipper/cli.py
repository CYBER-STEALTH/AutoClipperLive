"""liveclipper CLI (run.bat <command>).

  liveclipper doctor                      check ffmpeg / streamlink / GPU, show the device profile
  liveclipper selftest                    download the Whisper model + render a test clip
  liveclipper layouts video.mp4 --at 60   preview every layout on one frame
  liveclipper facecam soulaman            find a channel's webcam box in the browser (or give a link / video file)
  liveclipper live                        watch every channel in config.yaml, clip highlights live
  liveclipper live -c xqc --device cpu    one channel, force CPU only
  liveclipper file stream.mp4 [--chat-url URL]   clip a saved recording (fast, offline)
  liveclipper past URL                    clip a finished stream (Twitch VOD / YouTube past live) via yt-dlp
  liveclipper past -c soulaman --last 3   clip a config channel's 3 newest past streams (skips ones already done)
  liveclipper past -c soulaman --list     just list its past streams
  liveclipper past URL --from 1:20:00 --to 2:00:00   only part of a long stream
  liveclipper vod URL                     send a whole VOD to OpenShorts
  liveclipper review                      approve / reject clips in the browser
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import signal
import sys
import time
from pathlib import Path

from . import hardware
from .config import Channel, Config


def _load(args) -> Config:
    path = Path(args.config)
    cfg = Config.load(path) if path.exists() else Config()
    if getattr(args, "device", None):
        cfg.device = args.device
    return cfg


def _profile(cfg: Config) -> hardware.Profile:
    p = hardware.resolve(cfg.device, cfg.gpu_whisper_model, cfg.cpu_whisper_model, quality=cfg.quality)
    logging.info(p.describe())
    return p


def cmd_doctor(args):
    cfg = _load(args)
    ok = True
    for tool in ("ffmpeg", "ffprobe"):
        found = shutil.which(tool)
        print(f"{tool:10s} {'OK  ' + found if found else 'MISSING - install ffmpeg and add it to PATH'}")
        ok &= bool(found)
    try:
        import streamlink
        print(f"streamlink OK  {streamlink.__version__}")
    except ImportError:
        print("streamlink MISSING - pip install streamlink"); ok = False
    print(f"NVENC      {'OK' if hardware.nvenc_works() else 'not available'}")
    print(f"CUDA       {'OK' if hardware.cuda_works() else 'not available'} (Whisper)")
    try:
        print("profile    " + hardware.resolve(cfg.device, cfg.gpu_whisper_model, cfg.cpu_whisper_model).describe())
    except RuntimeError as e:
        print(f"profile    ERROR: {e}"); ok = False
    print(f"channels   {', '.join(c.name for c in cfg.channels) or '(none - edit config.yaml)'}")
    return 0 if ok else 1


def cmd_selftest(args):
    """Download the Whisper model (once) and render a short test clip with the chosen device,
    so the first real highlight isn't delayed by a 1.6 GB download."""
    import subprocess
    from .captions import Transcriber
    from .render import extract_audio, render_clip
    cfg = _load(args)
    prof = _profile(cfg)
    out = Path(cfg.output_dir) / "selftest"
    out.mkdir(parents=True, exist_ok=True)
    src = out / "test_source.mp4"
    print("1/3 making a 12 s test video ...")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=12",
                    "-f", "lavfi", "-i", "sine=f=330:d=12", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", "-shortest", str(src)], check=True)
    print(f"2/3 loading Whisper '{prof.whisper_model}' on {prof.whisper_device} "
          "(the first time this downloads the model; on a slow connection it can take a while) ...")
    t0 = time.time()
    tr = Transcriber(prof.whisper_model, prof.whisper_device, prof.whisper_compute)
    wav = out / "test.wav"
    extract_audio(src, 0, 12, wav)
    tr.words(wav)  # a tone has no words; this just proves the model loads and runs
    print(f"    Whisper OK on {tr.device} ({tr.model_name}, {tr.compute_type}) in {time.time() - t0:.0f}s")
    print(f"3/3 rendering a 9:16 clip with {prof.video_encoder} ...")
    t0 = time.time()
    clip, _ = render_clip(src, 0, 12, out, prof, cfg.render, layout="blur", transcriber=None)
    print(f"    render OK in {time.time() - t0:.1f}s -> {clip}")
    print("Self-test passed. Your first live clip won't have to wait for downloads.")
    return 0


def cmd_layouts(args):
    """Render one frame of a video in every layout, side by side, to pick one."""
    import subprocess
    from .render import LAYOUTS, NEEDS_FACECAM, layout_filter
    cfg = _load(args)
    facecam = [float(x) for x in args.facecam.split(",")] if args.facecam else None
    if not facecam and args.name:
        ch = {c.name.lower(): c for c in cfg.channels}.get(args.name.lower())
        facecam = ch.facecam if ch else None
    out = Path(cfg.output_dir) / "layouts"
    out.mkdir(parents=True, exist_ok=True)
    W, H = cfg.render.width, cfg.render.height
    made = []
    for name, desc in LAYOUTS.items():
        if name in NEEDS_FACECAM and not facecam:
            print(f"  skip {name:15s} (needs a facecam box: --facecam x,y,w,h)")
            continue
        graph, cap_y = layout_filter(name, W, H, facecam)
        # a white line where captions would sit, so you can judge their position
        assert graph.endswith("[v]")
        graph = (graph[:-3] + f"[pre];[pre]drawbox=x=120:y={cap_y - 4}:w={W - 240}:h=8:"
                 f"color=white@0.8:t=fill,scale=360:-2[v]")
        png = out / f"{name}.png"
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", str(args.at),
                            "-i", args.video, "-frames:v", "1", "-filter_complex", graph, "-map", "[v]",
                            str(png)], capture_output=True)
        if r.returncode == 0:
            made.append(name)
            print(f"  {name:15s} {desc}")
        else:
            print(f"  {name:15s} FAILED: {r.stderr.decode(errors='replace')[-200:]}")
    if made:
        ins = sum([["-i", str(out / f"{n}.png")] for n in made], [])
        sheet = out / "all_layouts.png"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *ins, "-filter_complex",
                        f"hstack=inputs={len(made)}" if len(made) > 1 else "null", str(sheet)],
                       capture_output=True)
        print(f"\nLeft to right: {', '.join(made)}\n-> {sheet}  (white line = where captions go)")
    return 0


def cmd_chatcheck(args):
    """Listen to one channel's chat for a short time and report whether messages arrive."""
    from .chat import TwitchChat, YouTubeChat, message_weight
    cfg = _load(args)
    known = {c.name.lower(): c for c in cfg.channels}
    ch = known.get(args.channel.lower()) or Channel(name=args.channel)
    got = []
    def on_msg(t, w):
        got.append(w)
    if ch.platform == "youtube":
        reader = YouTubeChat(ch.stream_url(), on_msg, cfg.detection.hype_words,
                             workdir=str(Path(cfg.buffer_dir) / ch.name))
    else:
        reader = TwitchChat(ch.name, on_msg, cfg.detection.hype_words)
    print(f"Listening to {ch.name} ({ch.platform}) chat for {args.seconds}s ...")
    reader.start()
    for i in range(args.seconds):
        time.sleep(1)
        if (i + 1) % 10 == 0:
            print(f"  {i + 1:3d}s: {len(got)} messages")
    reader.stop()
    hype = sum(1 for w in got if w > 1.0)
    if got:
        print(f"OK: {len(got)} messages ({hype} with hype words) = {len(got) * 60 / args.seconds:.0f}/min")
    else:
        print("NO MESSAGES. Check logs\\liveclipper.log for the reason (stream offline? chat disabled?).")
    return 0 if got else 1


def cmd_screenscan(args):
    """Show where a video has WASTED/BUSTED-style screens (red flash or grayscale)."""
    import statistics
    from .screen import frame_stats
    from .offline import probe_duration
    path = Path(args.video)
    stats = frame_stats(path, 0.0, probe_duration(path))
    if not stats:
        print("Could not read frames from", path); return 1
    red_med = statistics.median(r for _, r, _ in stats)
    sat_med = statistics.median(s for _, _, s in stats)
    print(f"{len(stats) / 2:.0f}s scanned. Normal levels: redness {red_med:.2f}, colour {sat_med:.2f}")
    found = 0
    run_start, run_kind = None, None
    for t, r, s in stats + [(stats[-1][0] + 1, red_med, sat_med)]:
        kind = "RED FLASH" if r >= red_med + 0.45 else ("GRAYSCALE" if s <= sat_med - 0.25 else None)
        if kind and run_start is None:
            run_start, run_kind = t, kind
        elif not kind and run_start is not None:
            if t - run_start >= 1.5:
                m, sec = divmod(int(run_start), 60)
                print(f"  {m:02d}:{sec:02d}  {run_kind:9s} for {t - run_start:.1f}s  <- looks like WASTED/BUSTED")
                found += 1
            run_start = None
    if not found:
        print("  no death/arrest screens found")
    return 0


def cmd_live(args):
    from .pipeline import ChannelWatcher, RenderWorker
    cfg = _load(args)
    channels = cfg.channels
    if args.channel:
        known = {c.name.lower(): c for c in cfg.channels}
        channels = [known.get(n.lower()) or Channel(name=n) for n in args.channel]
    if not channels:
        sys.exit("No channels. Add some to config.yaml or pass -c <twitch_name>.")
    renderer = RenderWorker(cfg, _profile(cfg))
    renderer.start()
    watchers = [ChannelWatcher(cfg, ch, renderer) for ch in channels]
    for w in watchers:
        w.start()
    if all(c.platform == "file" for c in channels):
        for w in watchers:
            w.drain()
        for w in watchers:
            w.stop()
        renderer.close()
        return 0
    stop = {"now": False}
    signal.signal(signal.SIGINT, lambda *_: stop.update(now=True))
    logging.info("Watching %d channel(s). Ctrl+C to stop. Review: run.bat review",
                 len(watchers))
    while not stop["now"]:
        time.sleep(1)
    logging.info("Stopping...")
    for w in watchers:
        w.stop()
    renderer.close()
    return 0


def cmd_file(args):
    from .offline import run_file
    from .pipeline import RenderWorker
    cfg = _load(args)
    path = Path(args.path)
    known = {c.name.lower(): c for c in cfg.channels}
    ch = known.get((args.name or "").lower()) or Channel(name=args.name or path.stem, platform="file",
                                                       url=str(path), layout=args.layout or "auto")
    if args.layout:
        ch.layout = args.layout
    renderer = RenderWorker(cfg, _profile(cfg))
    renderer.start()
    found = run_file(cfg, path, ch, renderer, chat_url=args.chat_url, max_clips=args.max_clips)
    renderer.close()
    print(f"{len(found)} clips -> {Path(cfg.output_dir) / 'pending'}")
    return 0


def cmd_facecam(args):
    from .facecam import serve
    cfg = _load(args)
    serve(cfg, Path(args.config), args.source, args.name, frames=args.frames, port=args.port,
          host="0.0.0.0" if args.lan else "127.0.0.1", open_browser=not args.no_browser)
    return 0


def cmd_past(args):
    from .past import finish, hms, list_past, parse_time, run_past
    from .pipeline import RenderWorker
    cfg = _load(args)
    known = {c.name.lower(): c for c in cfg.channels}
    jobs = [(u, args.name) for u in args.urls]
    for name in args.channel or []:
        ch = known.get(name.lower()) or Channel(name=name)  # not in config: treat as a Twitch login
        vids = list_past(ch, args.last)
        print(f"{ch.display_name or ch.name}: {len(vids)} past stream(s)")
        for v in vids:
            print(f"  {hms(v['duration']):>8}  {v['title'][:70]}\n            {v['url']}")
        jobs += [(v["url"], ch.name) for v in vids]
    if args.list:
        return 0
    if not jobs:
        print("Give a past stream URL, or -c <channel> (see run.bat past --help)"); return 1
    start, end = parse_time(args.start), parse_time(args.end)
    renderer = RenderWorker(cfg, _profile(cfg))
    renderer.start()
    results = []
    for url, name in jobs:
        try:
            results.append(run_past(cfg, url, renderer, name=name, start=start, end=end,
                                    max_clips=args.max_clips, quality=args.quality,
                                    layout=args.layout, redo=args.redo))
        except Exception as e:
            logging.exception("past stream %s failed: %s", url, e)
    logging.info("waiting for the last clips to render...")
    renderer.close()
    finish(cfg, results, keep=args.keep)
    done = [r for r in results if r]
    print(f"{sum(r['clips'] for r in done)} clips from {len(done)} past stream(s) -> "
          f"{Path(cfg.output_dir) / 'pending'}  (review: review.bat)")
    return 0


def cmd_vod(args):
    from .openshorts_client import OpenShorts
    cfg = _load(args)
    os_ = OpenShorts(cfg.openshorts_url, cfg.openshorts_key)
    if not os_.health():
        sys.exit(f"OpenShorts not reachable at {cfg.openshorts_url}. Start it with `docker compose up` "
                 "in the openshorts folder, or set openshorts_url/openshorts_key for the hosted API.")
    job = os_.process_url(args.url, target_clips=args.clips)
    print(f"OpenShorts job {job} started; waiting...")
    status = os_.wait(job)
    dest = Path(cfg.output_dir) / "pending" / f"vod_{job[:8]}"
    files = os_.download_clips(status, dest)
    print(f"{status.get('status')}: {len(files)} clips -> {dest}")
    return 0


def cmd_review(args):
    from .review import serve
    cfg = _load(args)
    serve(cfg.output_dir, args.port, host="0.0.0.0" if args.lan else "127.0.0.1", cfg=cfg)
    return 0


def cmd_youtube_login(args):
    import requests
    from . import youtube
    cfg = _load(args)
    yt = youtube.YouTube(cfg.secrets_dir)
    try:
        yt.login()
        r = requests.get(youtube.API + "/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                         headers=yt._h(), timeout=30)
        items = (r.json().get("items") or []) if r.ok else []
        name = items[0]["snippet"]["title"] if items else "(no YouTube channel on this Google account yet)"
        print(f"Signed in. Clips will upload to YouTube channel: {name}")
    except youtube.YouTubeError as e:
        print("ERROR:", e); return 1
    return 0


def cmd_upload(args):
    from .youtube import upload_clip
    cfg = _load(args)
    folder = Path(args.folder)
    if not (folder / "clip.mp4").exists():
        print(f"No clip.mp4 in {folder}"); return 1
    res = upload_clip(folder, cfg)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("state") == "uploaded" else 1


def main(argv=None):
    # options accepted both before and after the sub-command
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS, help="default: config.yaml")
    common.add_argument("--device", choices=hardware.MODES, default=argparse.SUPPRESS,
                        help="override config: auto | gpu (GPU+CPU) | cpu (CPU only)")
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)
    ap = argparse.ArgumentParser(prog="liveclipper", description=__doc__, parents=[common],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", parents=[common])
    sub.add_parser("selftest", parents=[common])
    p = sub.add_parser("screenscan", parents=[common], help="find WASTED/BUSTED screens in a video")
    p.add_argument("video")
    p = sub.add_parser("chatcheck", parents=[common], help="test that a channel's live chat comes through")
    p.add_argument("channel"); p.add_argument("--seconds", type=int, default=45)
    p = sub.add_parser("layouts", parents=[common], help="preview every layout on one frame of a video")
    p.add_argument("video"); p.add_argument("--at", type=float, default=30.0, help="second to grab")
    p.add_argument("--facecam", help="x,y,w,h fractions, e.g. 0,0.7,0.25,0.3")
    p.add_argument("--name", help="use the facecam box of this channel from config.yaml")
    p = sub.add_parser("facecam", parents=[common], help="find the webcam box: drag it in the browser, save to config.yaml")
    p.add_argument("source", nargs="?", help="config channel name, stream / VOD link, or video file")
    p.add_argument("--name", help="config channel to save the box to (when source is a link or file)")
    p.add_argument("--frames", type=int, default=6, help="frames to grab (default 6)")
    p.add_argument("--port", type=int, default=8766); p.add_argument("--lan", action="store_true")
    p.add_argument("--no-browser", action="store_true")
    p = sub.add_parser("live", parents=[common]); p.add_argument("-c", "--channel", action="append")
    p = sub.add_parser("file", parents=[common]); p.add_argument("path"); p.add_argument("--chat-url")
    p.add_argument("--name"); p.add_argument("--layout", choices=["auto", "facecam", "facecam_bottom", "pip", "blur", "focus", "cinematic", "crop"])
    p.add_argument("--max-clips", type=int, default=20)
    p = sub.add_parser("past", parents=[common], help="clip finished streams (Twitch VODs / YouTube past lives)")
    p.add_argument("urls", nargs="*", help="past stream / VOD link(s)")
    p.add_argument("-c", "--channel", action="append", help="channel from config.yaml (or a Twitch login): its newest past streams")
    p.add_argument("--last", type=int, default=1, help="with -c: how many of the newest past streams (default 1)")
    p.add_argument("--list", action="store_true", help="with -c: only list the past streams")
    p.add_argument("--from", dest="start", help="start time, e.g. 1:20:00 or 80m")
    p.add_argument("--to", dest="end", help="end time, e.g. 2:00:00")
    p.add_argument("--name", help="use this config.yaml channel's settings for the URL(s)")
    p.add_argument("--layout", choices=["auto", "facecam", "facecam_bottom", "pip", "blur", "focus", "cinematic", "crop"])
    p.add_argument("--max-clips", type=int, default=20, help="best N moments per stream (default 20)")
    p.add_argument("--quality", type=int, default=1080, help="max download height (default 1080)")
    p.add_argument("--keep", action="store_true", help="keep the downloaded video (deleted by default)")
    p.add_argument("--redo", action="store_true", help="clip again even if this stream was done before")
    p = sub.add_parser("vod", parents=[common]); p.add_argument("url"); p.add_argument("--clips", type=int, default=10)
    sub.add_parser("youtube-login", parents=[common], help="sign in to the YouTube channel to upload to")
    p = sub.add_parser("upload", parents=[common], help="upload one clip folder to YouTube")
    p.add_argument("folder")
    p = sub.add_parser("review", parents=[common]); p.add_argument("--port", type=int, default=8765)
    p.add_argument("--lan", action="store_true", help="also reachable from other devices on your Wi-Fi")
    args = ap.parse_args(argv)
    args.config = getattr(args, "config", "config.yaml")
    args.device = getattr(args, "device", None)
    args.verbose = getattr(args, "verbose", False)
    fmt = "%(asctime)s %(levelname)s %(message)s"
    handlers = [logging.StreamHandler()]
    try:  # same log in logs/liveclipper.log, so a run can be checked afterwards
        Path("logs").mkdir(exist_ok=True)
        fh = logging.FileHandler(Path("logs") / "liveclipper.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s",
                                          "%Y-%m-%d %H:%M:%S"))
        handlers.append(fh)
    except OSError:
        pass
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format=fmt, datefmt="%H:%M:%S", handlers=handlers)
    if not args.verbose:  # model downloads log every HTTP request otherwise
        for noisy in ("httpx", "httpcore", "huggingface_hub", "urllib3", "faster_whisper"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
    return {"doctor": cmd_doctor, "selftest": cmd_selftest, "screenscan": cmd_screenscan, "chatcheck": cmd_chatcheck, "layouts": cmd_layouts, "live": cmd_live, "file": cmd_file,
            "past": cmd_past, "facecam": cmd_facecam, "vod": cmd_vod, "review": cmd_review,
            "youtube-login": cmd_youtube_login, "upload": cmd_upload}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
