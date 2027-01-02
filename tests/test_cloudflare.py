from __future__ import annotations

import json

import pytest

from wealthdocs.config import Config
from wealthdocs.llm import ChainLLM, CloudflareLLM, GeminiLLM, LLMError, get_llm

TOKEN, ACCOUNT, KEY = "cf-secret-token-xyz", "acct0123456789abcdef", "AIza-gemini-secret"
CFG = {"llm": {"providers": ["gemini", "cloudflare"], "text_chain": ["gemini:g-a", "cloudflare:@cf/m1", "cloudflare:@cf/m2", "gemini:g-lite"],
               "review_chain": ["cloudflare:@cf/m1", "gemini:g-a"]},
       "cloudflare": {"free_neurons_per_day": 1000, "budget_fraction": 0.5,
                      "text_models": ["@cf/m1", "@cf/m2"], "review_models": ["@cf/m1"]},
       "gemini": {"text_models": ["g-a", "g-lite"], "review_models": ["g-a"], "requests_per_minute": 600, "max_retries": 1}}


class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._b, self.headers = status, body if body is not None else {}, headers or {}

    def json(self):
        return self._b


def cf_ok(text, neurons=10):
    return Resp(200, {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 5, "completion_tokens": 7}},
                {"cf-ai-neurons": str(neurons)})


def gem_ok(text):
    return Resp(200, {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]})


def models(*names):
    return Resp(200, {"models": [{"name": "models/" + n, "supportedGenerationMethods": ["generateContent"]} for n in names]})


class Net:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, url, headers=None, params=None, json=None, timeout=None):
        self.calls.append((url, headers, json))
        for key, q in self.routes.items():
            if (url.endswith(key) if key == "/models" else key in url):
                item = q.pop(0) if len(q) > 1 else q[0]
                if isinstance(item, Exception):
                    raise item
                return item
        raise AssertionError(url)


def setup(monkeypatch, routes, tmp_path, extra=None):
    net = Net(routes)
    monkeypatch.setattr("wealthdocs.llm.client.requests.request", net)
    monkeypatch.setattr("wealthdocs.llm.cloudflare.requests.request", net)
    data = json.loads(json.dumps(CFG))
    data.update(extra or {})
    cfg = Config(data, root=tmp_path)
    return cfg, net


def make_chain(cfg):
    gem = GeminiLLM(cfg, api_key=KEY, sleep=lambda s: None, clock=lambda: 0.0)
    cf = CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT, sleep=lambda s: None)
    return ChainLLM(cfg, {"gemini": gem, "cloudflare": cf}), gem, cf


def test_cloudflare_call_tracks_neurons_and_strips_notes(monkeypatch, tmp_path):
    cfg, net = setup(monkeypatch, {"chat/completions": [cf_ok('```json\n[{"a": 1}]\n```\nHope this helps!', 40)]}, tmp_path)
    cf = CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT)
    assert cf.json("p", system="s") == [{"a": 1}]
    assert cf.neurons == 40 and cf.summary()["neurons_this_run"] == 40
    url, headers, body = net.calls[0]
    assert headers["Authorization"] == "Bearer " + TOKEN and TOKEN not in url and ACCOUNT in url
    assert body["messages"][0]["role"] == "system" and body["model"] == "@cf/m1"


def test_cloudflare_free_plan_403_skips_model_and_budget_stops(monkeypatch, tmp_path):
    forbidden = Resp(403, {"errors": [{"message": "This model is not available on the Workers Free plan"}]})
    cfg, net = setup(monkeypatch, {"chat/completions": [forbidden, cf_ok("fine", 300), cf_ok("more", 300)]}, tmp_path)
    cf = CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT)
    assert cf.text("q") == "fine"          # m1 was 403 -> skipped for good, m2 answered
    assert cf.usable("@cf/m1") is False
    assert cf.text("q2") == "more" and cf.neurons == 600 > cf.budget == 500
    with pytest.raises(LLMError) as e:      # budget (50% of 1000) reached: no more calls, no errors from Cloudflare
        cf.text("q3")
    assert e.value.api_wide is True and len(net.calls) == 3


def test_cloudflare_empty_reasoning_answer_is_request_specific(monkeypatch, tmp_path):
    empty = Resp(200, {"choices": [{"message": {"content": None, "reasoning": "thinking"}}]}, {"cf-ai-neurons": "5"})
    cfg, _ = setup(monkeypatch, {"chat/completions": [empty]}, tmp_path)
    with pytest.raises(LLMError) as e:
        CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT).text("q")
    assert e.value.api_wide is False


