import random
from unittest import mock

import pytest

from liveclipper import hardware
from liveclipper.captions import Word, build_ass
from liveclipper.chat import message_weight
from liveclipper.config import Detection
from liveclipper.render import layout_filter
from liveclipper.signals import SpikeDetector

HYPE = Detection().hype_words


def test_message_weight_hype_beats_normal():
    normal = message_weight("nice drive bro", HYPE)
    hype = message_weight("LMAOOOO KEKW 💀💀", HYPE)
    assert normal == 1.0
    assert hype > 2.5


def test_stretched_words_count_as_hype():
    assert message_weight("NOOOOOO", HYPE) > 1.0
    assert message_weight("KEKWWW", HYPE) > 1.0


def _feed(det, secs, chat_rate, audio_db, burst_at=None, burst_len=6, rng=None):
    rng = rng or random.Random(1)
    for s in range(secs):
        burst = burst_at is not None and burst_at <= s < burst_at + burst_len
        n = chat_rate * (8 if burst else 1) + rng.randint(0, 2)
        for _ in range(n):
            det.add_chat(s + rng.random(), 2.2 if burst else 1.0)
        det.add_audio(s + 0.5, (audio_db + 18 if burst else audio_db) + rng.uniform(-2, 2))
    det.tick(secs + 1)
    det.flush()


def test_detector_finds_the_spike_and_only_the_spike():
    found = []
    det = SpikeDetector("x", Detection(), found.append)
    _feed(det, 400, 3, -30, burst_at=250)
    assert len(found) == 1
    assert 250 <= found[0].peak_time <= 258
    assert found[0].chat_z > 3


def test_detector_quiet_stream_no_clips():
    found = []
    det = SpikeDetector("x", Detection(), found.append)
    _feed(det, 400, 3, -30)
    assert found == []


def test_detector_audio_only_scream():
    found = []
    det = SpikeDetector("x", Detection(), found.append, has_chat=False)
    rng = random.Random(2)
    for s in range(300):
        det.add_audio(s + 0.5, (-12 if 200 <= s < 203 else -32) + rng.uniform(-2, 2))
    det.tick(301); det.flush()
    assert len(found) == 1 and 200 <= found[0].peak_time <= 203


def test_cooldown_merges_back_to_back_spikes():
    found = []
    det = SpikeDetector("x", Detection(cooldown_seconds=45), found.append)
    rng = random.Random(3)
    for s in range(400):
        burst = 200 <= s < 205 or 220 <= s < 225
        for _ in range(3 * (8 if burst else 1)):
            det.add_chat(s + rng.random(), 2.0 if burst else 1.0)
        det.add_audio(s + 0.5, -30 + rng.uniform(-2, 2))
    det.tick(401); det.flush()
    assert len(found) == 1


def test_ass_highlights_each_word():
    words = [Word(0.0, 0.3, "no"), Word(0.3, 0.6, "way"), Word(0.6, 1.0, "bro"), Word(2.0, 2.4, "what")]
    ass = build_ass(words, 1080, 1920, 640, handle="@gta6fails", duration=10)
    dialogue = [l for l in ass.splitlines() if l.startswith("Dialogue: 0")]
    assert len(dialogue) == 4                       # one event per word
    assert "NO WAY BRO" not in dialogue[0]          # active word wrapped in colour tags
    assert "{\\r} WAY BRO" in dialogue[0]
    assert "WHAT" in dialogue[3] and "BRO" not in dialogue[3]  # pause starts a new group
    assert "@gta6fails" in ass


@pytest.mark.parametrize("layout", ["blur", "crop", "facecam", "auto", "facecam_bottom", "pip", "focus", "cinematic"])
def test_layouts_build(layout):
    graph, y = layout_filter(layout, 1080, 1920, [0.0, 0.7, 0.25, 0.3])
    assert graph.endswith("[v]") and 0 < y < 1920


def test_facecam_without_box_falls_back_to_blur():
    graph, _ = layout_filter("pip", 1080, 1920, None)
    assert graph == layout_filter("blur", 1080, 1920, None)[0]


def test_device_switch():
    with mock.patch.object(hardware, "nvenc_works", return_value=True), \
         mock.patch.object(hardware, "cuda_works", return_value=True):
        p = hardware.resolve("auto")
        assert p.mode == "gpu" and p.video_encoder == "h264_nvenc" and p.whisper_device == "cuda"
        assert hardware.resolve("cpu").video_encoder == "libx264"
    with mock.patch.object(hardware, "nvenc_works", return_value=False), \
         mock.patch.object(hardware, "cuda_works", return_value=False):
        assert hardware.resolve("auto").mode == "cpu"
        with pytest.raises(RuntimeError):
            hardware.resolve("gpu")
    with mock.patch.object(hardware, "nvenc_works", return_value=True), \
         mock.patch.object(hardware, "cuda_works", return_value=False):
        p = hardware.resolve("auto")   # NVENC works but CUDA libs missing: use what works
        assert p.video_encoder == "h264_nvenc" and p.whisper_device == "cpu"
    with pytest.raises(ValueError):
        hardware.resolve("tpu")


