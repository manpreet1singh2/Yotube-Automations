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
    cfg, net = setup(monkeypatch, {"chat/completions": [cf_ok('{"unsupported": []}', 5)]}, tmp_path)
    llm, _, _ = make_chain(cfg)
    assert llm.json("p", role="review") == {"unsupported": []}
    assert "chat/completions" in net.calls[0][0] and len(net.calls) == 1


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