def test_cloudflare_errors_never_contain_secrets(monkeypatch, tmp_path):
    bad = Resp(500, {"errors": [{"message": "oops %s %s" % (TOKEN, ACCOUNT)}]})
    cfg, _ = setup(monkeypatch, {"chat/completions": [bad]}, tmp_path)
    with pytest.raises(LLMError) as e:
        CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT).text("q")
    assert TOKEN not in str(e.value) and ACCOUNT not in str(e.value)


def test_chain_order_and_fallthrough_across_providers(monkeypatch, tmp_path):
    quota = Resp(429, {"error": {"message": "x", "details": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}})
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "g-a:generateContent": [quota], "g-lite:generateContent": [gem_ok("lite")],
                                   "chat/completions": [cf_ok("from cloudflare m1", 20)]}, tmp_path)
    llm, gem, cf = make_chain(cfg)
    assert llm.text("q") == "from cloudflare m1"        # gemini g-a out of quota -> next entry in the single chain
    assert [u.split("/")[-1] for u, _, _ in net.calls if "generateContent" in u] == ["g-a:generateContent"]
    assert llm.summary()["cloudflare"]["neurons_this_run"] == 20
    assert llm.text("again") == "from cloudflare m1"    # g-a is cooling: skipped without another request
    assert len([u for u, _, _ in net.calls if "g-a:generateContent" in u]) == 1


def test_chain_review_role_uses_its_own_order(monkeypatch, tmp_path):
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "chat/completions": [cf_ok('{"unsupported": []}', 5)]}, tmp_path)
    llm, _, _ = make_chain(cfg)
    assert llm.json("p", role="review") == {"unsupported": []}
    gen = [c for c in net.calls if not c[0].endswith("/models")]  # model discovery is a free GET, not a generation request
    assert "chat/completions" in gen[0][0] and len(gen) == 1


def test_chain_bad_json_on_one_model_tries_the_next(monkeypatch, tmp_path):
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "g-a:generateContent": [gem_ok("not json")],
                                   "chat/completions": [cf_ok("still not json"), cf_ok("nope"), cf_ok('{"ok": true}')]}, tmp_path)
    llm, _, _ = make_chain(cfg)
    assert llm.json("p") == {"ok": True}


def test_chain_api_wide_only_when_every_entry_is_unusable(monkeypatch, tmp_path):
    down = Resp(503, {})
    cfg, _ = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "generateContent": [down], "chat/completions": [Resp(500, {})]}, tmp_path)
    llm, _, _ = make_chain(cfg)
    with pytest.raises(LLMError) as e:
        llm.text("q")
    assert e.value.api_wide is True
    cfg, _ = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "generateContent": [Resp(400, {"error": {"message": "bad prompt"}})],
                                 "chat/completions": [Resp(400, {"errors": [{"message": "bad"}]})]}, tmp_path)
    llm, _, _ = make_chain(cfg)
    with pytest.raises(LLMError) as e:
        llm.text("q")
    assert e.value.api_wide is False


def test_get_llm_skips_cloudflare_without_secrets(monkeypatch, tmp_path):
    for name in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    data = json.loads(json.dumps(CFG))
    del data["llm"]["text_chain"]
    llm = get_llm(Config(data, root=tmp_path))
    assert isinstance(llm, GeminiLLM)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", TOKEN)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", ACCOUNT)
    assert isinstance(get_llm(Config(CFG, root=tmp_path)), ChainLLM)


def test_cloudflare_401_disables_it_for_the_run(monkeypatch, tmp_path):
    cfg, net = setup(monkeypatch, {"chat/completions": [Resp(401, {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]})]}, tmp_path)
    cf = CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT)
    with pytest.raises(LLMError) as e:
        cf.text("q")
    assert e.value.api_wide is True and cf.available is False and cf.usable("@cf/m1") is False


# ================================================================ chain authority, ceiling, reviewer allow-list, JSON repair

def _with(data_extra, tmp_path, routes, monkeypatch):
    extra = {}
    for k, v in data_extra.items():
        base = json.loads(json.dumps(CFG.get(k, {})))
        base.update(v)
        extra[k] = base
    return setup(monkeypatch, routes, tmp_path, extra)


