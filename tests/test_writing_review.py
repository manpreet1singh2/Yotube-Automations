"""An imperfect reviewer and writer against the real engine: every planted unsupported sentence must end either repaired-and-passing
or failing closed, never passing with the sentence still in the script. Offline: no model is ever called."""
from __future__ import annotations

import copy
import unicodedata

import pytest

from test_writing import CFG, LIVE_CFG, Reviewer, ScriptedLLM, checked_numbers, make_pack
from wealthdocs.llm import LLMError
from wealthdocs.models import Segment, Source
from wealthdocs.writing import checks, engine, fit_duration, review, revise, rules, write_script
from wealthdocs.writing.fixtures import build_fixture

PLANT = {"en": ("moon base", "The company quietly owned a small moon base."),
         "hi": ("चाँद पर", "कंपनी के पास चाँद पर \u095bमीन का एक छोटा अड्डा भी था।")}  # \u095b: precomposed nuqta letter
MODES = ["exact", "off_by_one", "unparseable_number", "paraphrase", "nfd", "zero_width"]
FAIL_CLOSED = ["wrong_schema", "empty", "truncated", "list_of_strings", "paraphrase_bad_number", "missing_checked_entry"]


class Imperfect(Reviewer):
    """Claim checker that reports the planted sentence in a flawed way (the other prompts are answered by the good Reviewer)."""

    def __init__(self, lang, mode):
        super().__init__(lang)
        self.mode = mode

    def json(self, prompt, **kw):
        mark = PLANT[self.lang][0]
        if not (prompt.startswith("You are a strict fact-checker") and mark in prompt):
            return super().json(prompt, **kw)
        self.requests_made += 1
        self.prompts.append(prompt)
        block = prompt.split("SEGMENTS:\n")[1].split("\n\nSOURCES:")[0]
        line = next(x for x in block.split("\n") if mark in x)
        idx = int(line[1:line.index("]")])
        sent = PLANT[self.lang][1]
        allnums = checked_numbers(prompt)
        item = {"segment": idx, "sentence": sent, "reason": "the source does not say this"}
        mode = self.mode
        if mode == "off_by_one":
            item["segment"] = idx + 1
        elif mode == "unparseable_number":
            item["segment"] = "the eighth one"
        elif mode == "paraphrase":
            item["sentence"] = "The firm secretly had a little lunar outpost" if self.lang == "en" else "फ़र्म के पास चंद्रमा पर कोई ठिकाना था"
        elif mode == "paraphrase_bad_number":
            item["sentence"], item["segment"] = "The firm secretly had a little lunar outpost", 99999
        elif mode == "nfd":
            item["sentence"] = unicodedata.normalize("NFD", sent)
        elif mode == "zero_width":
            item["sentence"] = sent[:8] + "\u200d\u200b" + sent[8:]
        if mode == "wrong_schema":
            return {"results": [{"segment": idx, "supported": False}]}
        if mode == "empty":
            return {}
        if mode == "list_of_strings":
            return ["segment %d is unsupported" % idx]
        if mode == "truncated":
            return {"unsupported": [item]}
        if mode == "missing_checked_entry":
            return {"unsupported": [item], "checked": [n for n in allnums if n != idx]}
        return {"unsupported": [item], "checked": allnums}


def _plant(lang, kind="documentary", at=8):
    pack = make_pack(kind, lang)
    script = build_fixture(CFG, pack)
    script.segments[at].narration += " " + PLANT[lang][1]
    return pack, script


def _run(lang, mode, kind="documentary"):
    pack, script = _plant(lang, kind)
    llm = Imperfect(lang, mode)
    try:
        first = review(LIVE_CFG, llm, script, pack)
        script2 = revise(LIVE_CFG, llm, script, pack, first)
        second = review(LIVE_CFG, llm, script2, pack)
    except LLMError as exc:
        assert not exc.api_wide
        return None, None, None  # failed closed
    return first, script2, second


def _present(script, lang):
    return any(PLANT[lang][0] in g.narration for g in script.segments)


