import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from liveclipper import youtube


class FakeGoogle(BaseHTTPRequestHandler):
    """Just enough of Google's OAuth + YouTube resumable upload to exercise the client."""
    state = {}

    def log_message(self, *a):
        pass

    def _json(self, code, obj, headers=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_POST(self):
        st = FakeGoogle.state
        if self.path.startswith("/token"):
            form = parse_qs(self._body().decode())
            if form["grant_type"][0] == "authorization_code":
                assert form["code"][0] == "good-code" and form["code_verifier"][0]
                st["tokens_issued"] = st.get("tokens_issued", 0) + 1
                return self._json(200, {"access_token": "AT1", "refresh_token": "RT", "expires_in": 3600})
            assert form["refresh_token"][0] == "RT"
            st["refreshes"] = st.get("refreshes", 0) + 1
            return self._json(200, {"access_token": "AT2", "expires_in": 3600})
        if self.path.startswith("/upload/youtube/v3/videos"):
            assert self.headers["Authorization"].startswith("Bearer ")
            st["meta"] = json.loads(self._body())
            st["size"] = int(self.headers["X-Upload-Content-Length"])
            st["received"] = b""
            return self._json(200, {}, {"Location": f"http://127.0.0.1:{self.server.server_port}/session/1"})
        self._json(404, {})

    def do_PUT(self):
        st = FakeGoogle.state
        rng = self.headers["Content-Range"]
        data = self._body()
        if rng.startswith("bytes */"):  # "how much did you get?"
            got = len(st["received"])
            self.send_response(308)
            if got:
                self.send_header("Range", f"bytes=0-{got - 1}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start = int(rng.split()[1].split("-")[0])
        st["puts"] = st.get("puts", 0) + 1
        if st["puts"] == 2 and not st.get("dropped"):  # simulate a dropped connection once
            st["dropped"] = True
            return self._json(503, {"error": {"message": "backend error"}})
        assert start == len(st["received"]), "client must resume exactly where the server stopped"
        st["received"] += data
        if len(st["received"]) >= st["size"]:
            return self._json(200, {"id": "vid123", "status": {"privacyStatus": "public"}})
        self.send_response(308)
        self.send_header("Range", f"bytes=0-{len(st['received']) - 1}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/youtube/v3/videos"):
            # YouTube locked it private (what happens to unaudited API projects)
            return self._json(200, {"items": [{"status": {"privacyStatus": "private"}}]})
        self._json(404, {})


@pytest.fixture
def fake(tmp_path, monkeypatch):
    FakeGoogle.state = {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeGoogle)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    monkeypatch.setattr(youtube, "TOKEN_URL", base + "/token")
    monkeypatch.setattr(youtube, "AUTH_URL", base + "/auth")
    monkeypatch.setattr(youtube, "API", base)
    monkeypatch.setattr(youtube, "CHUNK", 1024 * 1024)
    monkeypatch.setattr(youtube, "_sleep", lambda s: None)
    sec = tmp_path / "secrets"
    sec.mkdir()
    (sec / "client_secret.json").write_text(json.dumps(
        {"installed": {"client_id": "cid.apps.googleusercontent.com", "client_secret": "csecret"}}))
    yield sec
    srv.shutdown()


def test_login_saves_refresh_token(fake):
    yt = youtube.YouTube(fake)
    t = threading.Thread(target=yt.login, kwargs={"open_browser": False, "timeout": 20})
    t.start()
    for _ in range(100):
        if getattr(yt, "last_auth_url", None):
            break
        time.sleep(0.05)
    q = parse_qs(urlparse(yt.last_auth_url).query)
    assert q["code_challenge_method"] == ["S256"] and "youtube.upload" in q["scope"][0]
    # the "browser" lands back on our local page with a code
    r = requests.get(q["redirect_uri"][0], params={"code": "good-code", "state": q["state"][0]}, timeout=10)
    assert "connected" in r.text
    t.join(10)
    tok = json.loads((fake / "youtube_token.json").read_text())
    assert tok["refresh_token"] == "RT"


def test_upload_resumes_and_flags_private_lock(fake, tmp_path):
    (fake / "youtube_token.json").write_text(json.dumps(
        {"access_token": "old", "refresh_token": "RT", "expires_at": 0}))  # expired -> must refresh
    video = tmp_path / "clip.mp4"
    payload = bytes(range(256)) * (3 * 4096 + 77)  # ~3.1 MB -> 4 chunks
    video.write_bytes(payload)
    res = youtube.YouTube(fake).upload(video, "KYA HUA <BHAI> | carry", "desc", ["gta"], "public")
    st = FakeGoogle.state
    assert st["refreshes"] == 1
    assert st["received"] == payload                       # every byte arrived once, in order
    assert st["dropped"]                                   # survived the dropped chunk
    assert st["meta"]["snippet"]["categoryId"] == "20"
    assert res["url"] == "https://youtube.com/shorts/vid123"
    assert res["privacy_actual"] == "private"              # read back from YouTube


def test_upload_clip_writes_status_and_respects_daily_limit(fake, tmp_path):
    from liveclipper.config import Channel, Config, YouTubeUpload
    (fake / "youtube_token.json").write_text(json.dumps(
        {"access_token": "AT", "refresh_token": "RT", "expires_at": time.time() + 999}))
    cfg = Config(output_dir=str(tmp_path / "out"), secrets_dir=str(fake),
                 youtube=YouTubeUpload(enabled=True, daily_limit=1),
                 channels=[Channel(name="carryminati", platform="youtube", display_name="CarryMinati",
                                   url="https://www.youtube.com/@CarryisLive/live")])
    folders = []
    for i in range(2):
        f = tmp_path / "out" / "approved" / f"clip{i}"
        f.mkdir(parents=True)
        (f / "clip.mp4").write_bytes(b"x" * 1000)
        (f / "meta.json").write_text(json.dumps({"channel": "carryminati", "transcript": "bhai ye kya hua"}))
        folders.append(f)
    first = youtube.upload_clip(folders[0], cfg)
    assert first["state"] == "uploaded" and "warning" in first   # private lock is reported
    assert first["title"].startswith("BHAI YE KYA HUA | CarryMinati")
    desc = FakeGoogle.state["meta"]["snippet"]["description"]
    assert "CarryMinati" in desc and "@CarryisLive" in desc     # streamer is credited + linked
    second = youtube.upload_clip(folders[1], cfg)
    assert second["state"] == "skipped" and "daily limit" in second["reason"]
    assert json.loads((folders[1] / "upload.json").read_text())["state"] == "skipped"


def test_review_page_approve_and_upload(fake, tmp_path):
    from liveclipper.config import Channel, Config, YouTubeUpload
    from liveclipper.review import make_handler
    (fake / "youtube_token.json").write_text(json.dumps(
        {"access_token": "AT", "refresh_token": "RT", "expires_at": time.time() + 999}))
    out = tmp_path / "out"
    cfg = Config(output_dir=str(out), secrets_dir=str(fake), youtube=YouTubeUpload(enabled=True),
                 channels=[Channel(name="soulaman", platform="youtube"),
                           Channel(name="notcleared", platform="youtube", upload=False)])
    for name, ch in (("soulaman_1", "soulaman"), ("other_1", "notcleared")):
        f = out / "pending" / name
        f.mkdir(parents=True)
        (f / "clip.mp4").write_bytes(b"x" * 5000)
        (f / "meta.json").write_text(json.dumps({"channel": ch, "transcript": "maza aa gaya"}))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(out, cfg))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    page = requests.get(base + "/", timeout=10).text
    assert page.count("Approve &amp; Upload") == 1          # not offered for the uncleared channel
    assert "Uploads off for this channel" in page
    assert requests.post(base + "/upload/soulaman_1", timeout=10).status_code == 204
    status = out / "approved" / "soulaman_1" / "upload.json"
    for _ in range(100):
        if youtube.read_json(status).get("state") not in (None, "uploading"):
            break
        time.sleep(0.05)
    assert json.loads(status.read_text())["state"] == "uploaded"
    approved = requests.get(base + "/?show=approved", timeout=10).text
    assert "youtube.com/shorts/vid123" in approved and "Uploaded" in approved
    srv.shutdown()