def test_request_ceiling_stops_the_run_api_wide_without_more_requests(monkeypatch, tmp_path):
    cfg, net = _with({"llm": {"max_requests_per_run": 3}}, tmp_path, {"/models": [models("g-a", "g-lite")], "generateContent": [gem_ok("a")]}, monkeypatch)
    llm, gem, cf = make_chain(cfg)
    assert llm.req_budget.limit == 3 and gem.req_budget is llm.req_budget is cf.req_budget
    for _ in range(3):
        assert llm.text("q") == "a"
    before = len(net.calls)
    with pytest.raises(LLMError) as e:
        llm.text("one too many")
    assert e.value.api_wide is True and "ceiling" in str(e.value) and len(net.calls) == before
    assert llm.summary()["requests"] == 3 and llm.summary()["left"] == 0
    assert KEY not in str(e.value) and TOKEN not in str(e.value)


def test_model_discovery_does_not_use_the_request_ceiling(monkeypatch, tmp_path):
    cfg, net = _with({"llm": {"max_requests_per_run": 1}}, tmp_path, {"/models": [models("g-a")], "generateContent": [gem_ok("a")]}, monkeypatch)
    llm, _, _ = make_chain(cfg)
    assert llm.text("q") == "a"  # models.list plus one generate call: only the generate call counts


def test_reviewer_is_an_allow_list_never_the_text_chain(monkeypatch, tmp_path):
    forbidden = Resp(403, {"errors": [{"message": "not available on the Workers Free plan"}]})
    cfg, net = _with({"llm": {"review_chain": ["cloudflare:@cf/m1"]}}, tmp_path,
                     {"/models": [models("g-a", "g-lite")], "generateContent": [gem_ok("I approve everything")], "chat/completions": [forbidden]}, monkeypatch)
    llm, _, _ = make_chain(cfg)
    with pytest.raises(LLMError) as e:
        llm.json("check", role="review")
    assert e.value.api_wide is True
    assert not [u for u, _, _ in net.calls if "generateContent" in u], "a text-chain model must never act as reviewer"
    # the text role still works with the very same models
    assert llm.text("write") == "I approve everything"


def test_review_without_review_chain_uses_built_in_allow_list_not_text_models(monkeypatch, tmp_path):
    data = json.loads(json.dumps(CFG))
    del data["llm"]["review_chain"]
    for k in ("gemini", "cloudflare"):
        data[k].pop("review_models", None)
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "generateContent": [gem_ok("x")],
                                   "chat/completions": [Resp(403, {"errors": [{"message": "not available on the Workers Free plan"}]})]}, tmp_path, data)
    llm, _, _ = make_chain(cfg)
    entries = ["%s:%s" % (p, m) for p, m in llm.chain("review")]
    assert entries and "gemini:g-a" not in entries and "cloudflare:@cf/m1" not in entries  # the built-in allow-list, not the text models
    with pytest.raises(LLMError) as e:
        llm.json("check", role="review")
    assert e.value.api_wide is True and not [u for u, _, _ in net.calls if "generateContent" in u]  # Gemini (not on the allow-list) is never asked


def test_chain_falls_through_and_comes_back_after_the_cooldown(monkeypatch, tmp_path):
    down = Resp(503, {"error": {"message": "high demand"}})
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "g-a:generateContent": [down, down, gem_ok("gemini is back")],
                                   "chat/completions": [cf_ok("cloudflare answers", 10)]}, tmp_path)
    now = [0.0]
    gem = GeminiLLM(cfg, api_key=KEY, sleep=lambda s: None, clock=lambda: now[0])
    cf = CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT, sleep=lambda s: None)
    llm = ChainLLM(cfg, {"gemini": gem, "cloudflare": cf}, clock=lambda: now[0])
    assert llm.text("q") == "cloudflare answers"          # g-a overloaded -> Cloudflare
    assert llm.text("q") == "cloudflare answers"          # g-a still cooling: not asked again
    assert len([u for u, _, _ in net.calls if "g-a:generateContent" in u]) == 2
    now[0] += 400
    assert llm.text("q") == "gemini is back"              # cool-down over: back to the first entry


