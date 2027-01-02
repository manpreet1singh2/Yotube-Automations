"""The light-review fallback: when every strong reviewer is out of quota, a lighter model with its own quota checks EVERY
sentence (verdict plus a source quote that the code looks up). Offline: fake HTTP for the chain, fake reviewer objects for the engine.
No model, no network, no API key is ever used."""
from __future__ import annotations

import re

import pytest

from test_cloudflare import KEY, Resp, gem_ok, models
from test_writing import CFG, LIVE_CFG, Reviewer, checked_numbers, make_pack
from wealthdocs.config import Config
from wealthdocs.llm import ChainLLM, GeminiLLM, LLMError
from wealthdocs.models import Segment
from wealthdocs.writing import engine, review, revise, rules
from wealthdocs.writing.fixtures import build_fixture

DOWN = Resp(503, {"error": {"message": "high demand"}})


# ------------------------------------------------------------------ the chain (real ChainLLM, fake HTTP, fake clock)

def _chain(monkeypatch, tmp_path, handler, light=("gemini:l1",), strong=("gemini:s1", "gemini:s2"), llm_extra=None):
    llm_cfg = {"providers": ["gemini"], "text_chain": list(strong), "review_chain": list(strong), "max_requests_per_run": 500}
    if light is not None:
        llm_cfg["light_review_chain"] = list(light)
    llm_cfg.update(llm_extra or {})
    cfg = Config({"llm": llm_cfg, "gemini": {"requests_per_minute": 600, "max_retries": 5}}, root=tmp_path)
    names = [e.split(":", 1)[1] for e in list(strong) + list(light or [])]
    now, calls, pauses, seen = [0.0], [], [], []

    def fake(method, url, headers=None, params=None, json=None, timeout=None):
        if method == "GET":
            return models(*names)
        model = url.split("/models/")[1].split(":")[0]
        calls.append(model)
        return handler(model, now[0])

    def tick(seconds):
        now[0] += seconds

    def chain_sleep(seconds):
        pauses.append(seconds)
        tick(seconds)

    monkeypatch.setattr("wealthdocs.llm.client.requests.request", fake)
    gem = GeminiLLM(cfg, api_key=KEY, sleep=tick, clock=lambda: now[0])
    original = gem.json

    def spy(*a, **k):  # what the real provider is called with (a real GeminiLLM.json raises TypeError on an unknown keyword)
        seen.append(dict(k))
        return original(*a, **k)

    monkeypatch.setattr(gem, "json", spy)
    llm = ChainLLM(cfg, {"gemini": gem}, clock=lambda: now[0], sleep=chain_sleep)
    return llm, calls, pauses, now, seen


def _ok(model, t):
    return gem_ok('{"from": "%s"}' % model)


def test_light_chain_is_exactly_what_the_config_lists(tmp_path):
    cfg = Config({"llm": {"providers": ["gemini"], "review_chain": ["gemini:s1"],
                          "light_review_chain": ["gemini:l1", "cloudflare:unknown-provider", "no-colon", "gemini:l2"]}}, root=tmp_path)
    llm = ChainLLM(cfg, {"gemini": GeminiLLM(cfg, api_key=KEY, sleep=lambda s: None)})
    assert llm.chain("light_review") == [("gemini", "l1"), ("gemini", "l2")]
    assert llm.chain("review") == [("gemini", "s1")]


def test_light_chain_is_empty_when_not_configured_and_never_taken_from_defaults(tmp_path):
    for llm_cfg in ({"providers": ["gemini"], "review_chain": ["gemini:s1"], "text_chain": ["gemini:t1"]},
                    {"providers": ["gemini"]},  # no chain at all: text/review/fast fall back to the built-in lists
                    {"providers": ["gemini"], "light_review_chain": []}):
        cfg = Config({"llm": llm_cfg, "gemini": {"review_models": ["g-a"], "text_models": ["g-a"]}}, root=tmp_path)
        llm = ChainLLM(cfg, {"gemini": GeminiLLM(cfg, api_key=KEY, sleep=lambda s: None)})
        assert llm.chain("light_review") == []
        assert llm.chain("review") and llm.chain("text")  # the other roles do get their defaults


def test_a_light_review_call_reaches_the_light_model_and_the_provider_sees_a_reviewer(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, _ok)
    assert llm.json("p", role="light_review", temperature=0.0) == {"from": "l1"}
    assert calls == ["l1"]
    assert [k["role"] for k in seen] == ["review"]  # not "light_review": to the provider it is a reviewer
    assert llm.last_model == {"review": "gemini:l1"}
    assert llm.by_role == {"light_review": 1}


def test_a_strong_review_call_never_touches_the_light_model(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, _ok)
    assert llm.json("p", role="review") == {"from": "s1"}
    assert calls == ["s1"] and llm.by_role == {"review": 1} and llm.last_model == {"review": "gemini:s1"}


@pytest.mark.parametrize("light", [None, []])
def test_an_empty_light_chain_raises_an_api_wide_error(monkeypatch, tmp_path, light):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, _ok, light=light)
    with pytest.raises(LLMError) as err:
        llm.json("p", role="light_review")
    assert err.value.api_wide is True and "light_review" in str(err.value)
    assert calls == [] and pauses == []


def test_no_wait_raises_an_overload_at_once_instead_of_sleeping_it_out(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, lambda m, t: DOWN)
    with pytest.raises(LLMError) as err:
        llm.json("review", role="review", no_wait=True)
    assert err.value.api_wide is True and "Every model in the review chain failed" in str(err.value)
    assert pauses == []  # no sleep of the chain
    assert all("no_wait" not in k for k in seen)  # the keyword stays in the chain (the real provider would raise TypeError)


def test_without_no_wait_an_overload_is_still_waited_out(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, lambda m, t: DOWN)
    with pytest.raises(LLMError) as err:
        llm.json("review", role="review")
    assert err.value.api_wide is True
    assert len(pauses) == 1 and 0 < pauses[0] <= ChainLLM.OVERLOAD_WAIT_MAX + 1


def test_no_wait_false_behaves_like_the_default(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, lambda m, t: DOWN)
    with pytest.raises(LLMError):
        llm.json("review", role="review", no_wait=False)
    assert len(pauses) == 1


def test_no_wait_does_not_change_a_normal_answer_and_is_not_forwarded(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, _ok)
    assert llm.json("p", role="review", no_wait=True) == {"from": "s1"}
    assert seen and all("no_wait" not in k for k in seen)


