from __future__ import annotations

import copy

import pytest

from wealthdocs import config as wconfig
from wealthdocs.llm import MockLLM
from wealthdocs.models import KINDS, LANGUAGES, ResearchPack, Source, Topic
from wealthdocs.writing import checks, fit_duration, review, revise, write_script
from wealthdocs.writing.fixtures import build_fixture
from wealthdocs.writing.engine import _cut

CFG = wconfig.load(mock=True)
LIVE_CFG = wconfig.load(mock=False)


def make_pack(kind="documentary", language="en", subject="Jane Founder"):
    topic = Topic(kind=kind, language=language, slug="%s-x" % kind, title="T", subject=subject)
    srcs = [Source(id="S%d" % i, title="Source %d" % i, url="https://e/%d" % i, publisher="Pub", published="2025-05-01",
                   text="Jane Founder started a small shop in 1990. Revenue reached 5 million dollars in 2005. " * 30) for i in (1, 2, 3)]
    return ResearchPack(topic=topic, sources=srcs)


def names(report):
    return {c.name: c for c in report.checks}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("lang", LANGUAGES)
def test_mock_script_passes_review(kind, lang):
    pack = make_pack(kind, lang)
    script = write_script(CFG, MockLLM(CFG), pack)
    report = review(CFG, MockLLM(CFG), script, pack)
    assert report.passed, [(c.name, c.detail) for c in report.failures()]
    n = script.word_count()
    assert (1250 <= n <= 1500) if lang == "en" else (1100 <= n <= 1300)
    assert 35 <= len(script.segments) <= 60
    assert [s.index for s in script.segments] == list(range(len(script.segments)))
    assert script.segments[0].section == "hook" and script.segments[-1].section == "conclusion"
    assert all(s.visual_query.isascii() for s in script.segments)
    assert len(script.title) <= 95


def test_mock_hindi_is_devanagari_without_digits():
    script = write_script(CFG, MockLLM(CFG), make_pack("opportunity", "hi"))
    text = " ".join(s.narration for s in script.segments)
    assert not any(c.isascii() and c.isalnum() for c in text)


def test_mock_is_deterministic():
    pack = make_pack()
    a = write_script(CFG, MockLLM(CFG), pack).to_dict()
    b = write_script(CFG, MockLLM(CFG), pack).to_dict()
    assert a == b


# ---------------------------------------------------------------- deterministic checks, bad scripts

def good(kind="opportunity", lang="en"):
    pack = make_pack(kind, lang)
    return build_fixture(CFG, pack), pack


def failing(script, pack, name):
    report = review(CFG, MockLLM(CFG), script, pack)
    assert not report.passed
    assert name in [c.name for c in report.failures()], [(c.name, c.detail) for c in report.failures()]
    return names(report)[name]


def test_bad_unknown_source():
    s, p = good()
    s.segments[3].source_ids = ["S99"]
    assert "segment 3" in failing(s, p, "claims_have_valid_sources").detail


def test_bad_fact_without_source():
    s, p = good()
    s.segments[5].claim_kind, s.segments[5].source_ids = "fact", []
    failing(s, p, "claims_have_valid_sources")


def test_bad_promise_phrases_both_languages():
    s, p = good()
    s.segments[4].narration += " This is a guaranteed return and you will become rich."
    failing(s, p, "no_promises_or_guarantees")
    s, p = good("documentary", "hi")
    s.segments[4].narration += " इससे आप रातोंरात अमीर बन जाएंगे।"
    failing(s, p, "no_promises_or_guarantees")


def test_negated_guarantee_is_allowed():
    s, p = good()
    assert checks.promises(s).passed  # fixtures say "there is no guarantee"


def test_bad_unhedged_prediction():
    s, p = good()
    i = next(i for i, g in enumerate(s.segments) if g.claim_kind == "prediction")
    s.segments[i].narration = "Revenue grows every year. Sales go up for sure. Nothing stops the growth. Profits follow."
    failing(s, p, "predictions_are_hedged")


def test_bad_hindi_in_english_and_roman_in_hindi():
    s, p = good()
    s.segments[6].narration += " यह हिंदी है"
    failing(s, p, "language_script")
    s, p = good("documentary", "hi")
    s.segments[6].narration = "यह नीति बहुत ही अच्छी है और hum ise samajhte hain kyunki yeh sach hai bilkul"
    failing(s, p, "language_script")


