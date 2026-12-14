# LiveClipper — details (tuning, layouts, uploading)

Watches Twitch / YouTube streams **live** and turns their big moments (crashes, fails, chaos) into
9:16 captioned shorts. A clip is usually ready about 20 seconds after the moment happens.

```
streamlink ──► rolling 3-min recording (ffmpeg copy, ~1% CPU)
Twitch chat ─┐                         │
audio level ─┴► spike detector ──► cut the right seconds ──► 9:16 + captions ──► output/pending
               (vs the stream's own                              (GPU or CPU)        │
                normal level)                                                run.bat review
                                                                               ► output/approved
```

**How a highlight is found:** every second it compares chat activity (hype words like KEKW, LMAO
and 💀 count extra) and loudness (screams, explosions) with *that stream's own* last 5 minutes.
When the combined jump is big enough it keeps 25 s before the peak (the crash itself, since
chat reacts after it) and 7 s after (the reaction).

## Setup (Windows, RTX 5050)

Double-click **`setup.bat`**. Everything it installs stays inside this folder:

| What | Where |
|---|---|
| Portable Python 3.12 (no system install) | `tools\python\` |
| Python environment + packages | `.venv\` |
| ffmpeg (portable, with NVENC) | `tools\ffmpeg\` |
| CUDA 12 cuBLAS + cuDNN 9 for GPU captions | inside `.venv\` (pip packages, not a system CUDA install) |
| Whisper models, pip cache, temp files | `cache\` |

It needs only an internet connection; nothing is installed into Windows itself.
At the end it runs `doctor`, which shows whether NVENC and CUDA work.

Then edit `config.yaml` and use:
* `start-live.bat`: watch every channel in the config
* `review.bat`: approve or reject clips in the browser
* `run.bat <command>`: anything else, e.g. `run.bat live -c some_streamer --device cpu`

Deleting the folder removes everything.

## The device switch

| `device` | Encoding | Captions (Whisper) | Use when |
|---|---|---|---|
| `auto` (default) | NVENC if it works, else x264 | CUDA if it works, else CPU | always, basically |
| `gpu` | NVENC | `large-v3-turbo` float16 on CUDA | you want it to fail loudly if the GPU isn't ready |
| `cpu` | libx264 | `small` int8 on CPU | GPU busy (gaming/streaming yourself), or no NVIDIA |

In every mode the CPU does recording, chat and audio analysis; `gpu` moves the heavy parts
(captions and encoding) onto the card. Per run: `run.bat live --device cpu`.

## Use

```powershell
run.bat live                             # every channel in config.yaml
run.bat live -c some_streamer            # one Twitch channel, no config entry needed
run.bat file recording.mp4 --chat-url https://www.twitch.tv/videos/123   # saved VOD, fast
run.bat vod https://www.twitch.tv/videos/123   # whole VOD through OpenShorts (needs it running)
run.bat review                           # http://localhost:8765 - watch, Approve / Reject
```

Each clip folder has `clip.mp4`, `thumb.jpg`, `captions.ass` and `meta.json` (score, why it
triggered, transcript, a suggested title).

## Tuning

* **Too many clips?** Raise `detection.threshold` (3.0 → 3.5). **Missing moments?** Lower it to 2.5.
* **Layouts** (`layout:` per channel): `facecam` (cam on top), `facecam_bottom` (cam below),
  `pip` (full-screen game + small cam top-right), `blur`, `focus` (zoomed game, blurred background),
  `cinematic` (16:9 on black), `crop`, or `auto`. Compare them on a real recording with
  `run.bat layouts some_recording.mp4 --at 60 --facecam 0,0.7,0.25,0.3`; it writes
  `output\layouts\all_layouts.png`.
* **Facecam box:** set `facecam: [x, y, w, h]` as fractions of the frame. Pause the stream, note
  where the webcam is (a cam in the bottom-left 25% × 30% is `[0, 0.7, 0.25, 0.3]`), and test with
  `run.bat file some_recording.mp4 --name that_streamer`.
* **Several streamers at once:** recording is cheap; clips render one at a time through a
  single queue, so the 8 GB card is never overloaded.

## Uploading to YouTube Shorts

**Only upload streamers you're cleared to clip** (their clipping program, a Vyro/Whop campaign, or
written permission). Without permission, a takedown gives your channel a copyright strike, and
three strikes within 90 days delete the channel. Every upload credits the streamer and links their
stream, but credit alone isn't permission. Set `upload: false` on any channel you're not cleared for.

One-time setup (about 10 minutes, free):
1. Go to https://console.cloud.google.com, create a project (e.g. "AutoClipper").
2. **APIs & Services → Library**: enable **YouTube Data API v3**.
3. **OAuth consent screen**: choose *External*, fill in the app name and your email, add the
   Google account that owns your YouTube channel as a *test user*. Then click **Publish app**
   ("In production"). Without that, Google signs you out every 7 days. You'll see an
   "unverified app" warning when signing in; that's expected for a personal tool.
4. **Credentials → Create credentials → OAuth client ID → Desktop app**. Download the JSON and
   save it as `secrets\client_secret.json` in this folder.
5. Double-click `youtube-login.bat`, sign in with the channel's Google account, allow access.
6. In `config.yaml` set `youtube: enabled: true`.

Then on the review page each clip has **Approve & Upload**. The card shows progress and the
Shorts link; failed uploads get a **Retry upload** button. `youtube.daily_limit` (default 10)
caps uploads per day. `run.bat upload output\approved\<clip>` uploads one clip by hand.

If a card warns "locked private": YouTube keeps uploads from unaudited API projects private.
Publish those in YouTube Studio, or apply for the free API audit at
https://support.google.com/youtube/contact/yt_api_form.

## OpenShorts

[mutonby/openshorts](https://github.com/mutonby/openshorts) (MIT) is used for whole VODs
(`autoclipper vod`) and, optionally, for live clips (`render.renderer: openshorts`) when you want
its AI hooks and face tracking. Run it with `docker compose up` in its folder, add a free Gemini key
in its settings, and AutoClipper talks to it at `http://localhost:8000`.

## Rules

Only clip streamers who allow it: their clipping program, written permission, or your own
streams. Uploading someone else's stream without permission gets channels struck.


## Studio: animated myth shorts (Shorts + Reels)

`setup-studio.bat` once (portable Node.js, Remotion + three.js, edge-tts), then `studio.bat` opens the dashboard at
http://localhost:8770.

- **Pipeline** - the agents (Writer, Director, Voice, Timing, Renderer, Sound, Mixer, QA, Publisher, Uploader), what each is
  doing, and every job's stages. Click a stage for its log. Retry / Re-render / Cancel / Archive.
- **+ New short** - pick a story world (e.g. `midas`), edit the script (one sentence per line), pick a voice, queue it.
  Rewording lines is fine: every shot re-times to the new voice. A new myth, or a different number of sentences, needs
  Claude to build the world and shot plan first (the job waits at **Director** with a note).
- **Library** - finished 9:16 videos (1440x2560, 30 fps, -14 LUFS) with one-click upload to YouTube Shorts, Instagram
  Reels, or both. **Clips** - the live-stream clips from output/ with the same buttons.
- **Cast** - a sheet of every character. **Socials** - connect YouTube (existing OAuth client) and Instagram
  (Graph API: IG user id + long-lived token, Facebook Login for Business).

Files: `studio\remotion` (the three.js + Remotion films: `src\videos\<world>\`), `studio\jobs\<id>` (script, voice,
cues, render, mix, final.mp4, thumb, QA, logs per stage). A render of a 65 s short at 2K takes roughly 10-20 min on the GPU.