@pytest.mark.parametrize("lang", ["en", "hi"])
@pytest.mark.parametrize("mode", MODES)
def test_imperfect_reviewer_is_repaired_and_the_sentence_is_gone(lang, mode):
    first, script2, second = _run(lang, mode)
    assert first is not None and not first.passed
    assert second.passed, [(c.name, c.detail[:150]) for c in second.failures()]
    assert not _present(script2, lang)


@pytest.mark.parametrize("lang", ["en", "hi"])
@pytest.mark.parametrize("mode", FAIL_CLOSED)
def test_unusable_reviewer_answer_fails_closed(lang, mode):
    first, script2, second = _run(lang, mode)
    if first is None:
        return
    assert not first.passed
    assert not second.passed or not _present(script2, lang)  # never a pass with the planted sentence still in the script


@pytest.mark.parametrize("mode", ["wrong_schema", "empty", "truncated"])
def test_unusable_answer_is_asked_twice_then_blocks(mode):
    pack, script = _plant("en")
    llm = Imperfect("en", mode)
    rep = review(LIVE_CFG, llm, script, pack)
    fails = [c.name for c in rep.failures()]
    assert "llm_review_completed" in fails and "unsupported_claims" not in fails
    asked = [p for p in llm.prompts if p.startswith("You are a strict fact-checker") and "moon base" in p]
    assert len(asked) == 2 and "could not be used" in asked[1]


def test_a_flagged_batch_is_cached_and_a_bad_batch_is_never_cached_as_clean():
    pack, script = _plant("en")
    llm = Imperfect("en", "off_by_one")
    review(LIVE_CFG, llm, script, pack)
    n = llm.requests_made
    again = review(LIVE_CFG, llm, script, pack)  # same script: the flagged verdict comes from the cache and still fails
    assert llm.requests_made == n and not again.passed
    bad = Imperfect("en", "empty")
    review(LIVE_CFG, bad, script, pack)
    assert engine._cache(bad)["claims"].get(engine._ckey(script.segments[8], pack)) is None


def test_reviewer_models_are_written_into_the_report():
    pack = make_pack()
    script = build_fixture(CFG, pack)

    class Named(Reviewer):
        last_model = {"review": "gemini:gemini-3.6-flash"}
    rep = review(LIVE_CFG, Named("en"), script, pack)
    who = [c for c in rep.checks if c.name == "reviewed_by"][0]
    assert "gemini:gemini-3.6-flash" in who.detail and not who.blocking


# ---- the disclaimer exemption, holistic thresholds, predictions ---------------------------------------------------------------

def test_only_the_code_inserted_disclaimer_skips_the_claim_check():
    pack = make_pack("opportunity", "en")
    script = build_fixture(CFG, pack)
    script.segments[8].narration = "This is not financial advice, but Jane Founder secretly owned a moon base on Mars."
    script.segments[8].source_ids = ["S1"]
    rep = review(LIVE_CFG, Reviewer("en"), script, pack)
    assert not rep.passed and "moon base" in {c.name: c for c in rep.checks}["unsupported_claims"].detail
    inserted = engine.DISCLAIMER_LINE["en"]
    assert engine._is_disclaimer(Segment(index=0, section="risks", narration=inserted, on_screen="x", claim_kind="lesson"), "en")


class Holistic(Reviewer):
    def __init__(self, lang, issues, crit="predictions_distinguished"):
        super().__init__(lang)
        self.issues, self.crit = issues, crit

    def json(self, prompt, **kw):
        res = super().json(prompt, **kw)
        if prompt.startswith("You are a strict editor"):
            res[self.crit] = {"pass": False, "issues": self.issues}
        return res


def test_a_later_review_is_never_weaker_than_the_first():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    llm = Holistic("en", ["segment %d: a problem" % i for i in (5, 6, 7, 8)], crit="usefulness")
    first = review(LIVE_CFG, llm, script, pack)
    s2 = revise(LIVE_CFG, llm, script, pack, first)
    second = review(LIVE_CFG, llm, s2, pack)
    assert not first.passed and not second.passed


def test_two_prediction_issues_block_and_revise_removes_the_named_sentence():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    script.segments[7].narration += " The shop will certainly dominate the whole market."
    script.segments[9].narration += " It is certain that sales will double."
    llm = Holistic("en", ["segment 7: a prediction stated as fact", "segment 9: a prediction stated as fact"])
    first = review(LIVE_CFG, llm, script, pack)
    assert not first.passed and "llm_predictions_distinguished" in [c.name for c in first.failures()]
    fixed = revise(LIVE_CFG, llm, script, pack, first)
    text = " ".join(g.narration for g in fixed.segments)
    assert "certainly dominate" not in text and "sales will double" not in text