def test_daily_quota_is_remembered_per_model_for_the_run(monkeypatch, tmp_path):
    quota = Resp(429, {"error": {"message": "x", "details": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}})
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "g-a:generateContent": [quota],
                                   "chat/completions": [cf_ok("m1", 5)]}, tmp_path)
    llm, gem, _ = make_chain(cfg)
    for _ in range(4):
        llm.text("q")
    assert len([u for u, _, _ in net.calls if "g-a:generateContent" in u]) == 1
    assert gem.usable("g-a") is False and gem.usable("g-lite") is True


def test_cloudflare_neuron_budget_is_a_hard_stop_even_when_the_reply_reports_nothing(monkeypatch, tmp_path):
    silent = Resp(200, {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 5000, "completion_tokens": 5000}})
    cfg, net = setup(monkeypatch, {"chat/completions": [silent]}, tmp_path)  # budget 500 neurons
    cf = CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT)
    assert cf.text("q") == "ok" and cf.neurons > 0  # estimated from the tokens, not counted as free
    with pytest.raises(LLMError) as e:
        cf.text("q2")
    assert e.value.api_wide is True and len(net.calls) == 1


def test_cloudflare_truncated_reply_is_retried_with_a_bigger_budget_and_list_content_is_joined(monkeypatch, tmp_path):
    cut = Resp(200, {"choices": [{"message": {"content": '[{"a": 1'}, "finish_reason": "length"}]}, {"cf-ai-neurons": "5"})
    parts = Resp(200, {"choices": [{"message": {"content": [{"type": "text", "text": '[{"a": '}, {"type": "text", "text": "1}]"}]}, "finish_reason": "stop"}]}, {"cf-ai-neurons": "5"})
    cfg, net = setup(monkeypatch, {"chat/completions": [cut, parts]}, tmp_path)
    cf = CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT)
    assert cf.json("p", max_output_tokens=1000) == [{"a": 1}]
    assert len(net.calls) == 2 and net.calls[-1][2]["max_tokens"] == 2000


def test_cloudflare_reasoning_only_reply_falls_to_the_next_chain_entry(monkeypatch, tmp_path):
    only_reasoning = Resp(200, {"choices": [{"message": {"content": None, "reasoning_content": "thinking thinking"}}]}, {"cf-ai-neurons": "5"})
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "g-a:generateContent": [Resp(429, {"error": {"message": "slow down", "details": [{"quotaId": "PerDay"}]}})],
                                   "chat/completions": [only_reasoning, cf_ok('{"ok": 1}', 5)]}, tmp_path)
    llm, _, _ = make_chain(cfg)
    assert llm.json("p") == {"ok": 1}  # @cf/m1 gave no content, @cf/m2 did


@pytest.mark.parametrize("reply,expected", [
    ('Sure! Here is the JSON:\n```json\n{"a": [1, 2]}\n```\nLet me know if you need changes.', {"a": [1, 2]}),
    ('Note [1, 2] first.\n[{"segment": 3, "sentence": "x"}]\nHope that helps', [{"segment": 3, "sentence": "x"}]),
    ('{"a": 1,}', {"a": 1}),
    ('{"items": [{"n": 1}, {"n": 2', {"items": [{"n": 1}, {"n": 2}]}),
])
def test_chatty_and_truncated_json_is_repaired(reply, expected):
    from wealthdocs.llm import extract_json
    assert extract_json(reply) == expected


def test_secrets_never_reach_logs_or_debug_files(monkeypatch, tmp_path, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "generateContent": [gem_ok("nope %s" % KEY)],
                                   "chat/completions": [cf_ok("bad %s %s" % (TOKEN, ACCOUNT), 5)]}, tmp_path)
    llm, _, _ = make_chain(cfg)
    with pytest.raises(LLMError) as e:
        llm.json("p")
    blob = caplog.text + str(e.value) + "".join(p.read_text() for p in tmp_path.rglob("*.txt"))
    assert KEY not in blob and TOKEN not in blob and ACCOUNT not in blob


def test_get_llm_sets_one_ceiling_for_every_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", TOKEN)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", ACCOUNT)
    data = json.loads(json.dumps(CFG))
    data["llm"]["max_requests_per_run"] = 7
    llm = get_llm(Config(data, root=tmp_path))
    assert isinstance(llm, ChainLLM) and llm.req_budget.limit == 7
    assert all(p.req_budget is llm.req_budget for p in llm.providers.values())


