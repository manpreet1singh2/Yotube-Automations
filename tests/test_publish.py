from __future__ import annotations

import datetime as dt
import json
import logging
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from wealthdocs.config import Config
from wealthdocs.models import (ResearchPack, RenderResult, Script, Segment, Source, Topic, VisualAsset)
from wealthdocs.publish import metadata, youtube

ROOT = Path(__file__).resolve().parent.parent
SECRETS = {"YOUTUBE_CLIENT_ID": "cid-SECRET1", "YOUTUBE_CLIENT_SECRET": "csec-SECRET2",
           "YOUTUBE_REFRESH_TOKEN": "rtok-SECRET3"}


def make_cfg(monkeypatch, mock=False):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    return Config({"channel": {"timezone": "Asia/Kolkata"},
                   "publish": {"privacy": "public", "category_id": "27", "made_for_kids": False,
                               "default_tags": ["wealth", "money"]}}, mock=mock)


def make_script(lang="en", title="A title", desc="Opening paragraph.", tags=None, n_src=2):
    topic = Topic(kind="documentary", language=lang, slug="s", title="T", subject="X")
    segs = [Segment(index=i, section="body", narration="x", source_ids=["S%d" % (i % n_src + 1)]) for i in range(4)]
    return Script(topic=topic, language=lang, title=title, description=desc, tags=tags or ["a"], segments=segs)


def make_pack(n=3):
    topic = Topic(kind="documentary", language="en", slug="s", title="T", subject="X")
    srcs = [Source(id="S%d" % i, title="Source %d" % i, url="https://ex.org/%d" % i, publisher="Pub")
            for i in range(1, n + 1)]
    return ResearchPack(topic=topic, sources=srcs)


def make_result(tmp_path, chapters=None, duration=540.0):
    mp4 = tmp_path / "v.mp4"
    mp4.write_bytes(b"x" * 1000)
    return RenderResult(path=str(mp4), duration=duration, width=1920, height=1080,
                        chapters=chapters if chapters is not None else
                        [{"start": 0, "title": "Intro"}, {"start": 60, "title": "Rise"}, {"start": 300, "title": "Lessons"}])


# ---------- metadata ----------

def test_metadata_basic(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch)
    meta = metadata.build(cfg, make_script(), make_pack(), [], make_result(tmp_path))
    assert set(meta) >= {"title", "description", "tags", "category_id", "privacy", "language",
                         "made_for_kids", "thumbnail_path", "srt_path"}
    d = meta["description"]
    assert d.startswith("Opening paragraph.")
    assert "0:00 Intro" in d and "1:00 Rise" in d and "5:00 Lessons" in d
    assert "Sources:" in d and "https://ex.org/1" in d
    assert "not financial" in d and metadata.MARKER in d
    assert meta["language"] == "en"


def test_title_limit_and_angle_brackets(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch)
    s = make_script(title="<b>" + "word " * 60 + "</b>", desc="a <script> b")
    meta = metadata.build(cfg, s, make_pack(), [], make_result(tmp_path))
    assert len(meta["title"]) <= 100
    for field in (meta["title"], meta["description"]):
        assert "<" not in field and ">" not in field


def test_description_byte_limit_keeps_disclaimer(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch)
    assets = [VisualAsset(segment=i, path="p%d" % i, provider="commons", description="d" * 200,
                          author="Author %d" % i, license="CC BY 4.0", source_url="https://c.org/%d" % i + "x" * 100)
              for i in range(80)]
    for lang in ("en", "hi"):
        s = make_script(lang, desc="शब्द " * 300 if lang == "hi" else "word " * 300)
        meta = metadata.build(cfg, s, make_pack(10), assets, make_result(tmp_path))
        assert len(meta["description"].encode("utf-8")) <= 5000
        assert metadata.TEXT[lang]["disclaimer"] in meta["description"] or lang == "hi" and "अस्वीकरण" in meta["description"]
        assert metadata.MARKER in meta["description"]