def test_a_string_in_issues_is_one_issue():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    assert engine._holistic_issues({"issues": "segment 3: one single complaint"}, script, "no_filler") == ["segment 3: one single complaint"]


# ---- title, description, tags ----------------------------------------------------------------------------------------------------

def test_metadata_numbers_must_be_in_the_narration():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    script.title = "Jane Founder: How She Made 90 Billion Dollars"
    assert not checks.metadata_supported(script, pack).passed
    assert not review(LIVE_CFG, Reviewer("en"), script, pack).passed


def test_unsupported_metadata_is_replaced_by_claim_free_metadata_and_the_subject_survives():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    script.segments[8].narration += " " + PLANT["en"][1]
    script.title, script.description = "Jane Founder: 90 Billion Dollars", "Jane Founder won a prize.\nShe invented the internet."

    class W(Reviewer):
        def json(self, prompt, **kw):
            if prompt.startswith("Write the YouTube metadata"):
                return {"title": "Jane Founder and the 77 Billion Dollar Empire", "description": "An empire of 77 billion dollars.\nIt is told here.",
                        "tags": ["a", "b"], "thumbnail_text": "Big Story"}
            return super().json(prompt, **kw)
    llm = W("en")
    first = review(LIVE_CFG, llm, script, pack)
    fixed = revise(LIVE_CFG, llm, script, pack, first)
    assert "77" not in fixed.title + fixed.description and "90" not in fixed.title + fixed.description
    second = review(LIVE_CFG, llm, fixed, pack)
    assert second.passed, [(c.name, c.detail[:120]) for c in second.failures()]
    assert "Jane Founder" in fixed.title


def test_reviewer_flagging_title_or_description_blocks_and_is_rebuilt():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    script.description = "Jane Founder secretly owned a moon base.\nShe built a small shop."

    class M(Reviewer):
        def json(self, prompt, **kw):
            if prompt.startswith("You are a strict fact-checker") and "TITLE:" in prompt and "moon base" in prompt:
                self.requests_made += 1
                return {"unsupported": [{"segment": engine.META_INDEX, "sentence": "Jane Founder secretly owned a moon base.", "reason": "x"}],
                        "checked": checked_numbers(prompt)}
            return super().json(prompt, **kw)
    llm = M("en")
    first = review(LIVE_CFG, llm, script, pack)
    assert "metadata_claims" in [c.name for c in first.failures()]
    fixed = revise(LIVE_CFG, llm, script, pack, first)
    assert "moon base" not in fixed.description
    assert review(LIVE_CFG, llm, fixed, pack).passed


# ---- repairs add no empty or wrong words ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("lang", ["en", "hi"])
def test_attribution_and_dating_name_the_publisher_and_never_guess(lang):
    pack = make_pack("documentary", lang)
    seg = Segment(index=0, section="body", narration="Revenue reached 5 million dollars." if lang == "en" else "कमाई 5 मिलियन डॉलर तक पहुँची।",
                  on_screen="x", claim_kind="fact", source_ids=["S1"])
    s2 = copy.deepcopy(seg)
    assert engine._date_it(s2, pack, lang)
    assert ("2025 report by Pub" in s2.narration) if lang == "en" else ("रॉयटर्स की 2025 की एक रिपोर्ट" in s2.narration)
    pack.sources[0].publisher = ""
    assert not engine._date_it(copy.deepcopy(seg), pack, lang) and not engine._attribute(copy.deepcopy(seg), pack, lang)


def test_hindi_latin_publisher_that_cannot_be_written_in_devanagari_is_not_attributed():
    pack = make_pack("documentary", "hi")
    pack.sources[0].publisher = "Zxqv Weekly"
    seg = Segment(index=0, section="body", narration="कमाई 5 मिलियन डॉलर तक पहुँची।", on_screen="x", claim_kind="fact", source_ids=["S1"])
    assert not engine._attribute(seg, pack, "hi")
    pack.sources[0].publisher = "Reuters"
    assert engine._attribute(seg, pack, "hi") and "रॉयटर्स के अनुसार" in seg.narration and not rules.LATIN.search(seg.narration)