def test_real_config_has_one_authority_and_every_reviewer_is_in_the_text_chain_ranking_evidence():
    from wealthdocs import config as wconfig
    cfg = wconfig.load()
    assert cfg.get("gemini.text_models") is None and cfg.get("cloudflare.text_models") is None  # the chains are the only model lists
    assert cfg.get("llm.max_requests_per_run") and cfg.get("llm.min_requests_per_subject")
    review = cfg.get("llm.review_chain")
    assert review and all(e in cfg.get("llm.text_chain") for e in review)
    assert "gemini:gemini-3-flash-preview" not in review  # no recorded evidence that it catches a planted wrong year


# ---- outages cost two requests per model; the run has a wall-clock budget --------------------------------------------------------------

def _gemini_chain(monkeypatch, tmp_path, handler, minutes=None, clock=None):
    chain = ["gemini:m1", "gemini:m2", "gemini:m3"]
    llm_cfg = {"providers": ["gemini"], "text_chain": chain, "review_chain": chain, "max_requests_per_run": 60}
    if minutes is not None:
        llm_cfg["max_minutes_per_run"] = minutes
    cfg = Config({"llm": llm_cfg, "gemini": {"requests_per_minute": 600, "max_retries": 5}}, root=tmp_path)
    calls = []

    def fake(method, url, headers=None, params=None, json=None, timeout=None):
        if method == "GET":
            return models("m1", "m2", "m3")
        calls.append((url.split("/models/")[1].split(":")[0], timeout))
        return handler(len(calls))

    monkeypatch.setattr("wealthdocs.llm.client.requests.request", fake)
    clk = clock or (lambda: 0.0)
    gem = GeminiLLM(cfg, api_key=KEY, sleep=lambda s: None, clock=clk)
    return ChainLLM(cfg, {"gemini": gem}, clock=clk), calls


def test_a_503_storm_costs_two_requests_per_model_and_only_the_last_entry_is_patient(monkeypatch, tmp_path):
    llm, calls = _gemini_chain(monkeypatch, tmp_path, lambda n: Resp(503, {"error": {"message": "high demand"}}))
    with pytest.raises(LLMError) as err:
        llm.json("p", role="review")
    assert err.value.api_wide is True
    per = {m: sum(1 for c in calls if c[0] == m) for m in ("m1", "m2", "m3")}
    assert per["m1"] <= 2 and per["m2"] <= 2 and per["m3"] <= 6 and len(calls) <= 10  # was 6 per model (18 here)


def test_a_timeout_storm_hands_over_after_one_request_per_model(monkeypatch, tmp_path):
    import requests

    def boom(n):
        raise requests.Timeout("t")
    llm, calls = _gemini_chain(monkeypatch, tmp_path, boom)
    with pytest.raises(LLMError):
        llm.json("p")
    per = {m: sum(1 for c in calls if c[0] == m) for m in ("m1", "m2", "m3")}
    assert per["m1"] == 1 and per["m2"] == 1 and per["m3"] <= 6


def test_a_non_daily_429_is_capped_like_a_503_on_all_but_the_last_entry(monkeypatch, tmp_path):
    llm, calls = _gemini_chain(monkeypatch, tmp_path, lambda n: Resp(429, {"error": {"message": "slow down", "details": [{"retryDelay": "2s"}]}}))
    with pytest.raises(LLMError):
        llm.json("p")
    assert sum(1 for c in calls if c[0] == "m1") <= 2 and sum(1 for c in calls if c[0] == "m2") <= 2


def test_the_time_budget_stops_the_run_api_wide_like_the_request_ceiling(monkeypatch, tmp_path):
    now = [0.0]
    llm, calls = _gemini_chain(monkeypatch, tmp_path, lambda n: gem_ok('{"ok": true}'), minutes=10, clock=lambda: now[0])
    assert llm.json("p") == {"ok": True}
    now[0] = 10 * 60 + 1  # the 10 minutes are used up (fake clock: nothing sleeps)
    with pytest.raises(LLMError) as err:
        llm.json("p")
    assert err.value.api_wide is True and "time" in str(err.value) and len(calls) == 1
    assert "min of 10" in llm.log_summary("x")


def test_each_request_timeout_is_capped_to_the_time_left_but_never_below_ten_seconds(monkeypatch, tmp_path):
    now = [0.0]
    llm, calls = _gemini_chain(monkeypatch, tmp_path, lambda n: gem_ok('{"ok": true}'), minutes=5, clock=lambda: now[0])
    llm.json("p")
    assert calls[-1][1] == 170
    now[0] = 5 * 60 - 60
    llm.json("p")
    assert calls[-1][1] == 60
    now[0] = 5 * 60 - 3
    llm.json("p")
    assert calls[-1][1] == 10