def test_bad_digits_in_hindi_and_symbols():
    s, p = good("documentary", "hi")
    s.segments[7].narration += " कमाई 1,25,000 करोड़ थी"
    failing(s, p, "numbers_readable_by_voice")
    s, p = good("documentary", "hi")
    s.segments[7].narration += " कमाई 5 करोड़ थी"  # plain digits are fine: the audio module speaks them
    assert checks.tts_friendly(s).passed
    s, p = good()
    s.segments[7].narration += " Profit & loss were equal."
    failing(s, p, "numbers_readable_by_voice")


def test_bad_word_count_too_short():
    s, p = good()
    s.segments = s.segments[:12]
    s.segments[-1].section = "conclusion"
    failing(s, p, "word_count_for_8_to_10_minutes")


def test_bad_repetition_and_filler():
    s, p = good()
    s.segments[10].narration = s.segments[9].narration
    failing(s, p, "no_repetition_or_filler")
    s, p = good()
    s.segments[10].narration += " In this video we will cover everything."
    failing(s, p, "no_repetition_or_filler")


def test_bad_title_and_sections_and_fields():
    s, p = good()
    s.title = "x" * 120
    failing(s, p, "title_and_description")
    s, p = good()
    s.segments = [g for g in s.segments if g.section != "risks"]
    for i, g in enumerate(s.segments):
        g.index = i
    failing(s, p, "required_sections")
    s, p = good()
    s.segments[2].visual_query = "रूपया"
    s.segments[3].claim_kind = "rumour"
    s.segments[4].card = {"type": "stat"}
    d = failing(s, p, "segment_fields_valid").detail
    assert "segment 2" in d and "segment 3" in d and "segment 4" in d


def test_bad_missing_disclaimer_and_undated_figure():
    s, p = good()
    for g in s.segments:
        g.narration = g.narration.replace("not personal financial advice", "a general overview")
    failing(s, p, "disclaimer_present")
    s, p = good()
    s.segments[8].claim_kind = "fact"
    s.segments[8].narration = "The company earned 4 million dollars in profit from its shops and the owner was very pleased."
    failing(s, p, "figures_carry_dates")


# ---------------------------------------------------------------- fit_duration

def test_fit_too_long_cuts_and_keeps_text_identical():
    s, p = good("documentary")
    before = {g.narration for g in s.segments}
    out = fit_duration(CFG, MockLLM(CFG), s, p, 660.0)
    assert len(out.segments) < len(s.segments)
    assert {g.narration for g in out.segments} <= before
    assert [g.index for g in out.segments] == list(range(len(out.segments)))
    assert out.segments[0].section == "hook" and out.segments[-1].section == "conclusion"
    assert review(CFG, MockLLM(CFG), out, p).passed


def test_fit_too_short_adds_new_segments():
    s, p = good("opportunity")
    old = [g.narration for g in s.segments]
    out = fit_duration(CFG, MockLLM(CFG), s, p, 470.0)
    new = [g.narration for g in out.segments]
    assert len(new) > len(old) and all(t in new for t in old)
    assert [g.index for g in out.segments] == list(range(len(new)))
    assert s.segments[0].index == 0 and len(s.segments) == len(old)  # input untouched
    assert review(CFG, MockLLM(CFG), out, p).passed


def test_fit_close_enough_changes_nothing():
    s, p = good()
    out = fit_duration(CFG, MockLLM(CFG), s, p, 541.0)
    assert [g.narration for g in out.segments] == [g.narration for g in s.segments]


def test_cut_keeps_disclaimer_and_protected():
    s, p = good("opportunity")
    out = _cut(copy.deepcopy(s), 600)
    assert any("not personal financial advice" in g.narration for g in out.segments)
    assert checks.disclaimer(out).passed


# ---------------------------------------------------------------- live path with a scripted fake model

