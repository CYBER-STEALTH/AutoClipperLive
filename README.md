# LiveClipper — how to run

LiveClipper watches Twitch / YouTube live streams, spots the big moments (chat spikes, loud
reactions, GTA "WASTED" screens), cuts a 9:16 short and burns in Whisper subtitles
(English or Hinglish). It used to live inside `P:\AutoClipper`; the animated-shorts studio
stays there, this folder is only the clipper.

Everything below is double-click or `run.bat <command>` from this folder
(`P:\AutoClipper\LiveClipper`). Open a terminal here with: right-click the folder → *Open in Terminal*.

---

## 1. First time only

| Step | What to do |
|---|---|
| Works right away | Until you run setup here, `run.bat` borrows Python, ffmpeg and the Whisper model from the parent `P:\AutoClipper` folder, so you can skip to step 2. |
| Make it fully standalone (optional) | Double-click **`setup.bat`**. It downloads portable Python, ffmpeg and the GPU libraries into this folder (~2 GB). After that, LiveClipper no longer needs the parent folder and you can move it anywhere (e.g. `P:\LiveClipper`). |
| Check everything | `run.bat doctor` — shows ffmpeg, streamlink, NVENC, CUDA and your channels. |
| Download the caption model | Double-click **`selftest.bat`** (one time, ~1.6 GB on GPU) — it also renders a test clip into `output\selftest`. |
| YouTube upload (optional) | Put your Google OAuth Desktop client in `secrets\client_secret.json`, then double-click **`youtube-login.bat`**. (Already copied over from AutoClipper.) |

## 2. Pick the channels

Edit **`config.yaml`** → `channels:`. Each channel has a name, platform, layout and
`script: hinglish` for Hindi streamers. Set `upload: false` for any streamer who hasn't
cleared you to repost their clips.

## 3. Clip a live stream

| Want to… | Run |
|---|---|
| Watch every channel in config.yaml | double-click **`start-live.bat`** (Ctrl+C or close window to stop) |
| Watch one channel | `run.bat live -c carryminati` |
| Force CPU (when you're gaming) | `run.bat live --device cpu` |
| Clip a saved recording | `run.bat file recording.mp4 --chat-url https://www.twitch.tv/videos/123` |
| Send a whole VOD to OpenShorts | `run.bat vod <url>` (OpenShorts must be running) |

Clips appear in `output\pending\<clip>\` — `clip.mp4` (with subtitles), `thumb.jpg`,
`captions.ass`, `meta.json` (score, why it triggered, transcript, title idea).

## 4. Review and upload

Double-click **`review.bat`** → opens http://localhost:8765. Approve, reject, or
*Approve & Upload* to YouTube. Approved clips move to `output\approved`.
(`run.bat review --lan` lets you review from your phone on the same Wi-Fi.)
Upload one folder by hand: `run.bat upload output\pending\<clip>`.

The AutoClipper studio's **Clips** tab still shows these clips — its config now points at
`LiveClipper\output`.

## 5. Handy checks

| Problem | Command |
|---|---|
| Is chat coming through? | `run.bat chatcheck <channel> --seconds 45` |
| Does it see GTA death screens? | `run.bat screenscan some_recording.mp4` |
| Which layout looks best? | `run.bat layouts some_recording.mp4 --at 60 --name <channel>` → `output\layouts\all_layouts.png` |
| What happened in a run? | `logs\liveclipper.log` |

Too many clips → raise `detection.threshold` in config.yaml (3.0 → 3.5); missing moments → lower it.
More detail on layouts, facecam boxes, tuning and uploading: **README-details.md**.

## Folder map

```
LiveClipper\
  liveclipper\     the code (recorder, chat, signals, screen, render, captions, hinglish, review, youtube)
  config.yaml      channels + settings
  output\          pending / approved clips
  buffer\          rolling 3-minute stream recording (auto-cleaned)
  secrets\         YouTube OAuth client + token
  logs\  cache\    logs, temp files (and models/pip cache after setup.bat)
  tests\           .venv\Scripts\python -m pytest tests  (after setup.bat + pip install pytest)
  *.bat            launchers
```