def test_hindi_localised(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch)
    assets = [VisualAsset(segment=0, path="p", provider="pexels", description="x", author="A", license="Pexels License")]
    meta = metadata.build(cfg, make_script("hi", title="हिंदी शीर्षक"), make_pack(), assets, make_result(tmp_path))
    assert meta["language"] == "hi"
    assert "स्रोत:" in meta["description"] and "मीडिया क्रेडिट:" in meta["description"]
    assert "अस्वीकरण" in meta["description"]


def test_tags_limit(monkeypatch):
    tags = metadata.build_tags(["tag number %d long enough" % i for i in range(100)], ["wealth", "Wealth"])
    assert sum(len(t) + (2 if " " in t else 0) + 1 for t in tags) <= 500
    tags = metadata.build_tags(["a", "A", "b<c>"], ["a", "money"])
    assert [t.lower() for t in tags].count("a") == 1
    assert all("<" not in t for t in tags)


@pytest.mark.parametrize("chapters", [
    [{"start": 0, "title": "A"}, {"start": 60, "title": "B"}],                              # only 2
    [{"start": 5, "title": "A"}, {"start": 60, "title": "B"}, {"start": 120, "title": "C"}],  # not at 0
    [{"start": 0, "title": "A"}, {"start": 5, "title": "B"}, {"start": 120, "title": "C"}],   # 5 s long
    [{"start": 0, "title": "A"}, {"start": 60, "title": "B"}, {"start": 535, "title": "C"}],  # last 5 s
])
def test_bad_chapters_omitted(monkeypatch, tmp_path, chapters):
    cfg = make_cfg(monkeypatch)
    meta = metadata.build(cfg, make_script(), make_pack(), [], make_result(tmp_path, chapters))
    assert "0:00" not in meta["description"]


def test_credits_deduplicated_and_generated_skipped(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch)
    a = dict(path="p", provider="commons", description="Photo of X", author="Jane", license="CC BY 4.0",
             license_url="https://cc.org/by", source_url="https://commons.org/X")
    assets = [VisualAsset(segment=0, **a), VisualAsset(segment=1, **a),
              VisualAsset(segment=2, path="c", media="card", provider="generated", description="card")]
    meta = metadata.build(cfg, make_script(), make_pack(), assets, make_result(tmp_path))
    d = meta["description"]
    assert d.count("https://commons.org/X") == 1
    assert "Jane" in d and "CC BY 4.0" in d and "card" not in d.split("Media credits:")[1]


def test_only_cited_sources_listed(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch)
    meta = metadata.build(cfg, make_script(n_src=2), make_pack(3), [], make_result(tmp_path))
    assert "https://ex.org/3" not in meta["description"]


# ---------- youtube ----------