class ScriptedLLM:
    """Plays the model: answers each prompt type from the fixture so the whole live pipeline can run offline."""

    can_ground = False

    def __init__(self, pack, bad_segment=None):
        self.pack = pack
        self.fixture = build_fixture(CFG, pack)
        self.bad_segment = bad_segment
        self.prompts = []
        self.revised = False

    def json(self, prompt, *, system=None, schema=None, role="text", grounded=False, temperature=0.4, **kw):
        self.prompts.append(prompt)
        segs = self.fixture.segments
        if prompt.startswith("Extract a fact sheet"):
            return [{"text": "Fact number %d about the subject, as of 2025." % i, "kind": "fact", "who": "", "source_ids": ["S%d" % (1 + i % 3)], "date": "2025"} for i in range(12)]
        if prompt.startswith("Plan a "):
            plan = []
            for sec in ("hook", "intro", "body", "lessons", "risks", "conclusion"):
                n = sum(1 for g in segs if g.section == sec)
                plan.append({"section": sec, "purpose": sec, "fact_ids": ["F1", "F2"], "claim_kind": "fact", "segments": max(1, min(4, n))})
            return plan
        if prompt.startswith("Write narration segments"):
            return [{**g.to_dict(), "section": g.section} for g in segs[:4]]
        if prompt.startswith("Write the YouTube metadata"):
            return {"title": "A Good Title", "description": "Desc.", "tags": ["a", "b"], "thumbnail_text": "Big Story"}
        if prompt.startswith("You are a strict fact-checker"):
            if self.bad_segment is not None and "Revenue tripled in one week." in prompt:
                return {"unsupported": [{"segment": self.bad_segment, "sentence": "Revenue tripled in one week.", "reason": "source says otherwise"}]}
            return {"unsupported": []}
        if prompt.startswith("You are a strict editor"):
            return {k: {"pass": True, "issues": []} for k in ("logical_flow", "usefulness", "no_filler", "predictions_distinguished")}
        if prompt.startswith("Rewrite the opening"):
            import re as _re
            n = int(_re.search(r"exactly (\d+) segments", prompt).group(1))
            return ["Short opening line %d about the subject, as of 2025." % i for i in range(n)]
        if "is too short by about" in prompt:
            return []
        if prompt.startswith("Fix a video script"):
            self.revised = True
            return {"edits": [{"segment": self.bad_segment, "action": "replace", "narration": "Revenue grew steadily, according to the 2025 report.", "claim_kind": "fact", "source_ids": ["S1"]}]}
        raise AssertionError(prompt[:60])

    def text(self, *a, **k):
        raise AssertionError("not used")


def test_live_write_script_runs_all_steps():
    pack = make_pack("documentary", "en")
    llm = ScriptedLLM(pack)
    script = write_script(LIVE_CFG, llm, pack)
    assert script.title == "A Good Title" and script.language == "en"
    assert [s.index for s in script.segments] == list(range(len(script.segments)))
    assert all(s.source_ids == [i for i in s.source_ids if pack.source(i)] for s in script.segments)
    kinds = [p.split(" ")[0] for p in llm.prompts]
    assert "Extract" in kinds and "Plan" in kinds and "Write" in kinds


def test_live_review_flags_unsupported_claim_then_revise_fixes_only_it():
    pack = make_pack("documentary", "en")
    script = build_fixture(CFG, pack)
    script.segments[6].narration = "Revenue tripled in one week. The shop was busy."
    llm = ScriptedLLM(pack, bad_segment=6)
    report = review(LIVE_CFG, llm, script, pack)
    claim = names(report)["unsupported_claims"]
    assert not claim.passed and "Revenue tripled in one week." in claim.detail and "segment 6" in claim.detail
    assert not report.passed
    fixed = revise(LIVE_CFG, llm, script, pack, report)
    assert all("Revenue tripled" not in g.narration for g in fixed.segments)
    assert [g.narration for g in fixed.segments] == [g.narration for i, g in enumerate(script.segments) if i != 6]
    assert [g.index for g in fixed.segments] == list(range(len(fixed.segments)))
    assert names(review(LIVE_CFG, llm, fixed, pack))["unsupported_claims"].passed


def test_live_review_reports_llm_failure_as_blocking():
    from wealthdocs.llm import LLMError
    pack = make_pack()
    script = build_fixture(CFG, pack)

    class Down:
        def json(self, *a, **k):
            raise LLMError("quota")
    report = review(LIVE_CFG, Down(), script, pack)
    assert not report.passed and "llm_review_completed" in [c.name for c in report.failures()]


def test_prompts_exist_and_have_no_unfilled_placeholders():
    pack = make_pack("opportunity", "hi")
    llm = ScriptedLLM(pack)
    write_script(LIVE_CFG, llm, pack)
    review(LIVE_CFG, llm, build_fixture(CFG, pack), pack)
    assert llm.prompts and all("{{" not in p for p in llm.prompts)