def _light_call(llm):
    return llm.json("p", role="light_review", temperature=0.0)


def test_light_calls_are_spaced_by_the_configured_gap(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, _ok, llm_extra={"light_review_gap_seconds": 20})
    _light_call(llm)
    assert pauses == []  # the first call is not delayed
    _light_call(llm)
    assert pauses == [20]  # the second starts right after the first: the whole gap
    now[0] += 5
    _light_call(llm)
    assert len(pauses) == 2 and pauses[1] == pytest.approx(15)  # only what is left of the gap
    now[0] += 100
    _light_call(llm)
    assert len(pauses) == 2  # the gap has passed long ago


@pytest.mark.parametrize("extra", [{"light_review_gap_seconds": 0}, {}])
def test_no_spacing_when_the_gap_is_zero_or_absent(monkeypatch, tmp_path, extra):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, _ok, llm_extra=extra)
    for _ in range(3):
        _light_call(llm)
    assert pauses == [] and calls == ["l1"] * 3


def test_text_and_review_calls_are_never_spaced(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, _ok, llm_extra={"light_review_gap_seconds": 20})
    for role in ("review", "review", "text", "text"):
        llm.json("p", role=role)
    assert pauses == []
    _light_call(llm)  # a light call after other roles is still a first light call
    assert pauses == []


def test_a_failed_light_call_also_starts_the_gap(monkeypatch, tmp_path):
    llm, calls, pauses, now, seen = _chain(monkeypatch, tmp_path, lambda m, t: Resp(400, {"error": {"message": "bad request"}}),
                                           llm_extra={"light_review_gap_seconds": 20})
    for _ in range(2):
        with pytest.raises(LLMError):
            _light_call(llm)
    assert pauses == [20]


# ------------------------------------------------------------------ helpers for the engine

GOOD_QUOTE = "Jane Founder started a small shop in 1990"
MOON = "The firm quietly owned a moon base."


def _seg(index, text, sids=("S1",), kind="fact", section="body"):
    return Segment(index=index, section=section, narration=text, on_screen="x", claim_kind=kind, source_ids=list(sids),
                   visual_kind="concept", visual_query="calculator and coins on desk")


def _ids(prompt):
    return re.findall(r"^(\d+\.\d+) \| ", prompt, re.M)


def _verdicts(prompt, verdict="supported", quote=GOOD_QUOTE):
    out = []
    for sid in _ids(prompt):
        item = {"id": sid, "verdict": verdict}
        if quote is not None:
            item["quote"] = quote
        out.append(item)
    return {"verdicts": out}


def _claims_ok(prompt):
    return {"unsupported": [], "checked": checked_numbers(prompt)}


WIDE = LLMError("Every model in the review chain failed: quota", api_wide=True)


class Fake:
    """A chain-like LLM: handler(prompt, role, kw) answers, an LLMError it returns is raised."""
    can_ground = False

    def __init__(self, handler, light=("gemini:light-1",), strong_model="gemini:strong-1"):
        self.handler, self.light, self.strong_model = handler, list(light), strong_model
        self.calls = []  # (role, kw, prompt)
        self.last_model = {}
        self.requests_made = 0

    def chain(self, role):
        return [tuple(e.split(":", 1)) for e in (self.light if role == "light_review" else ["gemini:strong-1"])]

    def json(self, prompt, *, role="text", **kw):
        self.calls.append((role, dict(kw), prompt))
        self.requests_made += 1
        out = self.handler(prompt, role, kw)
        if isinstance(out, Exception):
            raise out
        self.last_model["review"] = (self.light[0] if role == "light_review" else self.strong_model)
        return out

    def roles(self):
        return [c[0] for c in self.calls]


def _pack():
    return make_pack("documentary", "en")


def _tok(text):
    tokens = engine._quote_tokens(text)
    return tokens, engine._quote_index(tokens)


# ------------------------------------------------------------------ _quote_in

SOURCE = ("Jane Founder started a small shop in 1990, and the shop grew slowly. Revenue reached 5 million dollars in 2005 "
          "after a long struggle with debt and doubt. The board met twice a year. " * 3)
HINDI_SOURCE = "कंपनी की स्थापना 1990 में हुई थी और पहले साल उसने सिर्फ दो दुकानें खोलीं। उसके बाद कारोबार धीरे धीरे बढ़ता गया। " * 2


def _in(quote, source=SOURCE):
    tokens, index = _tok(source)
    return engine._quote_in(quote, tokens, index)


def test_quote_exact():
    assert _in("Revenue reached 5 million dollars in 2005 after a long struggle with debt and doubt")


def test_quote_with_other_case_and_punctuation():
    assert _in("REVENUE reached 5 million dollars, in 2005 -- after a long struggle with debt; and doubt!")


def test_quote_paraphrase_is_rejected():
    assert not _in("The business earned five million dollars around the mid two thousands despite heavy borrowing")


def test_quote_invented_is_rejected():
    assert not _in("The company quietly owned a small moon base with a hotel beside it")


@pytest.mark.parametrize("quote", ["", "shop", "small shop", "a small shop"])
def test_quote_under_four_words_never_counts(quote):
    assert not _in(quote)


def test_quote_of_exactly_four_real_words_counts():
    assert _in("started a small shop")


def test_stitched_quote_with_every_piece_present():
    assert _in("Jane Founder started a small shop in 1990 ... revenue reached 5 million dollars in 2005")
    assert _in("Jane Founder started a small shop in 1990 \u2026 revenue reached 5 million dollars in 2005")
    assert _in("Jane Founder started a small shop in 1990 [...] revenue reached 5 million dollars in 2005")


def test_stitched_quote_with_one_piece_absent_is_rejected():
    assert not _in("Jane Founder started a small shop in 1990 ... the owner also built a moon base on the lunar surface")


def test_stitched_quote_pieces_are_not_joined_into_one_window():
    # both pieces stand in the source, far apart: fine only because each is judged alone
    assert _in("the board met twice a year ... revenue reached 5 million dollars in 2005")


def test_hindi_quote_in_devanagari():
    assert _in("कंपनी की स्थापना 1990 में हुई थी और पहले साल उसने सिर्फ दो दुकानें खोलीं", HINDI_SOURCE)
    assert not _in("कंपनी ने चाँद पर एक बड़ा अड्डा बनाया और वहाँ होटल भी खोला", HINDI_SOURCE)