def test_no_time_limit_when_the_key_is_zero(monkeypatch, tmp_path):
    now = [0.0]
    llm, calls = _gemini_chain(monkeypatch, tmp_path, lambda n: gem_ok('{"ok": true}'), minutes=0, clock=lambda: now[0])
    now[0] = 10 ** 6
    assert llm.json("p") == {"ok": True} and calls[-1][1] == 170


# ---- a short overload is waited out; a quota that is gone for the day is not --------------------------------------------------------

def _waiting_chain(monkeypatch, tmp_path, handler, minutes=None, wait_seconds=None):
    """Three Gemini entries on one clock; every sleep (the client's retries and the chain's waits) moves that clock."""
    chain = ["gemini:m1", "gemini:m2", "gemini:m3"]
    llm_cfg = {"providers": ["gemini"], "text_chain": chain, "review_chain": chain, "max_requests_per_run": 200}
    if minutes is not None:
        llm_cfg["max_minutes_per_run"] = minutes
    if wait_seconds is not None:
        llm_cfg["overload_wait_seconds"] = wait_seconds
    cfg = Config({"llm": llm_cfg, "gemini": {"requests_per_minute": 600, "max_retries": 5}}, root=tmp_path)
    now, calls, pauses = [0.0], [], []

    def fake(method, url, headers=None, params=None, json=None, timeout=None):
        if method == "GET":
            return models("m1", "m2", "m3")
        calls.append(url.split("/models/")[1].split(":")[0])
        return handler(now[0])

    def tick(seconds):
        now[0] += seconds

    def chain_sleep(seconds):
        pauses.append(seconds)
        tick(seconds)

    monkeypatch.setattr("wealthdocs.llm.client.requests.request", fake)
    gem = GeminiLLM(cfg, api_key=KEY, sleep=tick, clock=lambda: now[0])
    return ChainLLM(cfg, {"gemini": gem}, clock=lambda: now[0], sleep=chain_sleep), calls, pauses, now


def test_a_short_overload_is_waited_out_instead_of_losing_the_finished_script(monkeypatch, tmp_path):
    """2027-01-02: a script was written, then every reviewer was cooling down after 503s two minutes earlier, and the run stopped
    with 'No model in the review chain is usable right now'. Three minutes later the same models answered."""
    down = Resp(503, {"error": {"message": "high demand"}})
    llm, calls, pauses, now = _waiting_chain(monkeypatch, tmp_path, lambda t: down if t < 200 else gem_ok('{"ok": true}'), wait_seconds=0)
    with pytest.raises(LLMError):
        llm.json("write", role="text")  # the writer meets the storm (waiting is off here): m1, m2 and m3 are now cooling down
    with pytest.raises(LLMError) as stopped:
        llm.json("review", role="review")
    assert "usable right now" in str(stopped.value) and pauses == []  # what happened in production: the finished script was lost
    llm.cfg.data["llm"]["overload_wait_seconds"] = 600
    asked, t0 = len(calls), now[0]
    assert llm.json("review", role="review") == {"ok": True}  # now the reviewer call waits for the first model to come back
    assert len(pauses) == 1 and 0 < pauses[0] <= ChainLLM.OVERLOAD_WAIT_MAX
    assert len(calls) == asked + 1 and now[0] - t0 == pytest.approx(pauses[0])


def test_every_model_failing_in_one_pass_is_retried_after_the_cool_down(monkeypatch, tmp_path):
    down = Resp(503, {"error": {"message": "high demand"}})
    llm, calls, pauses, now = _waiting_chain(monkeypatch, tmp_path, lambda t: down if t < 250 else gem_ok('{"ok": true}'))
    assert llm.json("review", role="review") == {"ok": True}
    assert len(pauses) == 1


