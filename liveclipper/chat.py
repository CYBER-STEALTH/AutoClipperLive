"""Live chat readers. Chat is the strongest, cheapest highlight signal: when a
streamer crashes a plane in GTA, chat explodes with KEKW / LMAO / 💀 seconds later.

TwitchChat: anonymous IRC (no account, no API key).
YouTubeChat: optional, via the `chat-downloader` package.
Each reader calls on_message(wall_time, weight) for every message.
"""
from __future__ import annotations

import logging
import random
import re
import socket
import threading
import time
from typing import Callable, Iterable

log = logging.getLogger(__name__)

OnMessage = Callable[[float, float], None]


def message_weight(text: str, hype_words: Iterable[str]) -> float:
    """1.0 per message, more for hype. An all-caps "LMAOOO 💀💀" counts ~3x a normal line."""
    w = 1.0
    words = re.findall(r"\S+", text)
    hype = {h.lower() for h in hype_words}
    hits = 0
    for word in words:
        low = word.lower().strip(".,")
        # LMAOOOO / NOOOOO / KEKWWW all collapse to their base spelling
        forms = {low, re.sub(r"(.)\1+", r"\1\1", low), re.sub(r"(.)\1+", r"\1", low)}
        if forms & hype:
            hits += 1
        elif any(h in word for h in ("💀", "😂", "🤣", "😭")):
            hits += 1
    w += min(hits, 3) * 0.7
    if "?" * 3 in text or "!" * 3 in text:
        w += 0.5
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= 4 and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        w += 0.3
    return w


def parse_privmsg(line: str):
    """Message text of a Twitch IRC PRIVMSG line, else None.
    ':nick!nick@nick.tmi.twitch.tv PRIVMSG #chan :lol :) KEKW' -> 'lol :) KEKW'"""
    if line.startswith("@"):  # IRCv3 tags, if ever enabled
        line = line.split(" ", 1)[1] if " " in line else ""
    if line.startswith(":"):
        line = line[1:]                    # drop the prefix's leading colon
    head, sep, text = line.partition(" :")  # first " :" starts the message body
    if not sep or " PRIVMSG " not in f" {head} ":
        return None
    return text


class TwitchChat:
    HOST, PORT = "irc.chat.twitch.tv", 6667

    def __init__(self, channel: str, on_message: OnMessage, hype_words: Iterable[str]):
        self.channel = channel.lower().lstrip("#")
        self.on_message, self.hype_words = on_message, list(hype_words)
        self._stop = threading.Event()

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self._run, name=f"chat-{self.channel}", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        backoff = 2
        while not self._stop.is_set():
            try:
                self._session()
                backoff = 2
            except OSError as e:
                log.warning("[%s] chat disconnected (%s); reconnecting in %ss", self.channel, e, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)

    def _session(self) -> None:
        with socket.create_connection((self.HOST, self.PORT), timeout=30) as sock:
            nick = f"justinfan{random.randint(10000, 99999)}"  # Twitch's anonymous read-only login
            sock.sendall(f"NICK {nick}\r\nJOIN #{self.channel}\r\n".encode())
            log.info("[%s] chat connected", self.channel)
            buf = b""
            sock.settimeout(1.0)
            last_rx = time.time()
            while not self._stop.is_set():
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    if time.time() - last_rx > 360:
                        raise OSError("no data for 6 minutes")
                    continue
                if not data:
                    raise OSError("connection closed")
                last_rx = time.time()
                buf += data
                *lines, buf = buf.split(b"\r\n")
                for raw in lines:
                    line = raw.decode("utf-8", errors="replace")
                    if line.startswith("PING"):
                        sock.sendall(line.replace("PING", "PONG", 1).encode() + b"\r\n")
                    else:
                        text = parse_privmsg(line)
                        if text is not None:
                            self.on_message(time.time(), message_weight(text, self.hype_words))


def parse_ytdlp_chat_line(line: str):
    """Text of a chat message from one line of yt-dlp's live_chat.json, else None.
    Lines look like {"replayChatItemAction": {"actions": [{"addChatItemAction": {"item":
    {"liveChatTextMessageRenderer": {"message": {"runs": [...]}}}}}]}, "isLive": true}"""
    import json
    try:
        data = json.loads(line)
    except ValueError:
        return None
    actions = (data.get("replayChatItemAction") or {}).get("actions") or [data]
    for act in actions:
        item = ((act.get("addChatItemAction") or {}).get("item") or {})
        r = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
        if not r:
            continue
        parts = []
        for run in (r.get("message") or {}).get("runs") or []:
            if "text" in run:
                parts.append(run["text"])
            elif "emoji" in run:  # emoji: unicode id, or a custom one by its :shortcut:
                e = run["emoji"]
                parts.append(e.get("emojiId") if len(e.get("emojiId", "")) <= 4
                             else (e.get("shortcuts") or [""])[0])
        return " ".join(p for p in parts if p) or ""
    return None


class YouTubeChat:
    """Live YouTube chat via yt-dlp (maintained, handles @handle/live links).
    yt-dlp follows the chat and appends every message to a file; we tail it."""

    def __init__(self, url: str, on_message: OnMessage, hype_words: Iterable[str],
                 workdir: str = "buffer"):
        self.url, self.on_message, self.hype_words = url, on_message, list(hype_words)
        self.workdir = workdir
        self._stop = threading.Event()
        self._proc = None
        self.messages = 0

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self._run, name="chat-yt", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def _run(self) -> None:
        import importlib.util
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        if importlib.util.find_spec("yt_dlp") is None:
            log.warning("YouTube chat needs yt-dlp (run setup.bat again); using audio only.")
            return
        backoff = 15
        while not self._stop.is_set():
            Path(self.workdir).mkdir(parents=True, exist_ok=True)
            tmp = Path(tempfile.mkdtemp(prefix="ytchat_", dir=self.workdir))
            cmd = [sys.executable, "-m", "yt_dlp", "--skip-download", "--write-subs",
                   "--sub-langs", "live_chat", "--no-part", "--ignore-no-formats-error",
                   "--wait-for-video", "30",  # scheduled stream: wait for it, checking every 30s
                   "--no-warnings", "--quiet", "-o", str(tmp / "chat.%(ext)s"), self.url]
            self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            log.info("YouTube chat: following %s", self.url)
            pos, got_any, buf = 0, False, b""
            while not self._stop.is_set():
                files = list(tmp.glob("*.live_chat.json*"))
                if files:
                    with open(files[0], "rb") as fh:
                        fh.seek(pos)
                        chunk = fh.read()
                        pos += len(chunk)
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    now = time.time()
                    for raw in lines:
                        text = parse_ytdlp_chat_line(raw.decode("utf-8", errors="replace"))
                        if text is not None:
                            got_any = True
                            self.messages += 1
                            self.on_message(now, message_weight(text, self.hype_words))
                if self._proc.poll() is not None:
                    break
                self._stop.wait(0.5)
            err = (self._proc.stderr.read() or b"").decode(errors="replace").strip() if self._proc.stderr else ""
            shutil.rmtree(tmp, ignore_errors=True)
            if self._stop.is_set():
                return
            reason = (err.splitlines() or ["chat ended"])[-1][:200]
            log.warning("YouTube chat stopped (%s); retrying in %ss", reason, backoff)
            self._stop.wait(backoff)
            backoff = 15 if got_any else min(backoff * 2, 300)