def test_quote_with_one_wrong_number_among_twelve_words_is_rejected():
    """11 of 12 words is above the 80 percent bar, but every number of the quote must stand in the same stretch of the source:
    changing one figure (2005 -> 2006) makes the quote not the source's. (Against the first version of the code, which had no such
    rule, this quote was ACCEPTED: one wrong figure among 12 words passed the 80 percent bar.)"""
    wrong = "Revenue reached 5 million dollars in 2006 after a long struggle with"  # 2005 -> 2006
    assert len(wrong.split()) == 12
    assert not _in(wrong)
    assert _in("Revenue reached 5 million dollars in 2005 after a long struggle with")  # the same quote with the right figure


def test_quote_with_a_dropped_ordinary_word_but_every_figure_is_still_accepted():
    assert _in("Revenue reached 5 million dollars in 2005 after long struggle with debt and doubt")  # 'a' dropped: 15 of 16 words


def test_quote_with_a_wrong_word_that_is_not_a_figure_among_twelve_words_is_accepted():
    assert _in("Revenue reached 5 million dollars in 2005 after a long battle with debt")  # 'struggle' -> 'battle': 12 of 13 words


def test_quote_figure_must_be_found_as_often_as_it_is_quoted():
    assert not _in("started a small shop in 1990 and in 1990 again")  # the source has 1990 once in that stretch


def test_quote_four_words_with_one_wrong_is_rejected_five_words_accepted():
    assert not _in("started a small bakery")
    assert _in("started a small bakery in 1990")
    assert not _in("started a small bakery in 1991")


# ------------------------------------------------------------------ _parse_evidence

IDS = {"1.1": 1, "1.2": 2}


def _v(sid, verdict, **kw):
    d = {"id": sid, "verdict": verdict}
    d.update(kw)
    return d


def test_parse_evidence_complete_reply():
    got = engine._parse_evidence({"verdicts": [_v("1.1", "supported", quote="q"), _v("1.2", "unsupported", problem="wrong year")]}, IDS)
    assert got == {"1.1": ("supported", "q", ""), "1.2": ("unsupported", "", "wrong year")}


def test_parse_evidence_is_unusable_when_one_id_is_missing():
    assert engine._parse_evidence({"verdicts": [_v("1.1", "supported", quote="q")]}, IDS) is None
    assert engine._parse_evidence({"verdicts": []}, IDS) is None


def test_parse_evidence_is_unusable_when_a_verdict_word_is_unknown():
    assert engine._parse_evidence({"verdicts": [_v("1.1", "supported"), _v("1.2", "maybe")]}, IDS) is None


@pytest.mark.parametrize("data", [None, [], "text", 5, [_v("1.1", "supported")], {"results": []}])
def test_parse_evidence_wrong_shape_is_none(data):
    assert engine._parse_evidence(data, IDS) is None


@pytest.mark.parametrize("verdicts", ["supported", {"1.1": "supported"}, None, 3])
def test_parse_evidence_verdicts_must_be_a_list(verdicts):
    assert engine._parse_evidence({"verdicts": verdicts}, IDS) is None


def test_parse_evidence_an_item_that_is_not_a_dict_makes_it_unusable():
    assert engine._parse_evidence({"verdicts": [_v("1.1", "supported"), "1.2 supported"]}, IDS) is None
    assert engine._parse_evidence({"verdicts": [_v("1.1", "supported"), _v("1.2", "supported"), None]}, IDS) is None


def test_parse_evidence_unknown_ids_are_ignored():
    got = engine._parse_evidence({"verdicts": [_v("1.1", "supported"), _v("9.9", "unsupported"), _v("1.2", "no_claim")]}, IDS)
    assert set(got) == {"1.1", "1.2"}


def test_parse_evidence_an_unknown_id_cannot_stand_in_for_a_missing_one():
    assert engine._parse_evidence({"verdicts": [_v("1.1", "supported"), _v("1.3", "supported")]}, IDS) is None


@pytest.mark.parametrize("first,second,worst", [
    ("supported", "unsupported", "unsupported"), ("unsupported", "supported", "unsupported"),
    ("no_claim", "supported", "supported"), ("supported", "no_claim", "supported"),
    ("no_claim", "unsupported", "unsupported"), ("unsupported", "no_claim", "unsupported"),
    ("supported", "supported", "supported")])
def test_parse_evidence_a_sentence_answered_twice_keeps_the_worst(first, second, worst):
    got = engine._parse_evidence({"verdicts": [_v("1.1", first), _v("1.1", second), _v("1.2", "supported")]}, IDS)
    assert got["1.1"][0] == worst


@pytest.mark.parametrize("word", ["No Claim", "no-claim", "NO_CLAIM", " no claim ", "No_Claim"])
def test_parse_evidence_spelling_variants_of_no_claim(word):
    got = engine._parse_evidence({"verdicts": [_v("1.1", word), _v("1.2", "Supported")]}, IDS)
    assert got["1.1"][0] == "no_claim" and got["1.2"][0] == "supported"


def test_parse_evidence_ids_in_brackets_or_numbers_and_missing_quote():
    got = engine._parse_evidence({"verdicts": [_v("[1.1]", "supported", quote=None), {"id": 1.2, "verdict": "unsupported", "reason": "r"}]}, IDS)
    assert got["1.1"] == ("supported", "", "") and got["1.2"] == ("unsupported", "", "r")


# ------------------------------------------------------------------ _evidence_check

def _sentences(seg):
    return rules.sentences(seg.narration)


def _mixed_segment(index=3):
    return _seg(index, "Jane Founder started a small shop in 1990. The firm quietly owned a moon base. Please stay with us now. "
                       "Revenue reached 9 million dollars.")


def _answer(by_sentence):
    """A handler that answers by the sentence text found in the prompt: by_sentence[substring] = verdict dict (without id)."""
    def handler(prompt, role, kw):
        out = []
        for line in prompt.split("\n"):
            m = re.match(r"^(\d+\.\d+) \| [^|]*\| [^:]*:: (.*)$", line)
            if m:
                for key, item in by_sentence.items():
                    if key in m.group(2):
                        out.append(dict(item, id=m.group(1)))
                        break
                else:
                    raise AssertionError("no verdict prepared for " + line)
        return {"verdicts": out}
    return handler


def test_evidence_check_flags_only_what_is_unsupported_unquoted_or_a_figure_without_a_claim():
    seg = _mixed_segment()
    llm = Fake(_answer({
        "started a small shop": {"verdict": "supported", "quote": GOOD_QUOTE},
        "moon base": {"verdict": "unsupported", "problem": "no moon base in the sources"},
        "stay with us": {"verdict": "no_claim"},
        "9 million": {"verdict": "no_claim"}}))
    res = engine._evidence_check(llm, [seg], _pack())
    assert res == {3: [("The firm quietly owned a moon base.", "no moon base in the sources"),
                       ("Revenue reached 9 million dollars.", "a sentence with a figure needs a source")]}
    assert llm.roles() == ["light_review"]