def test_numbers_check_ignores_dates_and_small_counts_only_when_plain():
    pack = make_pack()
    pack.sources[0].published = "2026-12-31"
    pack.sources[0].text = "Jane Founder started a small shop."
    script = build_fixture(CFG, pack)
    seg = Segment(index=8, section="body", narration="Revenue grew 31 percent and 12 thousand staff worked there in 2026.", on_screen="x",
                  claim_kind="fact", source_ids=["S1"])
    script.segments[8] = seg
    assert not checks.numbers_match_sources(script, pack).passed
    seg.narration = "Revenue grew 8 percent in 2026."
    assert not checks.numbers_match_sources(script, pack).passed  # a small number followed by percent is not exempt
    seg.narration = "She opened 3 shops in 2026."
    assert checks.numbers_match_sources(script, pack).passed  # a plain small count is; the year of the date counts as a year


# ---- the smaller robustness points --------------------------------------------------------------------------------------------------

def test_hook_rewrite_failure_falls_back_to_the_deterministic_trim():
    pack = make_pack()

    class L(ScriptedLLM):
        def json(self, prompt, **kw):
            if prompt.startswith("Rewrite the opening"):
                raise LLMError("bad json twice", api_wide=False)
            return super().json(prompt, **kw)
    llm = L(pack)
    for g in llm.fixture.segments:
        if g.section == "hook":
            g.narration += " " + " ".join(["word"] * 40)
    script = write_script(LIVE_CFG, llm, pack)
    assert sum(len(g.narration.split()) for g in script.segments if g.section == "hook") <= 75


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_a_sole_conclusion_with_an_unsupported_sentence_gets_a_claim_free_line(lang):
    pack = make_pack("documentary", lang)
    script = build_fixture(CFG, pack)
    last = copy.deepcopy([g for g in script.segments if g.section == "conclusion"][-1])
    script.segments = [g for g in script.segments if g.section != "conclusion"] + [last]
    last.narration = PLANT[lang][1]
    for i, g in enumerate(script.segments):
        g.index = i
    llm = Imperfect(lang, "exact")
    first = review(LIVE_CFG, llm, script, pack)
    fixed = revise(LIVE_CFG, llm, script, pack, first)
    assert not _present(fixed, lang) and fixed.segments[-1].section == "conclusion"
    assert review(LIVE_CFG, llm, fixed, pack).passed


def test_cut_never_removes_the_last_practical_steps_or_the_last_segment_of_a_section():
    pack = make_pack("opportunity", "en")
    script = build_fixture(CFG, pack)
    out = engine._cut(copy.deepcopy(script), 10 ** 6)
    assert sum(1 for g in out.segments if g.section == "lessons" and g.claim_kind == "lesson") >= 3
    assert {g.section for g in out.segments} >= {"hook", "intro", "body", "lessons", "risks", "conclusion"}


def test_fit_duration_keeps_the_metadata_supported_after_a_cut():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    out = fit_duration(CFG, Reviewer("en"), script, pack, 700.0)
    assert checks.metadata_supported(out, pack).passed


def test_on_screen_fallback_splits_on_danda_and_cuts_at_a_word():
    text = "यह पहला वाक्य है जो काफ़ी लंबा है और चलता ही जाता है बहुत देर तक"
    seg = engine._clean_segment({"narration": text + "। दूसरा वाक्य।"}, "body", set(), ["X"])
    assert "।" not in seg.on_screen and len(seg.on_screen) <= 40 and seg.on_screen.split()[-1] in text.split()


def test_extension_uses_sources_the_script_has_used_least():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    pack.sources = [Source(id="S%d" % i, title="T%d" % i, url="https://e/%d" % i, publisher="P", published="2025-05-01", text="x y z " * 3000)
                    for i in range(1, 9)]
    for g in script.segments:
        g.source_ids = ["S1"]
    block = engine._extension_sources(pack, script)
    assert "[S1] " not in block and "[S8] " in block


# ---- the real extend path and a weak writer ---------------------------------------------------------------------------------------