def test_missing_sections_are_added_to_outline_and_disclaimer_is_a_segment():
    from wealthdocs.writing.engine import _ensure_sections, _ensure_disclaimer
    beats = [{"section": "body", "purpose": "x", "fact_ids": [], "claim_kind": "fact", "segments": 3}]
    _ensure_sections(beats, "opportunity")
    assert [b["section"] for b in beats] == ["hook", "intro", "body", "lessons", "risks", "conclusion"]
    s, p = good("opportunity")
    for g in s.segments:
        g.narration = g.narration.replace("not personal financial advice", "a general overview")
    assert not checks.disclaimer(s).passed
    _ensure_disclaimer(s)
    assert checks.disclaimer(s).passed and [g.index for g in s.segments] == list(range(len(s.segments)))
    added = [g for g in s.segments if g.source_ids == [] and g.claim_kind == "lesson" and "financial advice" in g.narration]
    assert added


def test_long_hook_is_rewritten_and_revise_restores_disclaimer():
    from wealthdocs.writing.engine import _shorten_hook
    s, p = good("opportunity")
    for g in [g for g in s.segments if g.section == "hook"]:
        g.narration += " " + " ".join(["more"] * 30)
    assert not checks.sections(s).passed
    assert _shorten_hook(CFG, ScriptedLLM(p), s)
    assert checks.sections(s).passed


def test_hindi_with_latin_word_or_foreign_script_fails():
    s, p = good("documentary", "hi")
    s.segments[5].narration += " यह oversight है"
    d = failing(s, p, "language_script").detail
    assert "segment 5" in d and "oversight" in d
    s, p = good("documentary", "hi")
    s.segments[6].narration += " इंकฟอร์ต"
    assert "segment 6" in failing(s, p, "language_script").detail


def test_numbers_must_come_from_the_cited_source():
    s, p = good()
    s.segments[3].claim_kind, s.segments[3].source_ids = "fact", ["S1"]
    s.segments[3].narration = "As of 2025, according to Pub, revenue reached 5 million dollars after the start in 1990."
    assert checks.numbers_match_sources(s, p).passed  # 2025 is the source date, 5 and 1990 are in its text
    s.segments[3].narration = "As of 2025, according to Pub, revenue reached 5 million dollars after the start in 1980 and 7.5 percent growth."
    c = checks.numbers_match_sources(s, p)
    assert not c.passed and "segment 3" in c.detail and "1980" in c.detail and "7.5" in c.detail
    failing(s, p, "numbers_match_sources")


def test_revise_deletes_what_fails_deterministic_checks_and_refills():
    from wealthdocs.writing.engine import revise
    s, p = good("documentary")
    s.segments[8].narration += " This is a guaranteed return for everyone."
    s.segments[9].claim_kind, s.segments[9].source_ids = "prediction", ["S1"]
    s.segments[9].narration = "Revenue grows every year. Sales go up for sure. Nothing stops the growth. Profits follow."
    s.segments[10].narration = s.segments[11].narration  # repetition
    report = review(CFG, MockLLM(CFG), s, p)
    assert not report.passed
    out = revise(CFG, MockLLM(CFG), s, p, report)
    assert review(CFG, MockLLM(CFG), out, p).passed
    assert all("guaranteed return" not in g.narration for g in out.segments)
    assert len(out.segments) < len(s.segments)


def test_lessons_and_unsourced_segments_cannot_carry_numbers():
    s, p = good()
    i = next(i for i, g in enumerate(s.segments) if g.claim_kind == "lesson")
    s.segments[i].source_ids = []
    s.segments[i].narration = "A useful habit is to save 15 percent of every payment for 12 months in a row."
    c = checks.numbers_match_sources(s, p)
    assert not c.passed and ("segment %d" % i) in c.detail and "no source cited" in c.detail
    s.segments[i].narration = "A useful habit is to save a fixed share of every payment each month."
    assert checks.numbers_match_sources(s, p).passed
    s.segments[i].narration = "Names like CNBC-TV18 and the 17th item are not figures."
    assert checks.numbers_match_sources(s, p).passed


def test_single_source_figure_must_be_attributed():
    s, p = good()
    g = s.segments[5]
    g.claim_kind, g.source_ids = "fact", ["S1"]
    g.narration = "Revenue reached 5 million dollars in 2005 and kept rising every single year after that."
    c = checks.figures_attributed(s, p)
    assert not c.passed and "segment 5" in c.detail
    g.narration = "Revenue reached 5 million dollars in 2005, according to Pub, and kept rising every year after that."
    assert checks.figures_attributed(s, p).passed
    g.source_ids = ["S1", "S2"]
    g.narration = "Revenue reached 5 million dollars in 2005 and kept rising every single year after that."
    assert checks.figures_attributed(s, p).passed  # two sources agree: no single-source attribution needed