def test_evidence_check_a_supported_sentence_with_an_invented_quote_is_flagged():
    seg = _seg(2, "Jane Founder started a small shop in 1990.")
    llm = Fake(_answer({"started a small shop": {"verdict": "supported", "quote": "The founder sold her shop to a moon colony in 1990"}}))
    res = engine._evidence_check(llm, [seg], _pack())
    assert list(res) == [2] and "could not show where the cited sources say this" in res[2][0][1]


@pytest.mark.parametrize("item", [{"verdict": "supported"}, {"verdict": "supported", "quote": ""}, {"verdict": "supported", "quote": "1990"}])
def test_evidence_check_a_supported_sentence_without_a_real_quote_is_flagged(item):
    res = engine._evidence_check(Fake(_answer({"started": item})), [_seg(2, "Jane Founder started a small shop in 1990.")], _pack())
    assert list(res) == [2]


def test_evidence_check_unsupported_without_a_problem_gets_a_default_reason_and_long_reasons_are_cut():
    seg = _seg(2, "The firm quietly owned a moon base.")
    res = engine._evidence_check(Fake(_answer({"moon": {"verdict": "unsupported"}})), [seg], _pack())
    assert res == {2: [("The firm quietly owned a moon base.", "not stated in the cited sources")]}
    res = engine._evidence_check(Fake(_answer({"moon": {"verdict": "unsupported", "problem": "x" * 400}})), [seg], _pack())
    assert len(res[2][0][1]) == 160


def test_evidence_check_no_claim_without_a_digit_is_fine_and_with_a_digit_is_flagged():
    seg = _seg(4, "Please stay with us now. Revenue reached 9 million dollars.")
    res = engine._evidence_check(Fake(_answer({"stay": {"verdict": "no_claim"}, "Revenue": {"verdict": "no_claim"}})), [seg], _pack())
    assert res == {4: [("Revenue reached 9 million dollars.", "a sentence with a figure needs a source")]}


def test_evidence_check_everything_fine_gives_an_empty_result():
    seg = _seg(1, "Jane Founder started a small shop in 1990. Please stay with us now.")
    res = engine._evidence_check(Fake(_answer({"started": {"verdict": "supported", "quote": GOOD_QUOTE}, "stay": {"verdict": "no_claim"}})),
                                 [seg], _pack())
    assert res == {}


def test_evidence_check_keys_are_segment_indexes_and_each_sentence_is_judged_on_its_own():
    a, b = _seg(5, "Jane Founder started a small shop in 1990. The firm quietly owned a moon base."), _seg(9, "Jane Founder started a small shop in 1990.")
    res = engine._evidence_check(Fake(_answer({"started": {"verdict": "supported", "quote": GOOD_QUOTE},
                                               "moon": {"verdict": "unsupported", "problem": "p"}})), [a, b], _pack())
    assert res == {5: [("The firm quietly owned a moon base.", "p")]}


def test_evidence_check_retries_once_with_the_retry_note_and_uses_the_second_answer():
    seg = _seg(1, "Jane Founder started a small shop in 1990. The firm quietly owned a moon base.")
    replies = [{"verdicts": [{"id": "1.1", "verdict": "supported", "quote": GOOD_QUOTE}]},  # 1.2 left out
               {"verdicts": [{"id": "1.1", "verdict": "supported", "quote": GOOD_QUOTE}, {"id": "1.2", "verdict": "unsupported", "problem": "p"}]}]
    llm = Fake(lambda prompt, role, kw: replies.pop(0))
    res = engine._evidence_check(llm, [seg], _pack())
    assert len(llm.calls) == 2 and not replies
    assert engine._EVIDENCE_RETRY not in llm.calls[0][2] and llm.calls[1][2].endswith(engine._EVIDENCE_RETRY)
    assert llm.roles() == ["light_review", "light_review"]
    assert res == {1: [("The firm quietly owned a moon base.", "p")]}


def test_evidence_check_two_unusable_answers_raise_a_not_api_wide_error_and_ask_only_twice():
    seg = _seg(1, "Jane Founder started a small shop in 1990. The firm quietly owned a moon base.")
    llm = Fake(lambda prompt, role, kw: {"verdicts": [{"id": "1.1", "verdict": "supported", "quote": GOOD_QUOTE}]})
    with pytest.raises(LLMError) as err:
        engine._evidence_check(llm, [seg], _pack())
    assert err.value.api_wide is False and len(llm.calls) == 2


def test_evidence_check_lets_an_api_wide_error_of_the_light_chain_through():
    llm = Fake(lambda prompt, role, kw: LLMError("No model in the light_review chain is usable right now", api_wide=True))
    with pytest.raises(LLMError) as err:
        engine._evidence_check(llm, [_seg(1, "Jane Founder started a small shop in 1990.")], _pack())
    assert err.value.api_wide is True and len(llm.calls) == 1


def test_evidence_prompt_has_every_sentence_id_the_sources_and_no_unfilled_placeholder():
    segs = [_mixed_segment(3), _seg(7, "Jane Founder started a small shop in 1990. Please stay with us now.")]
    llm = Fake(lambda prompt, role, kw: _verdicts(prompt))
    engine._evidence_check(llm, segs, _pack())
    prompt = llm.calls[0][2]
    assert "{{" not in prompt and "}}" not in prompt.replace('"}]}', "")  # the only braces left are the JSON example of the reply
    for sid in ("3.1", "3.2", "3.3", "3.4", "7.1", "7.2"):
        assert re.search(r"^%s \| " % re.escape(sid), prompt, re.M), sid
    assert "Revenue reached 5 million dollars in 2005" in prompt  # the sources text
    assert "English" in prompt and "Hindi" not in prompt.split("SENTENCES TO CHECK")[1].split("\n")[0]
    assert llm.calls[0][1].get("temperature") == 0.0


def test_evidence_prompt_names_hindi_for_devanagari_sentences():
    llm = Fake(lambda prompt, role, kw: _verdicts(prompt))
    engine._evidence_check(llm, [_seg(1, "कंपनी की स्थापना 1990 में हुई थी।")], _pack())
    assert "in Hindi" in llm.calls[0][2]