class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body if body is not None else {}, headers or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class Fake:
    """Routes requests.request calls; records them."""

    def __init__(self):
        self.calls = []
        self.routes = []

    def add(self, method, needle, *responses):
        self.routes.append([method, needle, list(responses)])

    def __call__(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for r in self.routes:
            if r[0] == method and r[1] in url:
                item = r[2].pop(0) if len(r[2]) > 1 else r[2][0]
                if isinstance(item, Exception):
                    raise item
                return item
        raise AssertionError("unexpected request %s %s" % (method, url))

    def count(self, needle):
        return sum(1 for m, u, k in self.calls if needle in u)


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(youtube.requests, "request", f)
    monkeypatch.setattr(youtube, "_sleep", lambda s: None)
    return f


def add_auth(fake):
    fake.add("POST", "oauth2.googleapis.com/token", Resp(200, {"access_token": "ACCESS-TOKEN-XYZ"}))


def add_guard_empty(fake):
    fake.add("GET", "/youtube/v3/channels", Resp(200, {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}))
    fake.add("GET", "/youtube/v3/playlistItems", Resp(200, {"items": []}))


def test_mock_no_network(monkeypatch, fake, tmp_path):
    cfg = make_cfg(monkeypatch, mock=True)
    out = youtube.upload(cfg, {}, make_result(tmp_path))
    assert out["video_id"] and out["url"].startswith("https://")
    assert fake.calls == []


def test_token_refresh_sends_secrets_only_to_google(monkeypatch, fake):
    cfg = make_cfg(monkeypatch)
    add_auth(fake)
    assert youtube.refresh_access_token(cfg) == "ACCESS-TOKEN-XYZ"
    method, url, kw = fake.calls[0]
    assert url == youtube.TOKEN_URL and kw["data"]["grant_type"] == "refresh_token"
    assert kw["data"]["refresh_token"] == "rtok-SECRET3"


def test_token_refresh_rejected_message_has_no_secret(monkeypatch, fake):
    cfg = make_cfg(monkeypatch)
    fake.add("POST", "oauth2", Resp(400, {"error": "invalid_grant", "error_description": "Token expired rtok-SECRET3"}))
    with pytest.raises(youtube.UploadError) as exc:
        youtube.refresh_access_token(cfg)
    msg = str(exc.value)
    assert "7 days" in msg
    assert not any(s in msg for s in SECRETS.values())


def test_missing_secret_names_only(monkeypatch, fake):
    cfg = make_cfg(monkeypatch)
    monkeypatch.delenv("YOUTUBE_REFRESH_TOKEN")
    with pytest.raises(youtube.UploadError, match="YOUTUBE_REFRESH_TOKEN"):
        youtube.refresh_access_token(cfg)


def test_duplicate_day_guard_refuses(monkeypatch, fake, tmp_path):
    cfg = make_cfg(monkeypatch)
    add_auth(fake)
    now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    fake.add("GET", "/youtube/v3/channels", Resp(200, {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}))
    fake.add("GET", "/youtube/v3/playlistItems", Resp(200, {"items": [
        {"snippet": {"description": "hi\n" + metadata.MARKER, "publishedAt": now, "resourceId": {"videoId": "OLD1"}}}]}))
    with pytest.raises(youtube.UploadError, match="already uploaded today"):
        youtube.upload(cfg, {"title": "t", "description": "d"}, make_result(tmp_path))
    assert fake.count("upload/youtube") == 0


def test_guard_ignores_yesterday_and_manual_uploads(monkeypatch, fake):
    cfg = make_cfg(monkeypatch)
    now = dt.datetime(2026, 12, 31, 13, 0, tzinfo=dt.timezone.utc)
    old = "2026-12-30T10:00:00Z"
    add_guard_empty(fake)
    fake.routes.pop()  # replace playlistItems
    fake.add("GET", "/youtube/v3/playlistItems", Resp(200, {"items": [
        {"snippet": {"description": metadata.MARKER, "publishedAt": old, "resourceId": {"videoId": "Y"}}},
        {"snippet": {"description": "made by hand", "publishedAt": "2026-12-31T10:00:00Z", "resourceId": {"videoId": "M"}}}]}))
    assert youtube.already_uploaded_today(cfg, "tok", now=now) is None


def test_guard_uses_channel_timezone(monkeypatch, fake):
    cfg = make_cfg(monkeypatch)
    # 20:00 UTC on Dec 30 is 01:30 IST on Dec 31, so it counts as "today" at 02:00 IST Dec 31.
    now = dt.datetime(2026, 12, 30, 20, 30, tzinfo=dt.timezone.utc)
    add_guard_empty(fake)
    fake.routes.pop()
    fake.add("GET", "/youtube/v3/playlistItems", Resp(200, {"items": [
        {"snippet": {"description": metadata.MARKER, "publishedAt": "2026-12-30T20:00:00Z",
                     "resourceId": {"videoId": "V"}}}]}))
    assert youtube.already_uploaded_today(cfg, "tok", now=now) == "V"


def test_resumable_upload_resumes_after_dropped_chunk(monkeypatch, fake, tmp_path):
    cfg = make_cfg(monkeypatch)
    monkeypatch.setattr(youtube, "CHUNK", 256 * 1024)
    mp4 = tmp_path / "big.mp4"
    mp4.write_bytes(b"v" * (256 * 1024 * 3))
    result = RenderResult(path=str(mp4), duration=540, width=1, height=1)
    add_auth(fake)
    add_guard_empty(fake)
    fake.add("POST", "upload/youtube/v3/videos", Resp(200, headers={"Location": "https://up.example/session"}))
    size = mp4.stat().st_size
    chunk = 256 * 1024
    fake.add("PUT", "up.example",
             Resp(308, headers={"Range": "bytes=0-%d" % (chunk - 1)}),        # chunk 1 ok
             youtube.requests.ConnectionError("dropped"),                      # chunk 2 dropped
             Resp(308, headers={"Range": "bytes=0-%d" % (chunk - 1)}),        # status query: still at chunk 1
             Resp(308, headers={"Range": "bytes=0-%d" % (2 * chunk - 1)}),    # chunk 2 resent
             Resp(200, {"id": "VID123"}))                                      # chunk 3
    fake.add("GET", "/youtube/v3/videos", Resp(200, {"items": [{"status": {"uploadStatus": "processed"},
                                                                "processingDetails": {"processingStatus": "succeeded"}}]}))
    out = youtube.upload(cfg, {"title": "t", "description": "d", "tags": []}, result)
    assert out["video_id"] == "VID123" and out["url"] == "https://www.youtube.com/watch?v=VID123"
    assert out["facts"]["checked"] and out["facts"]["upload_status"] == "processed"
    ranges = [kw["headers"]["Content-Range"] for m, u, kw in fake.calls if m == "PUT"]
    assert ranges[0] == "bytes 0-%d/%d" % (chunk - 1, size)
    assert ranges[2] == "bytes */%d" % size
    assert ranges[3] == "bytes %d-%d/%d" % (chunk, 2 * chunk - 1, size)
    assert fake.count("upload/youtube/v3/videos") == 1  # exactly one upload session
    start = [kw for m, u, kw in fake.calls if m == "POST" and "upload/youtube/v3/videos" in u][0]
    body = json.loads(start["data"])
    assert body["status"]["containsSyntheticMedia"] is True
    assert body["status"]["selfDeclaredMadeForKids"] is False


def test_thumbnail_and_caption_failure_do_not_raise(monkeypatch, fake, tmp_path, caplog):
    cfg = make_cfg(monkeypatch)
    result = make_result(tmp_path)
    thumb = tmp_path / "t.jpg"
    thumb.write_bytes(b"jpg")
    srt = tmp_path / "c.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
    result.thumbnail_path, result.srt_path = str(thumb), str(srt)
    add_auth(fake)
    add_guard_empty(fake)
    fake.add("POST", "upload/youtube/v3/videos", Resp(200, headers={"Location": "https://up.example/s"}))
    fake.add("PUT", "up.example", Resp(200, {"id": "VID9"}))
    fake.add("POST", "thumbnails/set", Resp(403, {"error": {"code": 403, "status": "FORBIDDEN",
                                                            "errors": [{"reason": "forbidden"}]}}))
    fake.add("POST", "upload/youtube/v3/captions", youtube.requests.ConnectionError("boom"))
    fake.add("GET", "/youtube/v3/videos", Resp(200, {"items": []}))
    with caplog.at_level(logging.INFO):
        out = youtube.upload(cfg, {"title": "t", "description": "d", "thumbnail_path": str(thumb),
                                   "srt_path": str(srt), "language": "hi"}, result)
    assert out["video_id"] == "VID9"
    assert fake.count("upload/youtube/v3/videos") == 1
    assert fake.count("thumbnails/set") == 1 and fake.count("upload/youtube/v3/captions") == 1


def test_secrets_never_in_logs_or_errors(monkeypatch, fake, tmp_path, caplog):
    cfg = make_cfg(monkeypatch)
    add_auth(fake)
    add_guard_empty(fake)
    fake.add("POST", "upload/youtube/v3/videos",
             Resp(403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "x rtok-SECRET3",
                                  "errors": [{"reason": "forbidden"}]}}))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(youtube.UploadError) as exc:
            youtube.upload(cfg, {"title": "t", "description": "d"}, make_result(tmp_path))
    blob = str(exc.value) + caplog.text
    for s in list(SECRETS.values()) + ["ACCESS-TOKEN-XYZ"]:
        assert s not in blob


