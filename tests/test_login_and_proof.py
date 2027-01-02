"""Dead YouTube login, proof of publication, next-day health check, owner notifications, workflow wiring."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

from wealthdocs import __main__ as cli
from wealthdocs import pipeline, report
from wealthdocs.config import Config
from wealthdocs.history import History
from wealthdocs.publish import proof, youtube

ROOT = Path(__file__).resolve().parent.parent
SECRETS = {"YOUTUBE_CLIENT_ID": "cid-SECRET1", "YOUTUBE_CLIENT_SECRET": "csec-SECRET2",
           "YOUTUBE_REFRESH_TOKEN": "rtok-SECRET3"}


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ci_mode = load_script("ci_mode")
notify = load_script("notify")


class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {}

    def json(self):
        return self._body


class Net:
    """Routes requests.request by (method, url needle); each route may be a list consumed in order."""

    def __init__(self, monkeypatch):
        self.routes, self.calls = [], []
        monkeypatch.setattr(youtube.requests, "request", self)
        monkeypatch.setattr(youtube, "_sleep", lambda s: None)

    def add(self, method, needle, *responses):
        self.routes.append([method, needle, list(responses)])

    def __call__(self, method, url, **kw):
        self.calls.append((method, url))
        for r in self.routes:
            if r[0] == method and r[1] in url:
                item = r[2].pop(0) if len(r[2]) > 1 else r[2][0]
                if isinstance(item, Exception):
                    raise item
                return item
        raise AssertionError("unexpected request %s %s" % (method, url))


def make_cfg(monkeypatch, tmp_path=None, mock=False, creds=True):
    for k, v in SECRETS.items():
        if creds:
            monkeypatch.setenv(k, v)
        else:
            monkeypatch.delenv(k, raising=False)
    return Config({"channel": {"timezone": "Asia/Kolkata"}, "publish": {"privacy": "public"}},
                  root=tmp_path or ROOT, mock=mock)


# ---- login classification -----------------------------------------------------------------------------
def test_refresh_invalid_grant_is_dead_not_temporary(monkeypatch):
    cfg = make_cfg(monkeypatch)
    net = Net(monkeypatch)
    net.add("POST", "oauth2", Resp(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."}))
    with pytest.raises(youtube.LoginDead) as exc:
        youtube.refresh_access_token(cfg)
    assert exc.value.code == "invalid_grant" and not any(v in str(exc.value) for v in SECRETS.values())
    assert len(net.calls) == 1  # no pointless retries
    assert youtube.login_state(cfg)[0] == "dead"


def test_refresh_mismatched_client_is_dead(monkeypatch):
    cfg = make_cfg(monkeypatch)
    Net(monkeypatch).add("POST", "oauth2", Resp(401, {"error": "invalid_client"}))
    state, detail = youtube.login_state(cfg)
    assert state == "dead" and "invalid_client" in detail


def test_outage_is_temporary_after_retries(monkeypatch):
    cfg = make_cfg(monkeypatch)
    net = Net(monkeypatch)
    net.add("POST", "oauth2", Resp(503, {}))
    assert youtube.login_state(cfg)[0] == "temporary" and len(net.calls) == 4
    net2 = Net(monkeypatch)
    net2.add("POST", "oauth2", youtube.requests.Timeout("slow"))
    assert youtube.login_state(cfg)[0] == "temporary"


def test_login_without_upload_permission_is_dead(monkeypatch):
    cfg = make_cfg(monkeypatch)
    Net(monkeypatch).add("POST", "oauth2", Resp(200, {"access_token": "t", "scope": "https://www.googleapis.com/auth/youtube.readonly"}))
    assert youtube.login_state(cfg)[0] == "dead"


def test_login_ok_and_missing(monkeypatch):
    cfg = make_cfg(monkeypatch)
    Net(monkeypatch).add("POST", "oauth2", Resp(200, {"access_token": "t"}))
    assert youtube.login_state(cfg)[0] == "ok"
    assert youtube.login_state(make_cfg(monkeypatch, creds=False))[0] == "missing"


# ---- ci_mode: dead login behaves like missing secrets -------------------------------------------------
def mode(**env):
    # 19:00 India time, no history file: inside the window of the schedule gate, before the last chance
    base = {"EVENT_NAME": "schedule", "HAVE_YT_ID": "true", "HAVE_YT_SECRET": "true", "HAVE_YT_TOKEN": "true",
            "NOW": "2027-01-02T19:00:00+05:30", "HISTORY_FILE": "/nonexistent/history.json"}
    base.update(env)
    return ci_mode.decide(base)


def test_classify_reply():
    assert ci_mode.classify_reply(200, '{"access_token":"x"}')[0] == "ok"
    assert ci_mode.classify_reply(400, '{"error":"invalid_grant"}') == ("dead", "invalid_grant (HTTP 400)")
    assert ci_mode.classify_reply(401, '{"error":"invalid_client"}')[0] == "dead"
    for status, body in [(401, ""), (400, "<html>Bad Request</html>"), (400, '{"error":"invalid_request"}'),
                         (401, '{"error":"server_error"}'), (400, "[1]"), (403, '{"error":"invalid_grant"}')]:
        assert ci_mode.classify_reply(status, body)[0] == "temporary", (status, body)
    assert ci_mode.classify_reply(503, "")[0] == "temporary" and ci_mode.classify_reply(0, "")[0] == "temporary"
    assert ci_mode.classify_reply(200, '{"access_token":"x","scope":"https://www.googleapis.com/auth/youtube.readonly"}')[0] == "dead"


def test_dead_code_lists_are_equal_in_both_files():
    assert tuple(ci_mode.DEAD_CODES) == tuple(youtube.LOGIN_DEAD_CODES)


def test_probe_never_raises_and_treats_every_exception_as_temporary():
    def boom():
        raise RuntimeError("cut connection")
    assert ci_mode.probe_login(SECRETS, post=boom, sleep=lambda s: None)[0] == "temporary"


def test_main_always_writes_outputs_even_when_the_probe_or_decide_explodes(monkeypatch, tmp_path):
    out_file = tmp_path / "out"
    for k, v in {"EVENT_NAME": "schedule", "HAVE_YT_ID": "true", "HAVE_YT_SECRET": "true", "HAVE_YT_TOKEN": "true",
                 "GITHUB_OUTPUT": str(out_file), "NOW": "2027-01-02T19:00:00+05:30",
                 "HISTORY_FILE": str(tmp_path / "none.json")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(ci_mode, "probe_login", lambda env: (_ for _ in ()).throw(ValueError("x")))
    assert ci_mode.main() == 0
    text = out_file.read_text()
    assert "mode=defer" in text or "mode=publish" in text
    for key in ci_mode.OUTPUT_KEYS:
        assert key + "=" in text
    out_file.write_text("")
    monkeypatch.setattr(ci_mode, "decide", lambda env: (_ for _ in ()).throw(ValueError("x")))
    assert ci_mode.main() == 1 and "mode=fail" in out_file.read_text()


def test_refresh_unknown_400_is_not_dead(monkeypatch):
    cfg = make_cfg(monkeypatch)
    net = Net(monkeypatch)
    net.add("POST", "oauth2", Resp(400, {"error": "invalid_request"}))
    with pytest.raises(youtube.UploadError) as exc:
        youtube.refresh_access_token(cfg)
    assert not isinstance(exc.value, youtube.LoginDead) and len(net.calls) == 4
    assert youtube.login_state(cfg)[0] == "temporary"


def test_probe_retries_outage_then_reports_temporary_and_never_leaks():
    replies = [(503, ""), (0, ""), (500, "")]
    sleeps = []
    state, _detail = ci_mode.probe_login(SECRETS, post=lambda: replies.pop(0), sleep=sleeps.append)
    assert state == "temporary" and len(sleeps) == 2 and not replies
    state, detail = ci_mode.probe_login(SECRETS, post=lambda: (400, '{"error":"invalid_grant"}'), sleep=sleeps.append)
    assert state == "dead" and not any(v in detail for v in SECRETS.values())
    assert ci_mode.probe_login(SECRETS, post=iter([(503, ""), (200, '{"access_token":"a"}')]).__next__, sleep=lambda s: None)[0] == "ok"


def test_dead_login_scheduled_is_one_dry_run_per_day_with_issue_flag():
    first = mode(LOGIN_STATE="dead", LOGIN_DETAIL="invalid_grant (HTTP 400)", DRY_ARTIFACTS_TODAY="0")
    assert first["mode"] == "auto_dry" and first["dry"] == "true" and first["run"] == "true"
    assert first["login_dead"] == "true" and "invalid_grant" in first["login_detail"]
    later = mode(LOGIN_STATE="dead", DRY_ARTIFACTS_TODAY="1")
    assert later["mode"] == "skip" and later["run"] == "false" and later["login_dead"] == "true"


def test_dead_login_manual_publish_fails_fast_but_dry_run_and_preflight_do_not_care():
    out = mode(EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="false", LOGIN_STATE="dead")
    assert out["mode"] == "fail" and out["run"] == "false" and out["login_dead"] == "true"
    assert mode(EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="true", LOGIN_STATE="dead")["mode"] == "dry_run"
    assert mode(EVENT_NAME="workflow_dispatch", INPUT_PREFLIGHT="true", LOGIN_STATE="dead")["mode"] == "preflight"


def test_google_outage_defers_unless_last_chance_or_manual():
    early = mode(LOGIN_STATE="temporary")
    assert early["mode"] == "defer" and early["run"] == "false" and early["login_dead"] == "false"
    assert mode(LOGIN_STATE="temporary", NOW="2027-01-02T20:30:00+05:30")["mode"] == "publish"
    assert mode(EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="false", LOGIN_STATE="temporary")["mode"] == "publish"


def test_working_login_and_default_still_publish():
    assert mode(LOGIN_STATE="ok")["mode"] == "publish" and mode()["mode"] == "publish"
    assert mode(LOGIN_STATE="dead", HAVE_YT_TOKEN="false")["login_dead"] == "false"  # missing secret, not a dead login


def test_main_writes_outputs_and_probes_only_when_publishing(monkeypatch, tmp_path):
    out_file = tmp_path / "out"
    for k, v in {"EVENT_NAME": "schedule", "HAVE_YT_ID": "true", "HAVE_YT_SECRET": "true", "HAVE_YT_TOKEN": "true",
                 "GITHUB_OUTPUT": str(out_file), "DRY_ARTIFACTS_TODAY": "0", "NOW": "2027-01-02T19:00:00+05:30",
                 "HISTORY_FILE": str(tmp_path / "none.json")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(ci_mode, "probe_login", lambda env: ("dead", "invalid_grant (HTTP 400)"))
    assert ci_mode.main() == 0
    text = out_file.read_text()
    assert "mode=auto_dry" in text and "login_dead=true" in text and "login_detail=invalid_grant" in text
    monkeypatch.setenv("HAVE_YT_TOKEN", "false")
    monkeypatch.setattr(ci_mode, "probe_login", lambda env: pytest.fail("no secrets, nothing to probe"))
    assert ci_mode.main() == 0


# ---- the CLI stops at once on a dead login ------------------------------------------------------------
def test_cli_dead_login_stops_before_any_work(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch, tmp_path)
    monkeypatch.setattr(pipeline.youtube, "login_state", lambda c: ("dead", "invalid_grant (HTTP 400)"))
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: pytest.fail("must not start the pipeline"))
    monkeypatch.setattr(cli.config, "load", lambda mock=False: cfg)
    assert cli.main(["run"]) == 1
    result = json.loads((tmp_path / "work" / "run-result.json").read_text())
    assert result["status"] == "failed" and result["login_dead"] is True and "invalid_grant" in result["login_detail"]


def test_cli_health_failure_never_blocks_and_alerts_reach_the_result(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch, tmp_path)
    monkeypatch.setattr(pipeline.youtube, "login_state", lambda c: ("ok", ""))
    monkeypatch.setattr(pipeline.proof, "health_check", lambda c, h: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: {
        "date": "2027-01-02", "published": True, "video_id": "V", "url": "u",
        "proof": {"problems": ["YouTube set the video to 'private' although 'public' was requested."]}})
    monkeypatch.setattr(cli.config, "load", lambda mock=False: cfg)
    assert cli.main(["run"]) == 0
    result = json.loads((tmp_path / "work" / "run-result.json").read_text())
    assert result["status"] == "published" and len(result["alerts"]) == 1 and "private" in result["alerts"][0]
    assert "Needs your attention" in report.markdown(result)


# ---- proof of publication -----------------------------------------------------------------------------
GOOD = {"checked": True, "exists": True, "privacy": "public", "upload_status": "processed",
        "processing_status": "succeeded", "failure_reason": "", "rejection_reason": "", "blocked_regions": [], "error": ""}


def test_problems_in_plain_words():
    assert proof.problems_in(GOOD, "public") == []
    assert proof.problems_in(None, "public") == [] and proof.problems_in({"checked": False}, "public") == []
    locked = proof.problems_in(dict(GOOD, privacy="private"), "public")
    assert "'private' although 'public' was requested" in locked[0] and "cannot see it" in locked[0]
    rej = proof.problems_in(dict(GOOD, upload_status="rejected", rejection_reason="duplicate"), "public")
    assert "rejected" in rej[0] and "duplicate" in rej[0]
    assert "removed" in proof.problems_in(dict(GOOD, exists=False), "public")[0]
    assert "blocked in 2" in proof.problems_in(dict(GOOD, blocked_regions=["DE", "FR"]), "public")[0]


def test_video_facts_reads_status_and_survives_outages(monkeypatch):
    net = Net(monkeypatch)
    net.add("GET", "/youtube/v3/videos", Resp(200, {"items": [{"status": {"privacyStatus": "private", "uploadStatus": "processed"},
                                                               "processingDetails": {"processingStatus": "succeeded"},
                                                               "contentDetails": {"regionRestriction": {"blocked": ["DE"]}}}]}))
    f = youtube.video_facts("tok", "V1")
    assert f["checked"] and f["exists"] and f["privacy"] == "private" and f["blocked_regions"] == ["DE"]
    net = Net(monkeypatch)
    net.add("GET", "/youtube/v3/videos", Resp(200, {"items": []}))
    f = youtube.video_facts("tok", "V1")
    assert f["checked"] is True and f["exists"] is False
    net = Net(monkeypatch)
    net.add("GET", "/youtube/v3/videos", Resp(503, {}))
    f = youtube.video_facts("tok", "V1")
    assert f["checked"] is False and f["error"]
    net = Net(monkeypatch)
    net.add("GET", "/youtube/v3/videos", youtube.requests.Timeout("x"))
    assert youtube.video_facts("tok", "V1")["checked"] is False


def test_summarize_records_unchecked_as_note_not_problem():
    s = proof.summarize({"checked": False, "error": "Timeout"}, "public")
    assert s["checked"] is False and s["problems"] == [] and "Timeout" in s["note"]
    assert proof.summarize(dict(GOOD, privacy="private"), "public")["problems"]


def test_upload_returns_facts_even_if_youtube_locked_the_video(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch, tmp_path)
    net = Net(monkeypatch)
    net.add("POST", "oauth2", Resp(200, {"access_token": "T"}))
    net.add("GET", "/youtube/v3/channels", Resp(200, {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU"}}}]}))
    net.add("GET", "/youtube/v3/playlistItems", Resp(200, {"items": []}))
    net.add("POST", "upload/youtube/v3/videos", Resp(200, headers={"Location": "https://up.example/s"}))
    net.add("PUT", "up.example", Resp(200, {"id": "VID9"}))
    net.add("GET", "/youtube/v3/videos", Resp(200, {"items": [{"status": {"privacyStatus": "private", "uploadStatus": "processed"},
                                                               "processingDetails": {"processingStatus": "succeeded"}}]}))
    mp4 = tmp_path / "v.mp4"
    mp4.write_bytes(b"x" * 100)
    from wealthdocs.models import RenderResult
    out = youtube.upload(cfg, {"title": "t", "description": "d", "privacy": "public"},
                         RenderResult(path=str(mp4), duration=1, width=1, height=1))
    s = proof.summarize(out["facts"], "public")
    assert out["video_id"] == "VID9" and s["privacy"] == "private" and s["problems"]


def test_prove_upload_waits_for_processing(monkeypatch):
    net = Net(monkeypatch)
    net.add("GET", "/youtube/v3/videos",
            Resp(200, {"items": [{"status": {"privacyStatus": "public", "uploadStatus": "uploaded"}, "processingDetails": {"processingStatus": "processing"}}]}),
            Resp(200, {"items": [{"status": {"privacyStatus": "public", "uploadStatus": "processed"}, "processingDetails": {"processingStatus": "succeeded"}}]}))
    f = youtube.prove_upload("tok", "V", polls=4, delay=0)
    assert f["processing_status"] == "succeeded" and len(net.calls) == 2


# ---- next-day health check ----------------------------------------------------------------------------
def history_with(cfg, **entry):
    h = History.load(cfg)
    h.record(dt.date(2027, 1, 1), dict({"published": True, "video_id": "VPREV", "url": "https://www.youtube.com/watch?v=VPREV"}, **entry))
    h.record(dt.date(2027, 1, 2), {"published": False, "failed": True})
    return h


def test_health_flags_removed_rejected_blocked_and_private(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch, tmp_path)
    h = history_with(cfg)
    for facts, word in [({"items": []}, "removed"),
                        ({"items": [{"status": {"privacyStatus": "private", "uploadStatus": "processed"}}]}, "private"),
                        ({"items": [{"status": {"privacyStatus": "public", "uploadStatus": "rejected", "rejectionReason": "copyright"}}]}, "copyright"),
                        ({"items": [{"status": {"privacyStatus": "public", "uploadStatus": "processed"},
                                     "contentDetails": {"regionRestriction": {"blocked": ["US"]}}}]}, "blocked")]:
        net = Net(monkeypatch)
        net.add("POST", "oauth2", Resp(200, {"access_token": "T"}))
        net.add("GET", "/youtube/v3/videos", Resp(200, facts))
        out = proof.health_check(cfg, h)
        assert out["state"] == "problem" and word in out["detail"] and out["video_id"] == "VPREV" and out["date"] == "2027-01-01"
        assert any(word in a for a in report.alerts_of({}, out))


def test_health_ok_uses_requested_privacy_from_history(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch, tmp_path)
    h = history_with(cfg, proof={"requested_privacy": "unlisted"})
    net = Net(monkeypatch)
    net.add("POST", "oauth2", Resp(200, {"access_token": "T"}))
    net.add("GET", "/youtube/v3/videos", Resp(200, {"items": [{"status": {"privacyStatus": "unlisted", "uploadStatus": "processed"}}]}))
    assert proof.health_check(cfg, h)["state"] == "ok"
    assert len([c for c in net.calls if "/videos" in c[1]]) == 1


def test_health_is_silent_without_credentials_in_mock_and_on_errors(monkeypatch, tmp_path):
    h = history_with(make_cfg(monkeypatch, tmp_path))
    net = Net(monkeypatch)
    assert proof.health_check(make_cfg(monkeypatch, tmp_path, creds=False), h)["state"] == "unchecked"
    assert proof.health_check(make_cfg(monkeypatch, tmp_path, mock=True), h)["state"] == "unchecked"
    assert net.calls == []
    cfg = make_cfg(monkeypatch, tmp_path)
    net.add("POST", "oauth2", youtube.requests.Timeout("x"))
    assert proof.health_check(cfg, h)["state"] == "unchecked"  # never raises
    net2 = Net(monkeypatch)
    net2.add("POST", "oauth2", Resp(200, {"access_token": "T"}))
    net2.add("GET", "/youtube/v3/videos", Resp(500, {}))
    out = proof.health_check(cfg, h)
    assert out["state"] == "unchecked" and not out["problems"]  # an outage is not "the video is gone"
    assert proof.health_check(cfg, History.load(make_cfg(monkeypatch, tmp_path / "empty")))["state"] == "none"


def test_health_skips_mock_video_ids(monkeypatch, tmp_path):
    cfg = make_cfg(monkeypatch, tmp_path)
    h = History.load(cfg)
    h.record(dt.date(2027, 1, 1), {"published": True, "video_id": "MOCKVIDEO01"})
    assert proof.latest_published(h) is None


# ---- owner notifications ------------------------------------------------------------------------------
def test_login_issue_text_has_the_exact_fix_steps():
    body = notify.body_login("invalid_grant (HTTP 400)", "https://github.com/x/actions/runs/1")
    for needle in ("Google Auth Platform > Audience", "Publish app", "python scripts/youtube_auth.py --port 8080",
                   "http://127.0.0.1:8080", "Desktop", "YOUTUBE_REFRESH_TOKEN", "invalid_grant", "closes itself",
                   "actions/runs/1"):
        assert needle in body, needle
    assert "rtok" not in body


def test_failure_and_attention_bodies():
    fail = notify.body_failure({"status": "failed", "date": "2027-01-02", "reason": "all rejected",
                                "attempts": [{"subject": "Alpha", "reason": "bad"}]}, "RUN")
    assert "all rejected" in fail and "- Alpha: bad" in fail and "stored spare script" in fail
    assert "WAS published" in notify.body_failure({"status": "published", "url": "U"}, "RUN")
    assert "read the red step" in notify.body_failure({}, "RUN")
    att = notify.body_attention({"alerts": ["Today's video (U): YouTube set the video to 'private'."]}, "RUN")
    assert "private" in att and "no second video" in att


class FakeGh:
    def __init__(self, issues):
        self.issues, self.calls = issues, []

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("issue", "list"):
            return json.dumps(self.issues)
        return ""


def run_notify(monkeypatch, tmp_path, cmd, result, issues, env=None):
    gh = FakeGh(issues)
    monkeypatch.setattr(notify, "_gh", gh)
    path = tmp_path / "run-result.json"
    if result is not None:
        path.write_text(json.dumps(result))
    assert notify.run(cmd, {"RUN_URL": "RUN", **(env or {})}, path) == 0
    return gh.calls


def test_login_issue_is_one_open_issue_updated_not_duplicated(monkeypatch, tmp_path):
    calls = run_notify(monkeypatch, tmp_path, "login", None, [{"number": 7, "title": notify.TITLE_LOGIN},
                                                              {"number": 8, "title": notify.TITLE_FAILURE}],
                       env={"LOGIN_DETAIL": "invalid_grant"})
    edits = [c for c in calls if c[:2] == ("issue", "edit")]
    assert len(edits) == 1 and edits[0][2] == "7" and not [c for c in calls if c[:2] == ("issue", "create")]
    calls = run_notify(monkeypatch, tmp_path, "login", None, [], env={"LOGIN_DETAIL": "x"})
    created = [c for c in calls if c[:2] == ("issue", "create")]
    assert len(created) == 1 and notify.LABEL in created[0] and notify.TITLE_LOGIN in created[0]


def test_failure_from_a_dead_login_opens_the_login_issue(monkeypatch, tmp_path):
    calls = run_notify(monkeypatch, tmp_path, "failure", {"status": "failed", "login_dead": True, "login_detail": "invalid_grant"}, [])
    assert notify.TITLE_LOGIN in [c for c in calls if c[:2] == ("issue", "create")][0]
    calls = run_notify(monkeypatch, tmp_path, "failure", {"status": "failed", "reason": "r"}, [])
    assert notify.TITLE_FAILURE in [c for c in calls if c[:2] == ("issue", "create")][0]


def test_attention_only_when_alerts(monkeypatch, tmp_path):
    assert not [c for c in run_notify(monkeypatch, tmp_path, "attention", {"status": "published", "alerts": []}, [])
                if c[:2] in (("issue", "create"), ("issue", "edit"))]
    calls = run_notify(monkeypatch, tmp_path, "attention", {"status": "published", "alerts": ["x"]}, [])
    assert notify.TITLE_ATTENTION in [c for c in calls if c[:2] == ("issue", "create")][0]


def test_success_closes_login_and_failure_issue_but_attention_only_when_healthy(monkeypatch, tmp_path):
    issues = [{"number": 1, "title": notify.TITLE_LOGIN}, {"number": 2, "title": notify.TITLE_FAILURE},
              {"number": 3, "title": notify.TITLE_ATTENTION}, {"number": 4, "title": "Other"}]
    closed = lambda calls: sorted(c[2] for c in calls if c[:2] == ("issue", "close"))  # noqa: E731
    healthy = {"status": "already_published", "alerts": [], "health": {"state": "ok"}}
    assert closed(run_notify(monkeypatch, tmp_path, "success", healthy, issues)) == ["1", "2", "3"]
    assert closed(run_notify(monkeypatch, tmp_path, "success", dict(healthy, alerts=["x"]), issues)) == ["1", "2"]
    assert closed(run_notify(monkeypatch, tmp_path, "success", dict(healthy, health={"state": "unchecked"}), issues)) == ["1", "2"]


def test_issue_text_is_scrubbed_capped_and_cannot_mention_anyone():
    nasty = ("Boom @elonmusk https://api.example.com/v1/x?key=AIza123&q=1 and access_token=ya29.SECRET "
             "refresh_token=1//abc client_secret=GOCSPX-x upload_id=u1 " + "x" * 1000)
    body = notify.body_failure({"status": "failed", "date": "2027-01-02", "reason": nasty,
                                "attempts": [{"subject": "@bob", "reason": nasty}] * 3}, "RUN")
    for leak in ("AIza123", "ya29", "1//abc", "GOCSPX", "u1 ", "?key", "@e", "@b"):
        assert leak not in body, leak
    assert "access_token=***" in body and "client_secret=***" in body and "@\u200belonmusk" in body
    assert max(len(line) for line in body.splitlines()) < 400
    many = notify.body_attention({"alerts": ["a" * 5000] * 50}, "RUN")
    assert len(notify.cap("z" * 70000)) < 65536 and len(many) < 60000


def test_notification_errors_never_fail_the_run(monkeypatch, tmp_path):
    def boom(*a):
        raise RuntimeError("gh exploded")
    monkeypatch.setattr(notify, "_gh", boom)
    assert notify.run("failure", {"RUN_URL": "x"}, tmp_path / "none.json") == 0


# ---- the workflow -------------------------------------------------------------------------------------
def workflow():
    text = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    return text, yaml.safe_load(text)


def test_workflow_parses_and_has_last_slot_and_reserve_wiring():
    text, data = workflow()
    on = data.get("on") or data.get(True)
    crons = [c["cron"] for c in on["schedule"]]
    assert crons == ["20 4-17 * * *"] and "github.event.schedule" not in text
    assert "use_reserve" in on["workflow_dispatch"]["inputs"]
    steps = data["jobs"]["make-video"]["steps"]
    names = [s.get("name", s.get("uses")) for s in steps]
    assert names.index("Decide what to do") < names.index("Make and publish today's video") \
        < names.index("Write a spare script (best effort)") < names.index("Save history and spare scripts to main")
    by = {s.get("name"): s for s in steps}
    make = by["Make and publish today's video"]
    assert "--use-reserve" in make["run"] and make["timeout-minutes"] <= 100
    assert make["env"]["LAST_SLOT"] == "${{ steps.mode.outputs.last_slot }}"
    assert "LAST_SLOT" not in data["jobs"]["make-video"]["env"]
    res = by["Write a spare script (best effort)"]
    assert res["continue-on-error"] is True and res["timeout-minutes"] <= 30 and "YOUTUBE" not in json.dumps(res["env"])
    assert data["jobs"]["make-video"]["timeout-minutes"] >= 100 + 0 and \
        data["jobs"]["make-video"]["timeout-minutes"] >= 70 + res["timeout-minutes"] + 15  # reserve start limit + step + commit
    assert by["Save history and spare scripts to main"]["run"].strip() == "python3 scripts/commit_state.py"
    assert "always()" in by["Save history and spare scripts to main"]["if"]


def test_workflow_secrets_only_where_needed():
    _text, data = workflow()
    for step in data["jobs"]["make-video"]["steps"]:
        env = json.dumps(step.get("env") or {})
        name = step.get("name", "")
        if "secrets.YOUTUBE_REFRESH_TOKEN" in env:
            assert name in ("Decide what to do", "Setup check (preflight)", "Make and publish today's video"), name
        if "secrets.GEMINI_API_KEY" in env:
            assert name in ("Setup check (preflight)", "Make and publish today's video", "Write a spare script (best effort)"), name
    assert "secrets." not in json.dumps(data["jobs"]["make-video"].get("env", {}))
    assert data["permissions"] == {"contents": "write", "issues": "write", "actions": "read"}


def test_reserve_config_block_and_scripts_compile():
    cfg = yaml.safe_load((ROOT / "config" / "channel.yaml").read_text(encoding="utf-8"))
    assert cfg["reserve"]["max"] == 3 and cfg["reserve"]["max_age_days"] == 21
    assert cfg["publish"]["privacy"] in ("public", "unlisted", "private")
    for name in ("ci_mode.py", "notify.py", "commit_state.py", "merge_history.py"):
        compile((ROOT / "scripts" / name).read_text(encoding="utf-8"), name, "exec")