# ------------------------------------------------------------------ _claim_check

def _many(n, start=0):
    return [_seg(i, "Jane Founder started a small shop in 1990. Number %d stands alone." % i) for i in range(start, start + n)]


def _strong_or_light(prompt, role, kw):
    if role == "light_review":
        return _verdicts(prompt)
    return _claims_ok(prompt)


def test_constants():
    assert engine.EVIDENCE_BATCH == 8 and engine.REVIEW_BATCH == 30


def test_claim_check_strong_reviewer_usable_light_is_never_asked():
    llm = Fake(_strong_or_light)
    assert engine._claim_check(llm, _many(5), _pack()) == {}
    assert llm.roles() == ["review"]
    assert engine._cache(llm)["models"][engine._ckey(_many(1)[0], _pack())] == "gemini:strong-1"


def test_claim_check_strong_reviewer_lists_what_is_unsupported():
    def handler(prompt, role, kw):
        return {"unsupported": [{"segment": 2, "sentence": "Number 2 stands alone.", "reason": "r"}], "checked": checked_numbers(prompt)}
    llm = Fake(handler)
    assert engine._claim_check(llm, _many(4), _pack()) == {2: ["Number 2 stands alone."]}


def test_claim_check_when_strong_is_api_wide_light_finishes_in_batches_of_eight_and_results_are_cached():
    segs = _many(20)
    llm = Fake(lambda prompt, role, kw: WIDE if role == "review" else _verdicts(prompt))
    assert engine._claim_check(llm, segs, _pack()) == {}
    assert llm.roles() == ["review"] + ["light_review"] * 3
    sizes = [len({i.split(".")[0] for i in _ids(c[2])}) for c in llm.calls[1:]]
    assert sizes == [8, 8, 4]
    models = engine._cache(llm)["models"]
    assert {models[engine._ckey(s, _pack())] for s in segs} == {"gemini:light-1"}
    before = len(llm.calls)
    assert engine._claim_check(llm, segs, _pack()) == {}
    assert len(llm.calls) == before  # nothing is asked twice


def test_claim_check_light_findings_are_returned_and_cached_per_segment():
    def handler(prompt, role, kw):
        if role == "review":
            return WIDE
        out = _verdicts(prompt)
        for item in out["verdicts"]:
            if item["id"] == "11.2":
                item.update(verdict="unsupported", problem="p")
        return out
    llm = Fake(handler)
    segs = _many(12)
    assert engine._claim_check(llm, segs, _pack()) == {11: ["Number 11 stands alone."]}
    before = len(llm.calls)
    assert engine._claim_check(llm, segs, _pack()) == {11: ["Number 11 stands alone."]}
    assert len(llm.calls) == before
    assert engine._claim_reasons(llm, segs[11], _pack()) == [("Number 11 stands alone.", "p")]


def test_claim_check_only_the_rest_goes_to_light_when_the_second_strong_batch_fails():
    segs = _many(40)
    state = {"strong": 0}

    def handler(prompt, role, kw):
        if role == "review":
            state["strong"] += 1
            return _claims_ok(prompt) if state["strong"] == 1 else WIDE
        return _verdicts(prompt)
    llm = Fake(handler)
    assert engine._claim_check(llm, segs, _pack()) == {}
    assert llm.roles() == ["review", "review", "light_review", "light_review"]
    asked = [int(i.split(".")[0]) for c in llm.calls[2:] for i in _ids(c[2])]
    assert sorted({a for a in asked}) == list(range(30, 40))  # the failed batch (30..39) is redone, the first 30 are not
    assert [len({i.split(".")[0] for i in _ids(c[2])}) for c in llm.calls[2:]] == [8, 2]
    models = engine._cache(llm)["models"]
    assert models[engine._ckey(segs[0], _pack())] == "gemini:strong-1" and models[engine._ckey(segs[39], _pack())] == "gemini:light-1"


def test_claim_check_the_run_ceiling_is_not_a_reason_to_turn_to_light():
    llm = Fake(lambda prompt, role, kw: LLMError("LLM request ceiling reached (200)", api_wide=True))
    with pytest.raises(LLMError) as err:
        engine._claim_check(llm, _many(3), _pack())
    assert "ceiling reached" in str(err.value) and llm.roles() == ["review"]


def test_claim_check_without_a_light_chain_the_api_wide_error_propagates():
    llm = Fake(lambda prompt, role, kw: WIDE, light=())
    with pytest.raises(LLMError) as err:
        engine._claim_check(llm, _many(3), _pack())
    assert err.value.api_wide is True and llm.roles() == ["review"]


def test_claim_check_a_reviewer_error_that_is_not_api_wide_propagates_and_light_is_not_asked():
    llm = Fake(lambda prompt, role, kw: LLMError("bad reply", api_wide=False))
    with pytest.raises(LLMError) as err:
        engine._claim_check(llm, _many(3), _pack())
    assert err.value.api_wide is False and llm.roles() == ["review"]


def test_claim_check_an_incomplete_strong_reply_twice_does_not_turn_to_light():
    llm = Fake(lambda prompt, role, kw: {"unsupported": [], "checked": []})
    with pytest.raises(LLMError) as err:
        engine._claim_check(llm, _many(3), _pack())
    assert err.value.api_wide is False and llm.roles() == ["review", "review"]


def test_claim_check_a_light_reply_that_stays_incomplete_fails_closed_not_api_wide():
    llm = Fake(lambda prompt, role, kw: WIDE if role == "review" else {"verdicts": []})
    with pytest.raises(LLMError) as err:
        engine._claim_check(llm, _many(3), _pack())
    assert err.value.api_wide is False
    assert engine._cache(llm)["claims"] == {}  # nothing is remembered as clean


def test_claim_check_passes_no_wait_to_strong_calls_only_when_light_reviewers_exist():
    with_light = Fake(_strong_or_light)
    engine._claim_check(with_light, _many(2), _pack())
    assert with_light.calls[0][1].get("no_wait") is True
    without = Fake(_strong_or_light, light=())
    engine._claim_check(without, _many(2), _pack())
    assert "no_wait" not in without.calls[0][1]


def test_claim_check_light_calls_never_carry_no_wait():
    llm = Fake(lambda prompt, role, kw: WIDE if role == "review" else _verdicts(prompt))
    engine._claim_check(llm, _many(2), _pack())
    assert "no_wait" not in llm.calls[1][1]