# ---------- workflows ----------

@pytest.mark.parametrize("name", ["daily.yml", "ci.yml"])
def test_workflow_parses(name):
    data = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    assert "jobs" in data
    on = data.get("on", data.get(True))
    assert on
    text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    for line in text.splitlines():
        if "uses:" in line:
            assert "actions/" in line and "@v" in line  # official actions, major versions only


def test_daily_has_guards():
    data = yaml.safe_load((ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8"))
    on = data.get("on", data.get(True))
    # One hourly trigger; scripts/ci_mode.py decides by the clock which of them does any work.
    assert [e["cron"] for e in on["schedule"]] == ["20 4-17 * * *"] and "workflow_dispatch" in on
    assert data["concurrency"]["cancel-in-progress"] is False
    assert data["permissions"]["contents"] == "write"
    job = data["jobs"]["make-video"]
    assert "CHANNEL" in job["if"] and job["timeout-minutes"] <= 120


@pytest.mark.skipif(shutil.which("actionlint") is None, reason="actionlint not installed")
def test_actionlint():
    res = subprocess.run(["actionlint", str(ROOT / ".github/workflows/daily.yml"),
                          str(ROOT / ".github/workflows/ci.yml")], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr


def test_daily_workflow_resilience_wiring():
    text = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert data["permissions"]["issues"] == "write"
    assert data["jobs"]["make-video"]["env"]["PYTHONUNBUFFERED"] == "1"
    assert "pytest" not in text  # tests belong to ci.yml
    assert ".cache/piper" in text and ".cache/tts" in text
    assert "daily-run-failed" in text and "GITHUB_STEP_SUMMARY" not in text  # summary is written by the CLI
    inputs = (data.get("on") or data.get(True))["workflow_dispatch"]["inputs"]
    assert {"dry_run", "kind", "language", "preflight"} <= set(inputs)


# ---------- mode decision (YouTube secrets missing) ----------

def _mode(**env):
    import importlib.util
    spec = importlib.util.spec_from_file_location("ci_mode", ROOT / "scripts" / "ci_mode.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # Scheduled runs pass a clock gate: pin the time inside the daily window and use an empty history.
    base = {"EVENT_NAME": "schedule", "HAVE_YT_ID": "true", "HAVE_YT_SECRET": "true", "HAVE_YT_TOKEN": "true",
            "NOW": "2027-01-04T19:00:00+05:30", "HISTORY_FILE": str(ROOT / "no-such-history.json")}
    base.update(env)
    return mod.decide(base)


def test_mode_scheduled_with_all_secrets_publishes():
    out = _mode()
    assert out["mode"] == "publish" and out["dry"] == "false" and out["run"] == "true"


def test_mode_scheduled_without_secrets_dry_runs_once_per_day():
    first = _mode(HAVE_YT_TOKEN="false", DRY_ARTIFACTS_TODAY="0")
    assert first["mode"] == "auto_dry" and first["dry"] == "true" and "YouTube secrets missing: dry run only" in first["message"]
    assert "YOUTUBE_REFRESH_TOKEN" in first["message"]
    later = _mode(HAVE_YT_ID="false", DRY_ARTIFACTS_TODAY="1")
    assert later["mode"] == "skip" and later["run"] == "false"


def test_mode_manual_publish_without_secrets_fails_fast():
    out = _mode(EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="false", HAVE_YT_SECRET="false")
    assert out["mode"] == "fail" and out["run"] == "false" and "YouTube secrets missing" in out["message"]


def test_mode_manual_dry_and_preflight_never_need_secrets():
    assert _mode(EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="true", HAVE_YT_ID="false")["mode"] == "dry_run"
    assert _mode(EVENT_NAME="workflow_dispatch", INPUT_PREFLIGHT="true", HAVE_YT_ID="false")["mode"] == "preflight"


def test_daily_workflow_decides_before_installing_and_never_rebases():
    text = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    assert text.index("scripts/ci_mode.py") < text.index("actions/setup-python")
    assert "dry-run-${{ steps.mode.outputs.day }}" in text
    assert "git pull --rebase" not in text and "merge_history.py" in text


# ---------- metadata hardening ----------

def test_control_characters_removed_but_hindi_joiners_kept():
    assert metadata.clean("a\x00b\u200bc\x07d") == "abcd"
    assert "\u200d" in metadata.clean("क्\u200dष")


def test_can_upload_scope():
    assert youtube.can_upload("https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.force-ssl")
    assert not youtube.can_upload("https://www.googleapis.com/auth/youtube.readonly")
