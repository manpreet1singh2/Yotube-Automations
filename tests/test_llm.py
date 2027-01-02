from __future__ import annotations

import json
import logging

import pytest
import requests

from wealthdocs.config import Config
from wealthdocs.llm import GeminiLLM, LLMError, MockLLM, extract_json, get_llm

KEY = "AIzaSyFAKE-SECRET-KEY-123"
CFG = {"gemini": {"text_models": ["m-a", "m-b"], "review_models": ["m-b"], "use_search_grounding": True,
                  "requests_per_minute": 600, "max_retries": 3}}


class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {}

    def json(self):
        return self._body


def ok(text):
    return Resp(200, {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]})


def models(*names):
    return Resp(200, {"models": [{"name": "models/" + n, "supportedGenerationMethods": ["generateContent"]} for n in names]})


class Fake:
    """Scripted HTTP layer: routes by URL suffix; each route is a list of responses (last one repeats)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, headers=None, params=None, json=None, timeout=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": json, "params": params})
        for suffix, queue in self.routes.items():
            if url.endswith(suffix):
                item = queue.pop(0) if len(queue) > 1 else queue[0]
                if isinstance(item, Exception):
                    raise item
                return item
        raise AssertionError("unexpected url " + url)


def make(monkeypatch, routes, cfg=CFG):
    fake = Fake(routes)
    monkeypatch.setattr("wealthdocs.llm.client.requests.request", fake)
    sleeps = []
    llm = GeminiLLM(Config(cfg), api_key=KEY, sleep=sleeps.append, clock=lambda: 0.0)
    return llm, fake, sleeps


def test_discovery_picks_first_available_and_key_only_in_header(monkeypatch):
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-b", "other")], "m-b:generateContent": [ok("hello")]})
    assert llm.text("hi") == "hello"
    gen = [c for c in fake.calls if c["url"].endswith("generateContent")][0]
    assert gen["headers"]["x-goog-api-key"] == KEY
    assert all(KEY not in c["url"] for c in fake.calls)
    assert all(KEY not in json.dumps(c["body"] or {}) for c in fake.calls)
    assert llm.models_for("text")[0] == "m-b"


def test_fallback_to_best_flash_when_configured_missing(monkeypatch):
    avail = models("gemini-9-pro", "gemini-9-flash-preview", "gemini-9-flash", "gemini-9-flash-tts", "gemini-9-flash-lite")
    llm, _, _ = make(monkeypatch, {"/models": [avail], "gemini-9-flash:generateContent": [ok("x")]})
    assert llm.models_for("text")[0] == "gemini-9-flash"
    assert "gemini-9-flash-tts" not in llm.models_for("text")
    assert llm.text("q") == "x"


def test_no_usable_model_is_clear_error(monkeypatch):
    llm, _, _ = make(monkeypatch, {"/models": [models("only-pro")]})
    with pytest.raises(LLMError):
        llm.text("q")


def test_429_retry_honours_delay_then_succeeds(monkeypatch):
    body = {"error": {"message": "slow", "details": [{"retryDelay": "7s"}]}}
    llm, fake, sleeps = make(monkeypatch, {"/models": [models("m-a")],
                                           "m-a:generateContent": [Resp(429, body), Resp(503, {}), ok("done")]})
    assert llm.text("q") == "done"
    assert any(s >= 7 for s in sleeps)
    assert len([c for c in fake.calls if c["url"].endswith("generateContent")]) == 3


def test_daily_quota_falls_through_to_next_model(monkeypatch):
    body = {"error": {"message": "quota", "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}]}]}}
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a", "m-b")], "m-a:generateContent": [Resp(429, body)],
                                      "m-b:generateContent": [ok("from b")]})
    assert llm.text("q") == "from b"


def test_all_models_exhausted_raises_without_key(monkeypatch):
    body = {"error": {"message": "key %s PerDay" % KEY}}
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a", "m-b")], "generateContent": [Resp(429, body)]})
    with pytest.raises(LLMError) as err:
        llm.text("q")
    assert KEY not in str(err.value)


def test_network_error_never_leaks_key(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    exc = requests.ConnectionError("failed for url https://x/?key=%s" % KEY)
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [exc]})
    with pytest.raises(LLMError) as err:
        llm.text("q")
    assert KEY not in str(err.value)
    assert KEY not in caplog.text


def test_invalid_json_reasked_once(monkeypatch):
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [ok("not json at all"), ok('{"a": 1}')]})
    assert llm.json("give json") == {"a": 1}
    posts = [c for c in fake.calls if c["method"] == "POST"]
    assert len(posts) == 2 and "not valid JSON" in posts[1]["body"]["contents"][0]["parts"][0]["text"]


def test_invalid_json_twice_raises(monkeypatch):
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [ok("nope")]})
    with pytest.raises(LLMError):
        llm.json("x")


def test_json_mode_sends_schema(monkeypatch):
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [ok("[1,2]")]})
    schema = {"type": "array", "items": {"type": "integer"}}
    assert llm.json("x", schema=schema) == [1, 2]
    gen = fake.calls[-1]["body"]["generationConfig"]
    assert gen["responseMimeType"] == "application/json" and gen["responseSchema"] == schema


def test_schema_rejected_retries_without_schema(monkeypatch):
    bad = Resp(400, {"error": {"message": "Invalid responseSchema field"}})
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [bad, ok('{"z": 2}')]})
    assert llm.json("x", schema={"type": "object"}) == {"z": 2}
    assert "responseSchema" not in fake.calls[-1]["body"]["generationConfig"]


def test_grounding_fallback_when_refused(monkeypatch):
    refused = Resp(400, {"error": {"message": "Search Grounding is not supported"}})
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [refused, ok("plain")]})
    assert llm.text("q", grounded=True) == "plain"
    assert llm.can_ground is False
    posts = [c for c in fake.calls if c["method"] == "POST"]
    assert "tools" in posts[0]["body"] and "tools" not in posts[1]["body"]
    llm.text("again", grounded=True)  # no more grounded attempts
    assert "tools" not in fake.calls[-1]["body"]


def test_grounding_success_sets_can_ground(monkeypatch):
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [ok("sourced")]})
    assert llm.text("q", grounded=True) == "sourced"
    assert llm.can_ground is True


def test_can_ground_probe_false_when_quota(monkeypatch):
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a")],
                                   "m-a:generateContent": [Resp(429, {"error": {"message": "PerDay"}}), ok("ok")]})
    assert llm.can_ground is False


def test_grounding_disabled_by_config(monkeypatch):
    cfg = {"gemini": dict(CFG["gemini"], use_search_grounding=False)}
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [ok("t")]}, cfg)
    llm.text("q", grounded=True)
    assert "tools" not in fake.calls[-1]["body"] and llm.can_ground is False


def test_rate_limiter_spaces_requests(monkeypatch):
    t = {"now": 0.0}
    fake = Fake({"/models": [models("m-a")], "m-a:generateContent": [ok("x")]})
    monkeypatch.setattr("wealthdocs.llm.client.requests.request", fake)
    sleeps = []
    cfg = {"gemini": dict(CFG["gemini"], requests_per_minute=6)}
    llm = GeminiLLM(Config(cfg), api_key=KEY, sleep=lambda s: (sleeps.append(s), t.__setitem__("now", t["now"] + s)), clock=lambda: t["now"])
    llm.text("a")
    llm.text("b")
    assert sum(sleeps) >= 10 * 2 - 0.1  # 3 requests (list + 2 calls) at 10 s spacing


def test_models_list_failure_uses_configured(monkeypatch):
    llm, _, _ = make(monkeypatch, {"/models": [Resp(500, {})], "m-a:generateContent": [ok("fine")]})
    llm.max_retries = 0
    assert llm.text("q") == "fine"


def test_extract_json_variants():
    assert extract_json('```json\n{"a": [1, 2,]}\n```') == {"a": [1, 2]}
    assert extract_json('Sure! Here: [{"x": 1}] hope that helps') == [{"x": 1}]
    assert extract_json('{"a": "text", "b": [1, 2') == {"a": "text", "b": [1, 2]}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_get_llm_mock_and_missing_key(monkeypatch):
    assert isinstance(get_llm(Config({}, mock=True)), MockLLM)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(LLMError):
        get_llm(Config(CFG))


def test_mock_llm_offline():
    m = MockLLM()
    assert m.can_ground is False and m.json("x") == {} and isinstance(m.text("x"), str)


# ---------------------------------------------------------------- live-run lessons

def finish(reason, text=""):
    parts = [{"text": text}] if text else []
    return Resp(200, {"candidates": [{"content": {"parts": parts}, "finishReason": reason}],
                      "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 7, "thoughtsTokenCount": 3}})


def test_503_falls_through_to_next_model_then_comes_back(monkeypatch):
    llm, fake, sleeps = make(monkeypatch, {"/models": [models("m-a", "m-b")],
                                           "m-a:generateContent": [Resp(503, {"error": {"message": "high demand"}}), Resp(503, {}), ok("a back")],
                                           "m-b:generateContent": [ok("from b")]})
    assert llm.text("q") == "from b"  # m-a overloaded: only one quick retry, then the next model
    assert len([c for c in fake.calls if c["url"].endswith("m-a:generateContent")]) == 2
    llm._cool.clear()  # cooldown over: the first model is tried first again
    assert llm.text("again") == "a back"


def test_all_models_overloaded_fails_api_wide_after_second_pass(monkeypatch):
    llm, _, sleeps = make(monkeypatch, {"/models": [models("m-a", "m-b")], "generateContent": [Resp(503, {})]})
    with pytest.raises(LLMError) as err:
        llm.text("q")
    assert err.value.api_wide is True and 30 in sleeps


def test_max_tokens_retries_with_bigger_budget(monkeypatch):
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a")],
                                      "m-a:generateContent": [finish("MAX_TOKENS", '[{"a": 1'), ok('[{"a": 1}]')]})
    assert llm.json("x", max_output_tokens=1000) == [{"a": 1}]
    posts = [c for c in fake.calls if c["method"] == "POST"]
    assert posts[1]["body"]["generationConfig"]["maxOutputTokens"] == 2000
    assert llm.calls[0]["finish"] == "MAX_TOKENS" and llm.calls[0]["thought_tokens"] == 3


def test_failed_json_is_saved_for_debugging_without_key(monkeypatch, tmp_path):
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [ok("garbage " + KEY)]})
    llm.debug_dir = tmp_path
    with pytest.raises(LLMError):
        llm.json("my prompt", label="outline")
    files = list(tmp_path.glob("*.txt"))
    assert files and all(KEY not in f.read_text() and "my prompt" in f.read_text() for f in files)


def test_thinking_config_rejected_is_dropped(monkeypatch):
    bad = Resp(400, {"error": {"message": "Request contains an invalid argument."}})
    llm, fake, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [bad, ok("fine")]})
    assert llm.text("q") == "fine"
    assert "thinkingConfig" not in fake.calls[-1]["body"]["generationConfig"]


def test_api_wide_flag():
    assert LLMError("x").api_wide is False
    with pytest.raises(LLMError) as e:
        GeminiLLM(Config({}), api_key=None)
    assert e.value.api_wide is True


def test_api_wide_by_failure_type(monkeypatch):
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [Resp(403, {"error": {"message": "API key not valid"}})]})
    with pytest.raises(LLMError) as e:
        llm.text("q")
    assert e.value.api_wide is True
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [Resp(400, {"error": {"message": "bad prompt"}})]})
    with pytest.raises(LLMError) as e:
        llm.text("q")
    assert e.value.api_wide is False
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a", "m-b")], "generateContent": [finish("SAFETY")]})
    with pytest.raises(LLMError) as e:
        llm.text("q")
    assert e.value.api_wide is False
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [ok("nope")]})
    with pytest.raises(LLMError) as e:
        llm.json("q")
    assert e.value.api_wide is False
    llm, _, _ = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [requests.ConnectionError("x")]})
    with pytest.raises(LLMError) as e:
        llm.text("q")
    assert e.value.api_wide is True


def test_grounding_429_without_hint_is_refused_at_once(monkeypatch):
    refused = Resp(429, {"error": {"message": "You exceeded your current quota", "status": "RESOURCE_EXHAUSTED"}})
    llm, fake, sleeps = make(monkeypatch, {"/models": [models("m-a")], "m-a:generateContent": [refused, ok("plain")]})
    assert llm.text("q", grounded=True) == "plain"
    assert llm.can_ground is False and all(x < 1 for x in sleeps)
    assert len([c for c in fake.calls if c["method"] == "POST"]) == 2