def test_an_llm_object_without_chains_has_no_light_reviewers_and_is_not_broken():
    class Plain:
        def json(self, prompt, *, role="text", **kw):
            self.kw = kw
            return _claims_ok(prompt)
    plain = Plain()
    assert engine._has_light(plain) is False
    assert engine._claim_check(plain, _many(2), _pack()) == {}
    assert "no_wait" not in plain.kw

    class Broken(Plain):
        def chain(self, role):
            raise RuntimeError("boom")
    assert engine._has_light(Broken()) is False


def test_to_light_conditions():
    light, none = Fake(lambda *a: None), Fake(lambda *a: None, light=())
    assert engine._to_light(light, LLMError("quota", api_wide=True)) is True
    assert engine._to_light(light, LLMError("quota", api_wide=False)) is False
    assert engine._to_light(light, LLMError("LLM request ceiling reached", api_wide=True)) is False
    assert engine._to_light(none, LLMError("quota", api_wide=True)) is False


# ------------------------------------------------------------------ llm_checks

def _script_and_pack():
    pack = make_pack("documentary", "en")
    return build_fixture(CFG, pack), pack


def _editor_pass(prompt):
    return {k: {"pass": True, "issues": []} for k in engine.HOLISTIC}


def _all_light(prompt, role, kw):
    if role == "review":
        return WIDE
    if prompt.startswith("You are a strict editor"):
        return _editor_pass(prompt)
    return _verdicts(prompt)


def _by(checks_):
    return {c.name: c for c in checks_}


def test_llm_checks_the_overall_review_falls_back_to_light_and_reviewed_by_names_it():
    script, pack = _script_and_pack()
    llm = Fake(_all_light)
    res = _by(engine.llm_checks(LIVE_CFG, llm, script, pack))
    assert res["reviewed_by"].detail == "gemini:light-1" and res["reviewed_by"].blocking is False
    assert res["unsupported_claims"].passed
    overall = [c for c in llm.calls if c[2].startswith("You are a strict editor")]
    assert [c[0] for c in overall] == ["review", "light_review"]
    assert "no_wait" not in overall[0][1]  # the overall review still sits out an overload


def test_llm_checks_strong_claim_check_and_light_overall_review_name_both_models():
    script, pack = _script_and_pack()

    def handler(prompt, role, kw):
        if role == "review" and prompt.startswith("You are a strict editor"):
            return WIDE
        if role == "review":
            return _claims_ok(prompt)
        return _editor_pass(prompt)
    res = _by(engine.llm_checks(LIVE_CFG, Fake(handler), script, pack))
    assert res["reviewed_by"].detail == "gemini:light-1, gemini:strong-1"


def test_llm_checks_without_a_light_chain_an_api_wide_error_still_propagates():
    script, pack = _script_and_pack()
    with pytest.raises(LLMError) as err:
        engine.llm_checks(LIVE_CFG, Fake(lambda p, r, k: WIDE, light=()), script, pack)
    assert err.value.api_wide is True


def test_llm_checks_overall_review_without_light_chain_propagates_too():
    script, pack = _script_and_pack()

    def handler(prompt, role, kw):
        return WIDE if prompt.startswith("You are a strict editor") else _claims_ok(prompt)
    with pytest.raises(LLMError) as err:
        engine.llm_checks(LIVE_CFG, Fake(handler, light=()), script, pack)
    assert err.value.api_wide is True


def test_llm_checks_the_ceiling_propagates_even_with_light_reviewers():
    script, pack = _script_and_pack()
    llm = Fake(lambda p, r, k: LLMError("LLM request ceiling reached", api_wide=True))
    with pytest.raises(LLMError) as err:
        engine.llm_checks(LIVE_CFG, llm, script, pack)
    assert "ceiling reached" in str(err.value) and "light_review" not in llm.roles()


# ------------------------------------------------------------------ end to end

class OutOfQuota(Reviewer):
    """Strong reviewers: every call is refused (quota). Light reviewers: honest sentence-by-sentence answers. Everything else
    (the writer's prompts during a repair) is answered like the ordinary scripted reviewer."""

    def __init__(self):
        super().__init__("en")
        self.light_prompts = 0
        self.last_model = {}

    def chain(self, role):
        return [("gemini", "light-1")] if role == "light_review" else [("gemini", "strong-1")]

    def json(self, prompt, *, role="text", **kw):
        if role == "review":
            self.requests_made += 1
            raise LLMError("Every model in the review chain failed: quota", api_wide=True)
        if role == "light_review" and prompt.startswith("You are checking a video script"):
            self.light_prompts += 1
            self.requests_made += 1
            out = []
            for line in prompt.split("\n"):
                m = re.match(r"^(\d+\.\d+) \| [^|]*\| [^:]*:: (.*)$", line)
                if m:
                    if "moon base" in m.group(2):
                        out.append({"id": m.group(1), "verdict": "unsupported", "problem": "no moon base in the sources"})
                    else:
                        out.append({"id": m.group(1), "verdict": "supported", "quote": GOOD_QUOTE})
            self.last_model["review"] = "gemini:light-1"
            return {"verdicts": out}
        out = super().json(prompt, role=role, **kw)
        if role == "light_review":
            self.last_model["review"] = "gemini:light-1"
        return out


def test_end_to_end_strong_reviewers_out_of_quota_light_reviewer_catches_the_planted_sentence_and_the_repair_removes_it():
    pack = make_pack("documentary", "en")
    script = build_fixture(CFG, pack)
    planted = "The company quietly owned a small moon base."
    script.segments[8].narration += " " + planted
    llm = OutOfQuota()
    first = review(LIVE_CFG, llm, script, pack)
    checks_ = _by(first.checks)
    assert checks_["unsupported_claims"].passed is False
    assert "segment 8" in checks_["unsupported_claims"].detail and planted in checks_["unsupported_claims"].detail
    assert checks_["reviewed_by"].detail == "gemini:light-1"
    assert llm.light_prompts >= 1
    fixed = revise(LIVE_CFG, llm, script, pack, first)
    assert not any("moon base" in s.narration for s in fixed.segments)
    second = review(LIVE_CFG, llm, fixed, pack)
    assert _by(second.checks)["unsupported_claims"].passed


# ------------------------------------------------------------------ sentence verdict cache: cutting flagged sentences instead of dropping segments

import copy

BODY3 = ("Jane Founder started a small shop in 1990. The firm quietly owned a moon base. "
         "Please stay with us now and keep listening closely to the story.")
BODY3_CUT = "Jane Founder started a small shop in 1990. Please stay with us now and keep listening closely to the story."


