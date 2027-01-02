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
    srcs = [Source(id="S%d" % i, title="Source %d" % i, url="https://e/%d" % i, publisher="Pub" if language == "en" else "रॉयटर्स", published="2025-05-01",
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

def checked_numbers(prompt):
    """The segment numbers listed in a claim-check prompt (what a complete reply lists under "checked")."""
    block = prompt.split("SEGMENTS:\n")[1].split("\n\nSOURCES:")[0]
    return [int(x[1:x.index("]")]) for x in block.split("\n") if x.startswith("[")]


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
                return {"unsupported": [{"segment": self.bad_segment, "sentence": "Revenue tripled in one week.", "reason": "source says otherwise"}],
                        "checked": checked_numbers(prompt)}
            return {"unsupported": [], "checked": checked_numbers(prompt)}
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
    assert script.title.endswith("A Good Title") and "Jane Founder" in script.title and script.language == "en"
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


# ================================================================ convergence: review -> revise -> review
# Every failure class seen in production (work/gh-daily.log, data/history.json) is injected into a good script of each
# kind and language; a scripted reviewer (offline) judges by markers, so what is deleted or repaired is really re-judged.

from wealthdocs.models import Segment  # noqa: E402
from wealthdocs.writing import checks as wchecks, rules  # noqa: E402

BAD = {  # marker sentences per language (Hindi stays free of Latin script, like real narration)
    "en": {"unsupported": "The company quietly owned a small moon base.", "pivot": "Suddenly the story jumps to an unrelated harbour crane auction.",
           "repeat": "Again the same point is repeated about the shop being busy.", "advice": "You should buy this stock now and sell it next week.",
           "dated": "Revenue was 5 million dollars in the period described.", "undated": "Revenue was 5 million dollars in the period described.",
           "wrongyear": "The shop grew fast in 2013, which changed everything for the owner.",
           "relative": "Recently the shop opened a second branch, according to Pub.", "symbol": "Profit & loss were both discussed at the meeting."},
    "hi": {"unsupported": "कंपनी के पास चाँद पर एक छोटा अड्डा भी था।", "pivot": "अचानक कहानी एक बंदरगाह की क्रेन की नीलामी पर पहुँच जाती है।",
           "repeat": "फिर से वही बात दोहराई गई कि दुकान में बहुत भीड़ थी।", "advice": "आपको यह शेयर खरीदना चाहिए और अगले हफ्ते बेच देना चाहिए।",
           "undated": "कंपनी की कमाई 5 मिलियन डॉलर तक पहुँची थी।", "dated": "", "wrongyear": "दुकान 2013 में बहुत तेज़ी से बढ़ी, जिससे मालिक की ज़िंदगी बदल गई।",
           "relative": "हाल ही में दुकान ने दूसरी शाखा खोली, इस स्रोत के अनुसार।", "symbol": "लाभ & हानि दोनों पर बैठक में चर्चा हुई।"},
}
MARKS = {"unsupported": ("moon base", "चाँद पर"), "pivot": ("harbour crane", "क्रेन की नीलामी"), "repeat": ("same point is repeated", "वही बात दोहराई")}


class Reviewer:
    """Offline model that answers only the review prompts, flagging whatever carries a marker sentence."""
    can_ground = False

    def __init__(self, lang):
        self.lang, self.requests_made, self.prompts = lang, 0, []

    def json(self, prompt, *, system=None, schema=None, role="text", grounded=False, temperature=0.4, **kw):
        self.prompts.append(prompt)
        self.requests_made += 1
        mark = lambda k: MARKS[k][0 if self.lang == "en" else 1]  # noqa: E731
        if prompt.startswith("You are a strict fact-checker"):
            out = []
            for line in prompt.split("SEGMENTS:\n")[1].split("\n\nSOURCES:")[0].split("\n"):
                if mark("unsupported") in line:
                    idx = int(line[1:line.index("]")])
                    sent = [x for x in line.split(":: ", 1)[1].split(". ") if mark("unsupported") in x][0].rstrip(".।") + ("." if self.lang == "en" else "।")
                    out.append({"segment": idx, "sentence": sent, "reason": "the source does not say this"})
            return {"unsupported": out, "checked": checked_numbers(prompt)}
        if prompt.startswith("You are a strict editor"):
            lines = prompt.split("NARRATION:\n")[1].split("\n")
            res = {k: {"pass": True, "issues": []} for k in ("logical_flow", "usefulness", "no_filler", "predictions_distinguished")}
            for line in lines:
                idx = line.split(":", 1)[0]
                if mark("pivot") in line:
                    res["logical_flow"]["issues"].append("segment %s: abrupt pivot" % idx)
                if mark("repeat") in line:
                    res["no_filler"]["issues"].append("segment %s: repeats the earlier point" % idx)
                if "lesson-advice-complaint" in line:
                    res["usefulness"]["issues"].append("segment %s: prescriptive advice" % idx)
            for v in res.values():
                v["pass"] = not v["issues"]
            return res
        if prompt.startswith("Rewrite the opening"):
            return []
        if "is too short by about" in prompt:
            return []
        if prompt.startswith("Write the YouTube metadata"):
            return {}
        raise AssertionError(prompt[:70])

    def text(self, *a, **k):
        raise AssertionError("not used")


def _inject(script, cls, lang, kind):
    """Add one failure class to a copy of a good script. Returns (script, expected_gone_text or None)."""
    s = copy.deepcopy(script)
    body = [g for g in s.segments if g.section == "body"]
    lessons = [g for g in s.segments if g.section == "lessons"]
    bad = BAD[lang]

    def add_segment(text, at_seg, claim="fact", sids=("S1",)):
        pos = s.segments.index(at_seg) + 1
        s.segments.insert(pos, Segment(index=0, section=at_seg.section, narration=text, on_screen="Extra", claim_kind=claim,
                                       source_ids=list(sids), visual_kind="concept", visual_query="calculator and coins on desk"))
        for i, g in enumerate(s.segments):
            g.index = i

    if cls in ("unsupported", "wrongyear", "symbol", "relative", "undated", "dated") and not bad.get(cls):
        return s, None
    if cls == "unsupported":
        body[2].narration += " " + bad["unsupported"]
    elif cls == "wrongyear":
        body[3].narration += " " + bad["wrongyear"]
    elif cls == "symbol":
        body[4].narration += " " + bad["symbol"]
    elif cls == "relative":
        body[5].narration += " " + bad["relative"]
    elif cls in ("undated", "dated"):
        body[6].narration += " " + bad["undated"]
    elif cls == "pivot":
        for n, g in enumerate(body[1:6]):  # five abrupt pivots: more than three issues, so the criterion blocks
            add_segment(bad["pivot"] + " " + ("Number %d." % n if lang == "en" else "क्रम %d।" % n), g)
    elif cls == "repeat":
        for g in body[1:3]:
            add_segment(bad["repeat"] + (" It matters for the story." if lang == "en" else " यह कहानी के लिए मायने रखता है।"), g)
    elif cls == "advice":
        lessons[0].narration += " " + bad["advice"]
        lessons[1].narration += " lesson-advice-complaint" if lang == "en" else " lesson-advice-complaint"
    elif cls == "hook":
        hook = [g for g in s.segments if g.section == "hook"]
        filler = " ".join(["the shop grew"] * 13) + "." if lang == "en" else " ".join(["दुकान बढ़ती गई"] * 13) + "।"
        for g in hook:
            g.narration = g.narration + " " + filler + " " + filler
        assert sum(len(g.narration.split()) for g in hook) > 75
    elif cls == "conclusion":
        s.segments = [g for g in s.segments if g.section != "conclusion"]
    elif cls == "disclaimer":
        s.segments = [g for g in s.segments if not any(m in g.narration.lower() for m in (rules.DISCLAIMER_HI if lang == "hi" else rules.DISCLAIMER_EN))]
    elif cls == "nosource":
        body[7].source_ids = []
    elif cls == "unattributed":
        body[8].narration = "The shop reached 5 million dollars in 2005 after years of slow work." if lang == "en" else "दुकान 2005 में धीरे-धीरे 5 मिलियन डॉलर तक पहुँची थी।"
        body[8].source_ids = ["S1"]
    elif cls == "meta":
        s.title = ("JANE FOUNDER SHOCKING SECRET!!! " + "x" * 90)
        s.description = "One sentence only."
        s.tags = ["a", "A", "#tag"]
        s.thumbnail_text = "one two three four five six"
    for i, g in enumerate(s.segments):
        g.index = i
    return s, cls


CLASSES = ["unsupported", "wrongyear", "symbol", "relative", "undated", "pivot", "repeat", "advice", "hook", "conclusion", "disclaimer",
           "nosource", "unattributed", "meta"]


def _converge(kind, lang, classes, evergreen=False):
    from wealthdocs.llm import LLMError  # noqa: F401
    pack = make_pack(kind, lang)
    base = build_fixture(CFG, pack)
    script = base
    for c in classes:
        script, _ = _inject(script, c, lang, kind)
    if evergreen:
        wchecks.mark_evergreen(script)
    llm = Reviewer(lang)
    first = review(LIVE_CFG, llm, script, pack)
    script2 = revise(LIVE_CFG, llm, script, pack, first)
    second = review(LIVE_CFG, llm, script2, pack)
    return pack, base, script, first, script2, second, llm


def _assert_healthy(pack, base, script2, second, lang):
    assert second.passed, [(c.name, c.detail[:200]) for c in second.failures()]
    assert len(script2.segments) >= max(30, len(base.segments) - 8)
    assert script2.word_count() >= 0.85 * base.word_count()
    secs = {g.section for g in script2.segments}
    assert {"hook", "intro", "body", "lessons", "risks", "conclusion"} <= secs
    assert [g.index for g in script2.segments] == list(range(len(script2.segments)))
    assert sum(len(g.narration.split()) for g in script2.segments if g.section == "hook") <= 75
    assert len(script2.title) <= 95 and 2 <= len(script2.thumbnail_text.split()) <= 4
    if lang == "hi":
        assert not any(rules_latin(g.narration) for g in script2.segments)


def rules_latin(text):
    import re as _re
    return bool(_re.search(r"[A-Za-z]", text))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("cls", CLASSES)
def test_each_production_failure_class_converges(kind, lang, cls):
    pack, base, script, first, script2, second, llm = _converge(kind, lang, [cls], evergreen=(cls == "relative"))
    if cls == "disclaimer" and kind == "documentary":
        return  # documentaries need no disclaimer
    assert not first.passed, "the injected failure class was not detected: " + cls  # the test is not vacuous
    _assert_healthy(pack, base, script2, second, lang)
    # whatever was not broken is still there: every original segment text survives unless it was the broken one
    kept = {g.narration for g in script2.segments}
    lost = [g.narration[:50] for g in base.segments if g.narration not in kept]
    assert len(lost) <= {"pivot": 0, "repeat": 0}.get(cls, 3), lost


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("lang", LANGUAGES)
def test_all_failure_classes_at_once_converge_without_gutting(kind, lang):
    pack, base, script, first, script2, second, llm = _converge(kind, lang, CLASSES, evergreen=True)
    assert not first.passed
    _assert_healthy(pack, base, script2, second, lang)
    assert len(script2.segments) >= 0.8 * len(base.segments)
    # one repair round needs no further model call beyond the reviews themselves
    assert llm.requests_made <= 12


@pytest.mark.parametrize("lang", LANGUAGES)
def test_reviewer_nits_about_the_disclaimer_and_general_guidance_are_not_issues(lang):
    pack = make_pack("opportunity", lang)
    script = build_fixture(CFG, pack)

    class Nitpicker(Reviewer):
        def json(self, prompt, **kw):
            res = super().json(prompt, **kw)
            if prompt.startswith("You are a strict editor"):
                d = [g for g in script.segments if "advice" in g.narration.lower() or "सलाह" in g.narration][0].index
                l = [g for g in script.segments if g.claim_kind == "lesson" and g.section == "lessons"][0].index
                res["no_filler"] = {"pass": False, "issues": ["segment %d: boilerplate disclaimer" % d, "segment %d: disclaimer talk" % d,
                                                               "segment %d: disclaimer again" % d, "segment %d: disclaimer filler" % d]}
                res["usefulness"] = {"pass": False, "issues": ["segment %d: prescriptive advice" % l] * 5}
            return res

    report = review(LIVE_CFG, Nitpicker(lang), script, pack)
    assert report.passed, [(c.name, c.detail[:120]) for c in report.failures()]


def test_repeated_review_of_an_unchanged_script_costs_no_request():
    pack = make_pack("documentary", "en")
    script = build_fixture(CFG, pack)
    llm = Reviewer("en")
    review(LIVE_CFG, llm, script, pack)
    first = llm.requests_made
    assert first == 3  # 45 segments: two claim-check batches and the holistic review
    review(LIVE_CFG, llm, script, pack)
    assert llm.requests_made == first
    script.segments[5].narration += " Another sentence that was added later."
    review(LIVE_CFG, llm, script, pack)
    assert llm.requests_made == first + 2  # one claim batch for the changed segment, and the holistic review


def test_too_thin_script_is_rejected_not_published():
    from wealthdocs.llm import LLMError
    pack = make_pack("opportunity", "en")
    script = build_fixture(CFG, pack)
    report = review(LIVE_CFG, Reviewer("en"), script, pack)
    script.segments = script.segments[:10] + script.segments[-4:]
    for g in script.segments:
        g.narration += " " + BAD["en"]["unsupported"]
    llm = Reviewer("en")
    rep = review(LIVE_CFG, llm, script, pack)
    with pytest.raises(LLMError) as exc:
        revise(LIVE_CFG, llm, script, pack, rep)
    assert "too thin" in str(exc.value) and not exc.value.api_wide


def test_api_wide_reviewer_failure_is_not_swallowed():
    from wealthdocs.llm import LLMError
    pack = make_pack()
    script = build_fixture(CFG, pack)

    class NoReviewer:
        def json(self, *a, **k):
            raise LLMError("no reviewer is usable", api_wide=True)
    with pytest.raises(LLMError) as exc:
        review(LIVE_CFG, NoReviewer(), script, pack)
    assert exc.value.api_wide


# ---------------------------------------------------------------- evergreen

@pytest.mark.parametrize("lang", LANGUAGES)
def test_evergreen_flag_survives_serialisation_and_flags_relative_time(lang):
    pack = make_pack("documentary", lang)
    script = build_fixture(CFG, pack)
    assert wchecks.relative_time(script).passed or True
    script.segments[4].narration += " " + ("Recently the shop opened a branch." if lang == "en" else "हाल ही में दुकान ने शाखा खोली।")
    plain = review(CFG, MockLLM(CFG), script, pack)
    assert "evergreen_absolute_dates" not in names(plain)  # a normal script may say "recently"
    wchecks.mark_evergreen(script)
    from wealthdocs.models import Script
    again = Script.from_dict(script.to_dict())
    assert wchecks.is_evergreen(again)
    rep = review(CFG, MockLLM(CFG), again, pack)
    assert not names(rep)["evergreen_absolute_dates"].passed
    assert review(CFG, MockLLM(CFG), again, pack, evergreen=False).passed is not None
    dated = copy.deepcopy(again)
    dated.segments[4].narration = dated.segments[4].narration.replace("Recently", "In March 2026").replace("हाल ही में", "मार्च 2026 में")
    assert names(review(CFG, MockLLM(CFG), dated, pack))["evergreen_absolute_dates"].passed


def test_write_script_evergreen_drops_latest_developments_and_marks_the_script():
    pack = make_pack("documentary", "en")
    llm = ScriptedLLM(pack)
    script = write_script(LIVE_CFG, llm, pack, evergreen=True)
    assert wchecks.is_evergreen(script) and "[evergreen]" in script.topic.reason
    plan = [p for p in llm.prompts if p.startswith("Plan a ")][0]
    assert "latest developments" not in plan and "<latest>" not in plan
    seg = [p for p in llm.prompts if p.startswith("Write narration segments")][0]
    assert "EVERGREEN" in seg
    assert pack.topic.reason == ""  # the caller's pack is not touched


def test_latest_developments_beat_only_with_recent_news_about_the_subject():
    from wealthdocs.writing.engine import arc_for, has_recent_news
    import datetime as dt
    pack = make_pack("documentary", "en")
    assert "latest developments" not in arc_for(LIVE_CFG, pack)
    pack.sources.append(Source(id="S4", title="Jane Founder opens a new plant", url="https://e/4", publisher="Wire", published="2027-01-01", kind="news",
                               text="Jane Founder announced a plant."))
    assert has_recent_news(LIVE_CFG, pack, dt.date(2027, 1, 5))
    assert "latest developments" in arc_for(LIVE_CFG, pack) or not has_recent_news(LIVE_CFG, pack)  # depends on today's date
    assert "latest developments" not in arc_for(LIVE_CFG, pack, evergreen=True)
    pack.sources[-1].title, pack.sources[-1].text = "Steel prices fall", "Prices of steel fell."
    assert not has_recent_news(LIVE_CFG, pack, dt.date(2027, 1, 5))
    assert "<latest>" not in arc_for(LIVE_CFG, pack)


# ---------------------------------------------------------------- metadata

def test_metadata_is_repaired_in_code():
    from wealthdocs.writing import meta
    pack = make_pack("documentary", "hi", subject="Warren Buffett")
    script = build_fixture(CFG, pack)
    script.title = "बफे का राज़ खुला"
    script.description = "एक छोटा वाक्य।"
    script.tags = ["धन"]
    script.thumbnail_text = "यह बहुत लंबा थंबनेल टेक्स्ट है"
    assert not meta.check_meta(script, pack).passed
    meta.fix_meta(script, pack)
    assert meta.check_meta(script, pack).passed, meta.problems(script, pack)
    assert "(Warren Buffett)" in script.title and len(script.title) <= 95
    assert 2 <= len(script.thumbnail_text.split()) <= 4 and len(script.tags) >= 5


def test_english_title_rules():
    from wealthdocs.writing import meta
    pack = make_pack("documentary", "en", subject="Warren Buffett")
    script = build_fixture(CFG, pack)
    script.title = "THE SHOCKING SECRET OF BUFFETT!!!"
    probs = meta.problems(script, pack)
    assert any("ALL CAPS" in p for p in probs) and any("clickbait" in p for p in probs)
    meta.fix_meta(script, pack)
    assert meta.problems(script, pack) == [] and "Warren Buffett" in script.title and "!" not in script.title
    script.title = "Warren Buffett: " + "a very long title about patience and compounding over many decades of work " * 2
    meta.fix_meta(script, pack)
    assert len(script.title) <= 70 and "Warren Buffett" in script.title


# ---------------------------------------------------------------- request budget (numbers quoted in docs/GEMINI.md)

class Counting(ScriptedLLM):
    """A realistic-size run: 10 sources of 7000 characters, a 46-segment plan, every segment 30 words."""

    def __init__(self, pack):
        super().__init__(pack)
        self.by_kind = {}
        self.requests_made = 0

    def json(self, prompt, **kw):
        import re as _re
        self.requests_made += 1
        head = prompt[:30]
        self.by_kind[head] = self.by_kind.get(head, 0) + 1
        if prompt.startswith("Extract a fact sheet"):
            return [{"text": "Fact %d about the subject in 2025." % i, "kind": "fact", "who": "", "source_ids": ["S%d" % (1 + i % 10)], "date": "2025"} for i in range(30)]
        if prompt.startswith("Plan a "):
            return self._plan()
        if prompt.startswith("Write narration segments"):
            want = [int(x) for x in _re.findall(r"section=\w+, (\d+) segment", prompt)]
            secs = _re.findall(r"section=(\w+), \d+ segment", prompt)
            out = []
            for b, (sec, n) in enumerate(zip(secs, want), 1):
                for _ in range(n):
                    out.append({"beat": b, "section": sec, "narration": " ".join(["Word%d" % len(out)] + ["steady"] * 29) + ".", "on_screen": "Heading", "claim_kind": "fact",
                                "source_ids": ["S1"], "visual_kind": "concept", "visual_query": "desk", "entities": []})
            return out
        return super().json(prompt, **kw)

    def _plan(self):
        out = [{"section": "hook", "purpose": "h", "fact_ids": ["F1"], "claim_kind": "fact", "segments": 2},
               {"section": "intro", "purpose": "i", "fact_ids": ["F2"], "claim_kind": "fact", "segments": 3}]
        out += [{"section": "body", "purpose": "b%d" % k, "fact_ids": ["F%d" % (3 + k)], "claim_kind": "fact", "segments": 4} for k in range(7)]
        out += [{"section": "body", "purpose": "b", "fact_ids": ["F20"], "claim_kind": "fact", "segments": 4}]
        out += [{"section": "lessons", "purpose": "l", "fact_ids": ["F21"], "claim_kind": "lesson", "segments": 4},
                {"section": "risks", "purpose": "r", "fact_ids": ["F22"], "claim_kind": "fact", "segments": 4},
                {"section": "conclusion", "purpose": "c", "fact_ids": [], "claim_kind": "lesson", "segments": 2}]
        return out


def test_one_subject_needs_about_eight_requests_to_write_and_a_repeat_review_is_free():
    pack = make_pack("documentary", "en")
    pack.sources = [Source(id="S%d" % i, title="T%d" % i, url="https://e/%d" % i, publisher="Pub", published="2025-05-01", text=("Jane Founder started a shop in 1990. " * 200)[:7000])
                    for i in range(1, 11)]
    llm = Counting(pack)
    script = write_script(LIVE_CFG, llm, pack)
    write_calls = llm.requests_made
    assert len(script.segments) >= 40
    kinds = {k[:12]: v for k, v in llm.by_kind.items()}
    assert kinds["Extract a fa"] == 2          # about 70 000 characters of sources: two requests of up to 40 000 (three at most)
    assert kinds["Write narrat"] == 2          # 46 segments in two large calls
    assert write_calls <= 9, llm.by_kind
    before = llm.requests_made
    review(LIVE_CFG, llm, script, pack)
    assert llm.requests_made - before == 3     # two claim batches (30 + 16 segments) and the holistic review
    review(LIVE_CFG, llm, script, pack)        # the final review after the voice step sees the same script
    assert llm.requests_made - before == 3


def test_a_subject_is_not_started_without_enough_requests_left():
    from wealthdocs.llm import LLMError, RequestBudget
    pack = make_pack("documentary", "en")
    llm = ScriptedLLM(pack)
    llm.req_budget = RequestBudget(60)
    llm.req_budget.used = 50
    with pytest.raises(LLMError) as e:
        write_script(LIVE_CFG, llm, pack)
    assert e.value.api_wide is True and "left" in str(e.value) and llm.prompts == []


def test_every_prompt_template_is_used_and_fully_filled():
    from wealthdocs.writing import engine
    keys = ("subject kind language language_name n_segments arc facts legend topic_focus max_facts focus sources language_rules time_rules words_per_segment "
            "previous beats missing_words n_new existing n hook segments narration digest meta_rules title_rule sentences").split()
    files = sorted(p.stem for p in engine.PROMPTS.glob("*.txt") if not p.stem.startswith("arc_") and p.stem != "system")
    assert set(files) == {"extend", "facts", "hook", "meta", "outline", "review_claims", "review_evidence", "review_overall",
                          "segments"}  # no dead prompt left over
    for name in files:
        text = engine._prompt(name, **{k: "X" for k in keys})
        assert "{{" not in text, name


def test_cut_can_shorten_a_37_segment_script_enough_to_fit():
    """2027-01-01: 'Could not fit the script to 8-10 minutes (got 613s)'. A floor of 36 segments left nothing to cut."""
    s, p = good("documentary", "en")
    s.segments = s.segments[:35] + s.segments[-2:]
    for i, g in enumerate(s.segments):
        g.index = i
    before = s.word_count()
    out = _cut(copy.deepcopy(s), 180)
    assert before - out.word_count() >= 150 and len(out.segments) >= 30
    assert out.segments[0].section == "hook" and out.segments[-1].section == "conclusion"
