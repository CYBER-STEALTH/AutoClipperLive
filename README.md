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

## 2b. Find a streamer's facecam box

The `facecam`, `facecam_bottom` and `pip` layouts need to know where the webcam sits.
Double-click **`facecam-finder.bat`** and type a channel name (or paste a stream link or
video file), or run:

```
run.bat facecam carryminati                     # config channel: live now, else its last stream
run.bat facecam https://www.youtube.com/watch?v=XXXX --name soulaman
run.bat facecam recording.mp4 --name uzugamer
```

It grabs 6 frames and opens http://localhost:8766:
1. Click a frame where the webcam is clearly visible.
2. Drag a box over the webcam: drag inside it to move, drag a yellow corner to resize, or type the numbers.
3. **Preview layouts** shows how `facecam`, `facecam_bottom` and `pip` clips will look with that box.
4. **Save to config.yaml** writes `facecam: [x, y, w, h]` (and the layout, if you pick one) into
   that channel's entry. Every other line is kept, and the old file is saved as `config.yaml.bak`.
   Or click **Copy** and paste the line in yourself.

Restart `start-live.bat` afterwards so it picks up the new box. Options: `--frames 10`, `--lan`
(use it from your phone), `--port`.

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

## 3b. Clip a stream that already ended

Uses yt-dlp to download a finished stream (Twitch VOD or YouTube past live), pulls its chat
replay, and clips it exactly like a live stream: same highlight detection, layouts and subtitles.
Clips go to `output\pending` and show up in `review.bat` like the live ones.

| Want to… | Run |
|---|---|
| Easiest: paste a link or type a channel name | double-click **`clip-past.bat`** |
| One past stream by link | `run.bat past https://www.youtube.com/watch?v=XXXX` |
| See a channel's recent past streams | `run.bat past -c soulaman --list --last 5` |
| Clip a channel's newest past stream | `run.bat past -c soulaman` |
| Clip its 3 newest | `run.bat past -c soulaman --last 3` (streams already clipped are skipped) |
| Only part of a long stream | `run.bat past <link> --from 1:20:00 --to 2:00:00` (downloads just that part) |
| Fewer / more clips per stream | `--max-clips 10` (best moments first; default 20) |
| Smaller download | `--quality 720` |
| Keep the downloaded video | `--keep` (otherwise it's deleted once the clips are rendered) |
| Clip a stream again | `--redo` |
| A link from a channel not in config.yaml | works (layout auto); add `--name soulaman` to borrow a config channel's layout/facecam/language |

Notes:
* `-c` uses the channel's `url` in config.yaml (`@handle/live` → its `/streams` tab). A name
  that isn't in config.yaml is treated as a Twitch login: `run.bat past -c xqc`.
* Clip folders are named `<channel>_<stream date>_<time in stream>`, and `meta.json` has a
  `source_url` that opens the original stream at that moment, handy for crediting.
* Downloads go to `downloads\` (a 4-hour 1080p stream is several GB, so use `--from/--to` or
  `--quality 720` on long ones). Finished streams are remembered in `output\past_done.json`.
* No chat replay (chat off / members-only)? It still clips on loudness and GTA death screens.
* If YouTube or Twitch changes something and downloads break, update yt-dlp:
  `.venv\Scripts\python -m pip install -U yt-dlp` (or `..\.venv\...` before setup.bat).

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
  liveclipper\     the code (recorder, chat, signals, screen, render, captions, hinglish, past, facecam, review, youtube)
  config.yaml      channels + settings
  output\          pending / approved clips (+ past_done.json)
  downloads\       past streams being clipped (deleted after)
  buffer\          rolling 3-minute stream recording (auto-cleaned)
  secrets\         YouTube OAuth client + token
  logs\  cache\    logs, temp files (and models/pip cache after setup.bat)
  tests\           .venv\Scripts\python -m pytest tests  (after setup.bat + pip install pytest)
  *.bat            launchers
```

# AutoClipperLive