def _light_judge(flag=("moon base",), record=None):
    """A light reviewer that says 'supported' (real quote) for a sentence with a figure, 'no_claim' for the rest, and 'unsupported'
    for any sentence containing one of `flag`. Strong reviewers are out of quota (so the light path is taken)."""
    def handler(prompt, role, kw):
        if role == "review":
            return WIDE
        if record is not None:
            record.append(prompt)
        out = []
        for line in prompt.split("\n"):
            m = re.match(r"^(\d+\.\d+) \| [^|]*\| [^:]*:: (.*)$", line)
            if not m:
                continue
            sid, sent = m.group(1), m.group(2)
            if any(f in sent for f in flag):
                out.append({"id": sid, "verdict": "unsupported", "problem": "not in the sources"})
            elif "started a small shop" in sent:
                out.append({"id": sid, "verdict": "supported", "quote": GOOD_QUOTE})
            else:
                out.append({"id": sid, "verdict": "no_claim"})
        return {"verdicts": out}
    return handler


def _skeys(llm):
    return engine._cache(llm)["sentences"]


def test_sentence_cache_starts_empty_in_every_cache():
    llm = Fake(lambda *a: None)
    assert engine._cache(llm)["sentences"] == {}


def test_evidence_check_records_clean_sentences_with_the_model_name_and_only_those():
    seg = _seg(3, "Jane Founder started a small shop in 1990. The firm quietly owned a moon base. Please stay with us now. "
                  "Revenue reached 9 million dollars. The founder sold her shop to a moon colony in 1990.")
    llm = Fake(_answer({
        "started a small shop": {"verdict": "supported", "quote": GOOD_QUOTE},
        "moon base": {"verdict": "unsupported", "problem": "p"},
        "stay with us": {"verdict": "no_claim"},
        "9 million": {"verdict": "no_claim"},
        "moon colony": {"verdict": "supported", "quote": "The founder sold her shop to a moon colony in 1990"}}))
    engine._evidence_check(llm, [seg], _pack())
    pack, sents = _pack(), rules.sentences(seg.narration)
    cache = _skeys(llm)
    assert set(cache) == {engine._skey(seg, sents[0], pack), engine._skey(seg, sents[2], pack)}
    assert set(cache.values()) == {"gemini:light-1"}
    for flagged in (sents[1], sents[3], sents[4]):  # unsupported, no_claim with a digit, supported with a quote not in the sources
        assert engine._skey(seg, flagged, pack) not in cache


def test_list_check_never_fills_the_sentence_cache():
    llm = Fake(_strong_or_light)
    engine._claim_check(llm, _many(3), _pack())
    assert llm.roles() == ["review"] and engine._cache(llm)["sentences"] == {}


def test_skey_differs_with_claim_kind_source_ids_and_sentence():
    pack, text = _pack(), "Jane Founder started a small shop in 1990."
    base = engine._skey(_seg(1, text), text, pack)
    assert base == engine._skey(_seg(7, "other"), text, pack)  # the segment's index and narration are not part of the key
    assert base != engine._skey(_seg(1, text, kind="opinion"), text, pack)
    assert base != engine._skey(_seg(1, text, sids=("S2",)), text, pack)
    assert base != engine._skey(_seg(1, text, sids=("S1", "S2")), text, pack)
    assert base != engine._skey(_seg(1, text), "Jane Founder started a big shop in 1990.", pack)


def test_skey_ignores_case_and_edge_punctuation_like_norm():
    pack, seg = _pack(), _seg(1, "x")
    assert engine._skey(seg, "Jane Founder started a small shop in 1990.", pack) == engine._skey(seg, "JANE  founder started a small shop in 1990!", pack)
    assert engine._norm("Hello there.") == engine._norm("  hello there!! ")


def test_skey_follows_the_length_of_the_cited_sources():
    pack, seg = _pack(), _seg(1, "x")
    before = engine._skey(seg, "Jane Founder started a small shop in 1990.", pack)
    pack.source("S1").text = pack.source("S1").text + " More text."
    assert engine._skey(seg, "Jane Founder started a small shop in 1990.", pack) != before


def _judged(flag=("moon base",), text=BODY3, index=3):
    llm = Fake(_light_judge(flag))
    seg = _seg(index, text)
    engine._evidence_check(llm, [seg], _pack())
    return llm, seg


def test_sentences_clean_true_when_every_sentence_has_a_clean_verdict():
    llm, seg = _judged(flag=())
    assert engine._sentences_clean(llm, seg, _pack()) is True


def test_sentences_clean_false_when_one_sentence_was_flagged_or_unknown():
    llm, seg = _judged()
    assert engine._sentences_clean(llm, seg, _pack()) is False
    assert engine._sentences_clean(llm, _seg(3, BODY3_CUT), _pack()) is True
    assert engine._sentences_clean(llm, _seg(3, BODY3_CUT + " A brand new sentence arrives at the end."), _pack()) is False


def test_sentences_clean_false_with_an_empty_cache():
    assert engine._sentences_clean(Fake(lambda *a: None), _seg(3, BODY3_CUT), _pack()) is False


def test_sentences_clean_false_for_the_same_sentences_under_another_claim_kind_or_source():
    llm, _ = _judged()
    assert engine._sentences_clean(llm, _seg(3, BODY3_CUT), _pack()) is True
    assert engine._sentences_clean(llm, _seg(3, BODY3_CUT, kind="opinion"), _pack()) is False
    assert engine._sentences_clean(llm, _seg(3, BODY3_CUT, sids=("S2",)), _pack()) is False


def test_claim_check_asks_nothing_for_a_segment_whose_sentences_are_all_clean_and_fills_the_segment_cache():
    llm, _ = _judged()
    rest = _seg(3, BODY3_CUT)
    before = len(llm.calls)
    assert engine._claim_check(llm, [rest], _pack()) == {}
    assert len(llm.calls) == before
    cache = engine._cache(llm)
    assert cache["claims"][engine._ckey(rest, _pack())] == []
    assert cache["models"][engine._ckey(rest, _pack())] == "gemini:light-1"


def test_claim_check_asks_for_a_segment_with_one_unknown_sentence():
    llm, _ = _judged()
    unknown = _seg(3, BODY3_CUT + " A brand new sentence arrives at the end.")
    before = len(llm.calls)
    assert engine._claim_check(llm, [unknown], _pack()) == {}
    assert len(llm.calls) > before
    assert engine._ckey(unknown, _pack()) in engine._cache(llm)["claims"]