def test_parse_privmsg():
    from liveclipper.chat import parse_privmsg
    assert parse_privmsg(":a!a@a.tmi.twitch.tv PRIVMSG #xqc :lol :) KEKW") == "lol :) KEKW"
    assert parse_privmsg(":tmi.twitch.tv 001 justinfan1 :Welcome, GLHF!") is None
    assert parse_privmsg("PING :tmi.twitch.tv") is None
    assert parse_privmsg("@badges=;color= :a!a@a.tmi.twitch.tv PRIVMSG #x :W") == "W"


def test_load_wav_roundtrip(tmp_path):
    import subprocess
    from liveclipper.captions import load_wav
    wav = tmp_path / "a.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=1",
                    "-ac", "1", "-ar", "16000", str(wav)], check=True)
    a = load_wav(wav)
    assert a.dtype.name == "float32" and 15000 < a.size < 17000 and 0.05 < abs(a).max() <= 1.0


def test_parse_ytdlp_chat_line():
    import json
    from liveclipper.chat import parse_ytdlp_chat_line
    line = json.dumps({"replayChatItemAction": {"actions": [{"addChatItemAction": {"item": {
        "liveChatTextMessageRenderer": {"message": {"runs": [
            {"text": "bhai kya "}, {"emoji": {"emojiId": "💀"}}, {"text": "LMAO"},
            {"emoji": {"emojiId": "UCxyz/abc", "shortcuts": [":yt:"]}}]}}}}}]},
        "videoOffsetTimeMsec": "123", "isLive": True})
    assert parse_ytdlp_chat_line(line) == "bhai kya  💀 LMAO :yt:"
    other = json.dumps({"replayChatItemAction": {"actions": [{"addLiveChatTickerItemAction": {}}]}})
    assert parse_ytdlp_chat_line(other) is None
    assert parse_ytdlp_chat_line("not json") is None


def test_hinglish():
    from liveclipper.hinglish import to_hinglish
    assert to_hinglish("क्या कर रहा है भाई") == "kya kar raha hai bhai"
    assert to_hinglish("करना") == "karna"            # medial schwa dropped
    assert to_hinglish("कमल") == "kamal"             # final schwa dropped, medial kept
    assert to_hinglish("गाड़ी उड़ गई") == "gaadi ud gayi"
    assert to_hinglish("नंबर") == "nambar"
    assert to_hinglish("GTA में police") == "GTA mein police"   # Latin passes through


def test_render_hinglish_captions(tmp_path):
    import subprocess
    from liveclipper.config import Render
    from liveclipper.hardware import resolve
    from liveclipper.render import render_clip
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=3",
                    "-f", "lavfi", "-i", "sine=d=3", "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
                    str(src)], check=True)
    class Fake:
        def words(self, p, lang=None):
            return [Word(0.2, 0.6, "भाई"), Word(0.6, 1.0, "क्या"), Word(1.0, 1.5, "हुआ")]
    _, words = render_clip(src, 0, 3, tmp_path / "out", resolve("cpu"), Render(), layout="blur",
                           transcriber=Fake(), script="hinglish")
    assert [w.text for w in words] == ["bhai", "kya", "hua"]
    assert "BHAI" in (tmp_path / "out" / "captions.ass").read_text(encoding="utf-8")


def _screen_feed(det, secs, event_at=None, kind="red", event_len=3):
    import random
    rng = random.Random(4)
    for s in range(secs):
        ev = event_at is not None and event_at <= s < event_at + event_len
        for half in (0.0, 0.5):
            red = 2.8 if ev and kind == "red" else 1.0 + rng.uniform(-0.05, 0.05)
            sat = 0.02 if ev and kind == "gray" else 0.45 + rng.uniform(-0.04, 0.04)
            det.add_screen(s + half, red, sat)
        det.add_audio(s + 0.5, -30 + rng.uniform(-2, 2))
    det.tick(secs + 1); det.flush()


@pytest.mark.parametrize("kind", ["red", "gray"])
def test_screen_event_triggers(kind):
    found = []
    det = SpikeDetector("x", Detection(), found.append, has_chat=False)
    _screen_feed(det, 200, event_at=120, kind=kind)
    assert len(found) == 1 and 120 <= found[0].peak_time <= 124
    assert any("screen" in r for r in found[0].reasons)


def test_one_frame_flash_ignored():
    found = []
    det = SpikeDetector("x", Detection(), found.append, has_chat=False)
    _screen_feed(det, 200, event_at=120, kind="red", event_len=1)
    assert found == []


def test_channel_can_turn_captions_off(tmp_path):
    import subprocess
    from liveclipper.config import Render
    from liveclipper.hardware import resolve
    from liveclipper.render import render_clip
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=2",
                    "-f", "lavfi", "-i", "sine=d=2", "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
                    str(src)], check=True)
    class Boom:
        def words(self, *a, **k):
            raise AssertionError("Whisper must not run when captions are off")
    out, words = render_clip(src, 0, 2, tmp_path / "o", resolve("cpu"), Render(), layout="blur",
                             transcriber=Boom(), captions=False)
    assert out.exists() and words == [] and not (tmp_path / "o" / "captions.ass").exists()