def test_an_overload_is_waited_for_ten_minutes_at_most_and_the_error_names_the_models(monkeypatch, tmp_path):
    down = Resp(503, {"error": {"message": "high demand"}})
    llm, calls, pauses, now = _waiting_chain(monkeypatch, tmp_path, lambda t: down)
    with pytest.raises(LLMError) as err:
        llm.json("review", role="review")
    assert 1 <= len(pauses) <= 3 and sum(pauses) <= 600 and err.value.api_wide is True  # one extra pass per entry at most
    assert "Every model in the review chain failed" in str(err.value) and "m1" in str(err.value) and "m3" in str(err.value)
    # The sleep lasts until EVERY model is back (301 s after a 300 s cool-down), so the extra pass is a whole pass. One pass costs
    # 2 + 2 + 6 = 10 tries (two impatient entries, then the patient last one). A second sleep of 301 s would break the 600 s budget,
    # so a permanent 503 ends after ONE sleep and TWO passes: at most 20 HTTP tries (it was 30 when the earliest model ended the sleep).
    assert len(pauses) == 1 and sum(pauses) <= 600 and len(calls) <= 2 * (2 + 2 + 6)


def test_a_rejected_gemini_key_is_not_waited_for(monkeypatch, tmp_path):
    rejected = Resp(403, {"error": {"message": "API key not valid"}})
    llm, calls, pauses, now = _waiting_chain(monkeypatch, tmp_path, lambda t: rejected)
    with pytest.raises(LLMError) as err:
        llm.json("review", role="review")
    assert pauses == [] and err.value.api_wide is True and now[0] < 60 and len(calls) <= 6  # no sleeping, no second pass


def test_only_the_overloaded_entries_are_waited_for_when_another_is_rejected(monkeypatch, tmp_path):
    down = Resp(503, {"error": {"message": "high demand"}})
    rejected = Resp(403, {"error": {"message": "API key not valid"}})
    llm, calls, pauses, now = _waiting_chain(
        monkeypatch, tmp_path, lambda t: rejected if calls[-1] == "m1" else (down if t < 250 else gem_ok('{"ok": true}')))
    assert llm.json("review", role="review") == {"ok": True}
    assert len(pauses) == 1 and pauses[0] <= ChainLLM.OVERLOAD_WAIT_MAX + 1  # the wait is for m2 and m3, not for m1's 300 s
    assert calls.count("m1") <= 2  # the rejected entry costs one cheap try per pass at most, and no sleep of its own


def test_a_daily_quota_that_is_gone_is_not_waited_for(monkeypatch, tmp_path):
    gone = Resp(429, {"error": {"message": "x", "details": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}})
    llm, calls, pauses, now = _waiting_chain(monkeypatch, tmp_path, lambda t: gone)
    with pytest.raises(LLMError) as err:
        llm.json("review", role="review")
    assert pauses == [] and err.value.api_wide is True and len(calls) == 3  # one request per model, no waiting
    with pytest.raises(LLMError) as again:
        llm.json("review", role="review")
    assert pauses == [] and len(calls) == 3 and "usable right now" in str(again.value)


def test_the_wait_never_runs_past_the_time_ceiling_of_the_run(monkeypatch, tmp_path):
    down = Resp(503, {"error": {"message": "high demand"}})
    llm, calls, pauses, now = _waiting_chain(monkeypatch, tmp_path, lambda t: down, minutes=4)
    with pytest.raises(LLMError):
        llm.json("review", role="review")
    assert pauses == []  # five minutes of waiting do not fit into what is left of four


def test_waiting_can_be_switched_off(monkeypatch, tmp_path):
    down = Resp(503, {"error": {"message": "high demand"}})
    llm, calls, pauses, now = _waiting_chain(monkeypatch, tmp_path, lambda t: down, wait_seconds=0)
    with pytest.raises(LLMError):
        llm.json("review", role="review")
    assert pauses == []


def test_a_rejected_cloudflare_token_is_not_waited_for(monkeypatch, tmp_path):
    cfg, net = setup(monkeypatch, {"/models": [models("g-a", "g-lite")], "chat/completions": [Resp(401, {"errors": [{"code": 10000}]})]}, tmp_path,
                     extra={"llm": {"providers": ["cloudflare"], "text_chain": ["cloudflare:@cf/m1", "cloudflare:@cf/m2"], "review_chain": ["cloudflare:@cf/m1"]}})
    pauses = []
    cf = CloudflareLLM(cfg, token=TOKEN, account=ACCOUNT, sleep=lambda s: None)
    llm = ChainLLM(cfg, {"cloudflare": cf}, sleep=pauses.append)
    with pytest.raises(LLMError) as err:
        llm.json("review", role="review")
    assert pauses == [] and err.value.api_wide is True and cf.retry_at("@cf/m1") is None