class Writer(Reviewer):
    """Answers the extension prompt with one supported segment and one with an invented sentence."""

    def json(self, prompt, **kw):
        if "is too short by about" in prompt:
            self.requests_made += 1
            after = next(int(x.split(" ")[0]) for x in prompt.split("EXISTING NARRATION (index: text):\n")[1].split("\n") if "[body]" in x)
            base = {"on_screen": "More", "claim_kind": "fact", "source_ids": ["S1"], "visual_kind": "concept", "visual_query": "shop", "entities": ["Jane Founder"]}
            return [{**base, "after": after, "narration": "The new extra chapter explains how revenue reached 5 million dollars in 2005, according to Pub, and why that mattered."},
                    {**base, "after": after + 1, "narration": "A second new chapter covers the shop in 1990. The company quietly owned a small moon base."}]
        return super().json(prompt, **kw)


def test_extended_text_is_judged_before_it_can_pass():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    target = checks.target_words(LIVE_CFG, "en")
    while script.word_count() >= 0.88 * target:
        at = next(i for i, g in enumerate(script.segments) if g.section == "body" and i > 12)
        del script.segments[at]
        for i, g in enumerate(script.segments):
            g.index = i
    script.segments[6].narration += " " + PLANT["en"][1]  # the first review fails, so revise runs and must refill the length
    llm = Writer("en")
    first = review(LIVE_CFG, llm, script, pack)
    fixed = revise(LIVE_CFG, llm, script, pack, first)
    text = " ".join(g.narration for g in fixed.segments)
    assert "extra chapter" in text and "moon base" not in text
    assert [p for p in llm.prompts if p.startswith("You are a strict fact-checker") and "extra chapter" in p], "new segments must be judged"
    assert review(LIVE_CFG, llm, fixed, pack).passed


def test_a_weak_writer_that_returns_too_few_segments_is_not_published():
    pack = make_pack("opportunity", "en")
    llm = ScriptedLLM(pack)  # writes 4 segments per batch and nothing on extension
    script = write_script(LIVE_CFG, llm, pack)
    assert len(script.segments) < 12
    rep = review(LIVE_CFG, llm, script, pack)
    assert not rep.passed
    with pytest.raises(LLMError) as exc:
        revise(LIVE_CFG, llm, script, pack, rep)
    assert "too thin" in str(exc.value) and not exc.value.api_wide


# ---- the overall (story, usefulness, filler, predictions) review must also fail closed -----------------------------------------
class EmptyOverall(Reviewer):
    """Claim checks are answered properly; the overall review comes back unusable `times` times before a proper answer."""

    def __init__(self, lang, times, bad):
        super().__init__(lang)
        self.left, self.bad, self.asked = times, bad, 0

    def json(self, prompt, **kw):
        if prompt.startswith("You are a strict editor"):
            self.asked += 1
            if self.left > 0:
                self.left -= 1
                self.requests_made += 1
                return copy.deepcopy(self.bad)
        return super().json(prompt, **kw)


@pytest.mark.parametrize("bad", [{}, [], "fine", {"logical_flow": {"pass": True, "issues": []}},
                                 {k: True for k in engine.HOLISTIC}])
def test_unusable_overall_review_is_never_a_pass(bad):
    pack = make_pack("documentary", "en")
    script = build_fixture(CFG, pack)
    llm = EmptyOverall("en", times=2, bad=bad)
    report = review(LIVE_CFG, llm, script, pack)
    done = [c for c in report.checks if c.name == "llm_review_completed"]
    assert done and not done[0].passed and done[0].blocking and not report.passed
    assert llm.asked == 2  # asked once more, then failed closed
    assert not any(c.name.startswith("llm_logical_flow") for c in report.checks)


def test_overall_review_is_asked_again_once_and_then_counts():
    pack = make_pack("documentary", "en")
    script = build_fixture(CFG, pack)
    llm = EmptyOverall("en", times=1, bad={})
    report = review(LIVE_CFG, llm, script, pack)
    assert llm.asked == 2 and report.passed
    assert any(c.name == "llm_logical_flow" and c.passed for c in report.checks)
    review(LIVE_CFG, llm, script, pack)  # cached: an unchanged script costs no further overall request
    assert llm.asked == 2