def test_claim_check_a_segment_of_the_same_words_under_another_claim_kind_is_asked():
    llm, _ = _judged()
    before = len(llm.calls)
    engine._claim_check(llm, [_seg(3, BODY3_CUT, kind="opinion")], _pack())
    assert len(llm.calls) > before


def test_cut_to_checked_cuts_the_flagged_sentence_and_keeps_the_rest():
    llm, seg = _judged()
    assert engine._cut_to_checked(llm, seg, ["The firm quietly owned a moon base."], _pack()) is True
    assert seg.narration == BODY3_CUT


def test_cut_to_checked_false_and_untouched_without_sentences():
    llm, seg = _judged()
    assert engine._cut_to_checked(llm, seg, [], _pack()) is False
    assert seg.narration == BODY3


def test_cut_to_checked_false_and_untouched_with_an_empty_sentence_cache():
    seg = _seg(3, BODY3)
    assert engine._cut_to_checked(Fake(lambda *a: None), seg, ["The firm quietly owned a moon base."], _pack()) is False
    assert seg.narration == BODY3


def test_cut_to_checked_false_when_fewer_than_ten_words_would_be_left():
    short = "Jane Founder started a small shop in 1990. The firm quietly owned a moon base. Stay."  # 9 words left
    llm, seg = _judged(text=short)
    assert engine._cut_to_checked(llm, seg, ["The firm quietly owned a moon base."], _pack()) is False
    assert seg.narration == short


def test_cut_to_checked_false_when_the_flagged_sentence_is_not_in_the_segment():
    llm, seg = _judged()
    assert engine._cut_to_checked(llm, seg, ["The firm secretly owned a submarine."], _pack()) is False
    assert seg.narration == BODY3


def test_cut_to_checked_false_when_a_remaining_sentence_has_no_clean_verdict():
    llm, seg = _judged(flag=("moon base", "keep listening"))
    assert engine._cut_to_checked(llm, seg, ["The firm quietly owned a moon base."], _pack()) is False
    assert seg.narration == BODY3
    # a sentence the cache never saw: the cache is not empty, but this sentence was never judged
    other = _seg(4, BODY3 + " Yet another sentence that nobody judged.")
    assert engine._cut_to_checked(llm, other, ["The firm quietly owned a moon base."], _pack()) is False
    assert other.narration == BODY3 + " Yet another sentence that nobody judged."


def test_cut_to_checked_one_failed_cut_leaves_even_the_cuts_that_worked_undone():
    llm, seg = _judged(text=BODY3 + " The firm quietly owned a yacht club too.", flag=("moon base", "yacht"))
    assert engine._cut_to_checked(llm, seg, ["The firm quietly owned a moon base.", "Nothing like this is there."], _pack()) is False
    assert "moon base" in seg.narration


# ---- _verify_added

def _script_with(text, index=10):
    pack = _pack()
    old = build_fixture(CFG, pack)
    new = copy.deepcopy(old)
    new.segments[index].narration = text
    new.segments[index].source_ids = ["S1"]
    new.segments[index].claim_kind = "fact"
    return old, new, pack


def test_verify_added_after_an_evidence_check_keeps_the_clean_sentences_of_a_changed_segment():
    old, new, pack = _script_with(BODY3)
    seen = []
    llm = Fake(_light_judge(record=seen))
    count = len(new.segments)
    engine._verify_added(CFG, llm, new, old, pack, False)
    assert len(new.segments) == count
    kept = new.segments[10].narration  # the deterministic repair may prefix an attribution to the first sentence
    assert "moon base" not in kept and "started a small shop in 1990" in kept and kept.endswith("keep listening closely to the story.")
    assert len(rules.sentences(kept)) == 2
    asked = len(llm.calls)
    assert engine._claim_check(llm, [new.segments[10]], pack) == {}  # the review that follows asks nothing new
    assert len(llm.calls) == asked


def test_verify_added_removes_a_changed_segment_whose_every_sentence_is_flagged():
    text = "The firm quietly owned a moon base. The firm also ran a secret moon base nearby for years."
    old, new, pack = _script_with(text)
    count = len(new.segments)
    engine._verify_added(CFG, Fake(_light_judge(flag=("moon base",))), new, old, pack, False)
    assert len(new.segments) == count - 1
    assert not any("moon base" in s.narration for s in new.segments)


def test_verify_added_after_a_list_check_removes_a_flagged_changed_segment_whole_as_before():
    old, new, pack = _script_with(BODY3)

    def handler(prompt, role, kw):
        unsupported = []
        for n in checked_numbers(prompt):
            if n == 10:
                unsupported.append({"segment": 10, "sentence": "The firm quietly owned a moon base.", "reason": "r"})
        return {"unsupported": unsupported, "checked": checked_numbers(prompt)}
    llm = Fake(handler)
    count = len(new.segments)
    engine._verify_added(CFG, llm, new, old, pack, False)
    assert llm.roles() == ["review"] and engine._cache(llm)["sentences"] == {}
    assert len(new.segments) == count - 1
    assert BODY3_CUT not in [s.narration for s in new.segments] and not any("moon base" in s.narration for s in new.segments)


def test_end_to_end_the_repaired_segment_keeps_its_clean_sentences_and_the_second_review_asks_nothing_about_it():
    pack = make_pack("documentary", "en")
    script = build_fixture(CFG, pack)
    planted = "The company quietly owned a small moon base."
    first_two = rules.sentences(script.segments[8].narration)[:2]
    script.segments[8].narration = " ".join(first_two + [planted])
    assert len(rules.sentences(script.segments[8].narration)) == 3
    llm = OutOfQuota()
    first = review(LIVE_CFG, llm, script, pack)
    assert _by(first.checks)["unsupported_claims"].passed is False
    before_revise = llm.light_prompts
    fixed = revise(LIVE_CFG, llm, script, pack, first)
    assert llm.light_prompts == before_revise  # what is left of the segment is judged by its sentence verdicts: no new request
    assert len(fixed.segments) == len(script.segments)  # nothing was removed
    kept = [s for s in fixed.segments if s.narration and first_two[1] in s.narration]
    assert len(kept) == 1 and "moon base" not in kept[0].narration and len(rules.sentences(kept[0].narration)) == 2
    asked = llm.light_prompts
    second = review(LIVE_CFG, llm, fixed, pack)
    assert _by(second.checks)["unsupported_claims"].passed
    assert llm.light_prompts == asked  # no sentence of the kept segment (or any other) went to the reviewer again
