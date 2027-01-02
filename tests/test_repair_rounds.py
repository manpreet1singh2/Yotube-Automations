"""A script that fails its review is repaired and reviewed again in rounds (pipeline._settle). The second repair is strict: whole
segments go. Lines and metadata written by code are not sent to the AI claim check, and a failed final review after the voice
step gets one repair. Offline: a scripted reviewer judges by marker sentences, so what is repaired is really judged again."""
from __future__ import annotations

import copy

import pytest

from test_writing import BAD, CFG, LIVE_CFG, Reviewer, checked_numbers, make_pack, names
from wealthdocs import pipeline
from wealthdocs.config import Config
from wealthdocs.models import AudioClip, Segment
from wealthdocs.writing import engine, meta, review, revise, rules
from wealthdocs.writing.fixtures import build_fixture


def _twice_bad(lang="en", kind="documentary", at=8):
    """One body segment with TWO unsupported sentences. The scripted reviewer names one per reply, like a real reviewer that
    finds something new every time it is asked about a changed text."""
    pack = make_pack(kind, lang)
    script = build_fixture(CFG, pack)
    first = BAD[lang]["unsupported"]
    second = "Later the owner also bought a hotel beside that moon base." if lang == "en" else "बाद में मालिक ने चाँद पर एक होटल भी खरीद लिया।"
    script.segments[at].narration += " " + first + " " + second
    return pack, script


class OneAtATime(Reviewer):
    """Fact-checker that names only the FIRST marked sentence of a segment in each reply."""

    def json(self, prompt, **kw):
        mark = "moon base" if self.lang == "en" else "चाँद पर"
        if not prompt.startswith("You are a strict fact-checker"):
            return super().json(prompt, **kw)
        self.requests_made += 1
        self.prompts.append(prompt)
        out = []
        for line in prompt.split("SEGMENTS:\n")[1].split("\n\nSOURCES:")[0].split("\n"):
            if mark in line:
                sent = next(x for x in rules.sentences(line.split(":: ", 1)[1]) if mark in x)
                out.append({"segment": int(line[1:line.index("]")]), "sentence": sent, "reason": "the source does not say this"})
        return {"unsupported": out, "checked": checked_numbers(prompt)}


def _text(script):
    return " ".join(g.narration for g in script.segments)


def _cfg(**writing):
    data = copy.deepcopy(LIVE_CFG.data)
    data.setdefault("writing", {}).update(writing)
    return Config(data, root=LIVE_CFG.root)


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_a_reviewer_that_finds_something_new_each_time_still_converges(lang):
    mark = "moon base" if lang == "en" else "चाँद पर"
    pack, script = _twice_bad(lang)
    llm = OneAtATime(lang)
    first = review(LIVE_CFG, llm, script, pack)
    assert not first.passed
    # The repair cuts the named sentence, has the rest of the segment judged at once, and drops the segment when the reviewer
    # objects again: the review that follows finds nothing new to reject, and asks about no segment a second time.
    once = revise(LIVE_CFG, llm, script, pack, first)
    asked = len([p for p in llm.prompts if p.startswith("You are a strict fact-checker")])
    assert mark not in _text(once) and review(LIVE_CFG, llm, once, pack).passed
    assert len([p for p in llm.prompts if p.startswith("You are a strict fact-checker")]) == asked
    llm = OneAtATime(lang)
    fixed, rep = pipeline._settle(LIVE_CFG, llm, script, pack, lambda s: review(LIVE_CFG, llm, s, pack))
    assert rep.passed, [(c.name, c.detail[:150]) for c in rep.failures()]
    assert mark not in _text(fixed)
    assert len(fixed.segments) >= len(script.segments) - 1  # only the segment the reviewer kept objecting to is gone
    assert [g.index for g in fixed.segments] == list(range(len(fixed.segments)))


def test_the_number_of_repairs_is_a_setting():
    pack, script = _vague_script()  # needs the strict repair, which is the second one
    llm = Vague("en")
    cfg = _cfg(max_revisions=1)
    fixed, rep = pipeline._settle(cfg, llm, script, pack, lambda s: review(cfg, llm, s, pack))
    assert not rep.passed and [c.name for c in rep.failures()] == ["llm_usefulness"]
    llm = Vague("en")
    cfg = _cfg(max_revisions=2)
    fixed, rep = pipeline._settle(cfg, llm, script, pack, lambda s: review(cfg, llm, s, pack))
    assert rep.passed


def test_a_missing_intro_is_restored_from_the_first_body_segment():
    pack = make_pack()
    script = build_fixture(CFG, pack)
    first_body = next(g for g in script.segments if g.section == "body")
    script.segments = [g for g in script.segments if g.section != "intro"]
    engine._ensure_structure(script)
    assert first_body.section == "intro" and [g.section for g in script.segments].count("intro") == 1
    assert [g.index for g in script.segments] == list(range(len(script.segments)))
    from wealthdocs.writing import checks
    assert checks.sections(script).passed


def test_a_later_round_costs_few_requests():
    pack, script = _twice_bad()
    llm = OneAtATime("en")
    pipeline._settle(LIVE_CFG, llm, script, pack, lambda s: review(LIVE_CFG, llm, s, pack))
    # first review 3; each repair round: at most one "too short" question, one claim batch and one overall review
    assert llm.requests_made <= 3 + 3 + 3, llm.requests_made


def test_a_reviewer_that_cannot_answer_ends_the_loop_without_passing():
    pack = make_pack()
    script = build_fixture(CFG, pack)

    class Mute(Reviewer):
        def json(self, prompt, **kw):
            if prompt.startswith("You are a strict fact-checker"):
                self.requests_made += 1
                return {}
            return super().json(prompt, **kw)

    llm = Mute("en")
    repairs = []
    fixed, rep = pipeline._settle(LIVE_CFG, llm, script, pack, lambda s: review(LIVE_CFG, llm, s, pack),
                                  before_repair=lambda: repairs.append(1))
    assert not rep.passed and "llm_review_completed" in [c.name for c in rep.failures()]
    assert len(repairs) == 2  # the plain repair (then one more try of the reviewer) and the strict one, which changes nothing
    assert _text(fixed) == _text(script)


def test_strict_repair_removes_the_whole_segment_and_keeps_the_hook():
    pack, script = _twice_bad(at=8)
    hook = next(g for g in script.segments if g.section == "hook")
    for g in [x for x in script.segments if x.section == "hook" and x is not hook]:
        script.segments.remove(g)
    for i, g in enumerate(script.segments):
        g.index = i
    hook.narration += " " + BAD["en"]["unsupported"]
    llm = Reviewer("en")
    rep = review(LIVE_CFG, llm, script, pack)
    fixed = revise(LIVE_CFG, llm, script, pack, rep, strict=True)
    assert "moon base" not in _text(fixed)
    new_hook = [g for g in fixed.segments if g.section == "hook"]
    assert len(new_hook) == 1 and new_hook[0].narration in engine.NEUTRAL["hook"]["en"]  # the only hook is replaced, never deleted
    assert new_hook[0].source_ids == [] and new_hook[0].claim_kind == "lesson"


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_lines_written_by_code_are_not_sent_to_the_claim_check(lang):
    pack = make_pack("opportunity", lang)
    script = build_fixture(CFG, pack)
    hook = next(g for g in script.segments if g.section == "hook")
    line = engine.NEUTRAL["hook"][lang][0]
    hook.narration, hook.claim_kind, hook.source_ids = line, "lesson", []
    llm = Reviewer(lang)
    review(LIVE_CFG, llm, script, pack)
    asked = "\n".join(p for p in llm.prompts if p.startswith("You are a strict fact-checker"))
    assert asked and line not in asked
    assert engine._is_code_line(hook, lang)
    body = next(g for g in script.segments if g.section == "body")
    assert not engine._is_code_line(body, lang)
    hook.narration = line + (" It made 5 million dollars." if lang == "en" else " इसने बहुत पैसा कमाया।")  # one more sentence: judged in full
    assert not engine._is_code_line(hook, lang)
    llm = Reviewer(lang)
    review(LIVE_CFG, llm, script, pack)
    assert line in "\n".join(p for p in llm.prompts if p.startswith("You are a strict fact-checker"))
    # the same words in another section are ordinary narration
    assert not engine._is_code_line(Segment(index=0, section="body", narration=line, on_screen="x", claim_kind="lesson"), lang)


@pytest.mark.parametrize("kind", ["documentary", "opportunity"])
@pytest.mark.parametrize("lang", ["en", "hi"])
def test_claim_free_metadata_written_by_code_is_not_sent_to_the_claim_check(kind, lang):
    pack = make_pack(kind, lang)
    script = build_fixture(CFG, pack)
    assert not meta.is_fallback(script, pack)  # the fixture's own title is ordinary metadata
    meta.fallback_meta(script)
    meta.fix_meta(script, pack)
    assert meta.is_fallback(script, pack)
    llm = Reviewer(lang)
    rep = review(LIVE_CFG, llm, script, pack)
    assert not any(":: TITLE:" in p for p in llm.prompts)
    assert names(rep)["metadata_claims"].passed and "written by code" in names(rep)["metadata_claims"].detail
    changed = copy.deepcopy(script)
    changed.title = changed.title + " 2030"
    assert not meta.is_fallback(changed, pack)
    other = copy.deepcopy(script)
    other.description = other.description.replace(".", "!", 1).replace("।", "!", 1)
    assert not meta.is_fallback(other, pack)
    llm = Reviewer(lang)
    review(LIVE_CFG, llm, changed, pack)
    assert any(":: TITLE:" in p for p in llm.prompts)  # one changed character: judged in full again


def test_is_fallback_does_not_change_the_script():
    pack = make_pack("opportunity", "en")
    script = build_fixture(CFG, pack)
    before = script.to_dict()
    meta.is_fallback(script, pack)
    assert script.to_dict() == before
    script.title = script.description = ""
    assert not meta.is_fallback(script, pack)


class MetaHater(Reviewer):
    """Calls every title and description it is shown unsupported, and writes new ones when asked."""

    def json(self, prompt, **kw):
        if prompt.startswith("You are a strict fact-checker") and ":: TITLE:" in prompt:
            self.requests_made += 1
            self.prompts.append(prompt)
            block = prompt.split("SEGMENTS:\n")[1].split("\n\nSOURCES:")[0]
            line = next(x for x in block.split("\n") if ":: TITLE:" in x)
            idx = int(line[1:line.index("]")])
            return {"unsupported": [{"segment": idx, "sentence": line.split(":: ", 1)[1], "reason": "the sources do not say this"}],
                    "checked": checked_numbers(prompt)}
        if prompt.startswith("Write the YouTube metadata"):
            self.requests_made += 1
            self.prompts.append(prompt)
            return {"title": "Jane Founder and the shop that kept growing", "tags": ["shop", "founder", "business", "growth", "story"],
                    "description": "The first line tells how the shop began. The second line tells how the shop grew over time.",
                    "thumbnail_text": "Jane Founder"}
        return super().json(prompt, **kw)


def test_metadata_that_fails_again_becomes_the_claim_free_one_without_asking():
    pack = make_pack("documentary", "en")
    script = build_fixture(CFG, pack)
    llm = MetaHater("en")
    rep = review(LIVE_CFG, llm, script, pack)
    assert not names(rep)["metadata_claims"].passed
    asked = len(llm.prompts)
    fixed = revise(LIVE_CFG, llm, script, pack, rep, strict=True)
    assert meta.is_fallback(fixed, pack)
    assert not any(p.startswith("Write the YouTube metadata") for p in llm.prompts[asked:])
    assert review(LIVE_CFG, llm, fixed, pack).passed
    # the plain repair asks the model once, has the answer checked, and falls back as well when it is flagged again
    llm = MetaHater("en")
    rep = review(LIVE_CFG, llm, script, pack)
    plain = revise(LIVE_CFG, llm, script, pack, rep)
    assert any(p.startswith("Write the YouTube metadata") for p in llm.prompts) and meta.is_fallback(plain, pack)


class Vague(Reviewer):
    """Overall reviewer that calls every segment carrying the marker word too vague to be useful."""

    def json(self, prompt, **kw):
        res = super().json(prompt, **kw)
        if prompt.startswith("You are a strict editor"):
            issues = ["segment %s: vague, nothing concrete to learn" % line.split(":", 1)[0]
                      for line in prompt.split("NARRATION:\n")[1].split("\n") if "Vaguemark" in line]
            res["usefulness"] = {"pass": not issues, "issues": issues}
        return res


def _vague_script(kind="documentary"):
    pack = make_pack(kind, "en")
    script = build_fixture(CFG, pack)
    lessons = [g for g in script.segments if g.section == "lessons"]
    risks = [g for g in script.segments if g.section == "risks"]
    body = [g for g in script.segments if g.section == "body"]
    chosen = lessons[:2] + risks[:1] + body[3:5]
    assert len(chosen) == 5 and len(risks) >= 2 and len(lessons) >= 3
    for g in chosen:
        g.narration += " Vaguemark thinking matters here."
    return pack, script


def test_plain_repair_keeps_segments_called_vague_but_the_strict_one_removes_them():
    pack, script = _vague_script()
    llm = Vague("en")
    first = review(LIVE_CFG, llm, script, pack)
    assert not first.passed and [c.name for c in first.failures()] == ["llm_usefulness"]
    plain = revise(LIVE_CFG, llm, script, pack, first)
    assert "Vaguemark" in _text(plain)
    strict = revise(LIVE_CFG, llm, script, pack, first, strict=True)
    assert "Vaguemark" not in _text(strict)
    assert {"hook", "intro", "body", "lessons", "risks", "conclusion"} <= {g.section for g in strict.segments}
    assert review(LIVE_CFG, llm, strict, pack).passed


def test_settle_reaches_the_strict_repair_when_the_plain_one_changes_nothing():
    pack, script = _vague_script()
    llm = Vague("en")
    fixed, rep = pipeline._settle(LIVE_CFG, llm, script, pack, lambda s: review(LIVE_CFG, llm, s, pack))
    assert rep.passed and "Vaguemark" not in _text(fixed)


def test_strict_repair_never_removes_the_last_segment_of_a_section_or_the_last_three_steps():
    pack = make_pack("opportunity", "en")
    script = build_fixture(CFG, pack)
    for g in script.segments:
        if g.section in ("lessons", "risks"):
            g.narration += " Vaguemark thinking matters here."
    llm = Vague("en")
    first = review(LIVE_CFG, llm, script, pack)
    assert not first.passed
    strict = revise(LIVE_CFG, llm, script, pack, first, strict=True)
    steps = [g for g in strict.segments if g.section == "lessons" and g.claim_kind == "lesson"]
    assert len(steps) >= 3 and any(g.section == "risks" for g in strict.segments)
    assert any(m in _text(strict).lower() for m in ("not financial advice", "not personal financial advice"))  # the disclaimer stays


# ---- the final review after the voice step ------------------------------------------------------------------------------------------

def _voice(monkeypatch, seconds=533.0):
    made = []

    def synth(cfg, script, folder):
        made.append(len(script.segments))
        return [AudioClip(segment=0, path="a.wav", duration=seconds)]
    monkeypatch.setattr(pipeline.audio, "synthesize", synth)
    return made


def test_a_failed_final_review_gets_one_strict_repair_and_a_new_voice(monkeypatch, tmp_path):
    pack, script = _twice_bad()
    made = _voice(monkeypatch)
    llm = OneAtATime("en")
    fixed, clips, rep = pipeline._voice_fit(LIVE_CFG, llm, script, pack, tmp_path)
    assert rep.passed and "moon base" not in _text(fixed)
    assert made == [len(script.segments), len(fixed.segments)]  # the repaired script was spoken again before its review
    assert (tmp_path / "script.json").exists() and "moon base" not in (tmp_path / "script.json").read_text(encoding="utf-8")


def test_the_final_repair_happens_once_only(monkeypatch, tmp_path):
    pack = make_pack()
    script = build_fixture(CFG, pack)
    _voice(monkeypatch)

    class Mute(Reviewer):
        def json(self, prompt, **kw):
            if prompt.startswith("You are a strict fact-checker"):
                self.requests_made += 1
                return {}
            return super().json(prompt, **kw)

    calls = []
    real = pipeline.writing.revise
    monkeypatch.setattr(pipeline.writing, "revise", lambda *a, **k: calls.append(k) or real(*a, **k))
    with pytest.raises(pipeline.TopicRejected) as exc:
        pipeline._voice_fit(LIVE_CFG, Mute("en"), script, pack, tmp_path)
    assert "Final script failed review" in str(exc.value) and calls == [{"strict": True}]


def test_a_stored_spare_is_never_rewritten_by_the_final_repair(monkeypatch, tmp_path):
    pack = make_pack()
    script = build_fixture(CFG, pack)
    script.segments = [g for g in script.segments if g.section != "conclusion"]  # fails a deterministic check
    for i, g in enumerate(script.segments):
        g.index = i
    _voice(monkeypatch)

    def no_repair(*a, **k):
        raise AssertionError("a stored spare is used as it was reviewed, or not at all")
    monkeypatch.setattr(pipeline.writing, "revise", no_repair)
    with pytest.raises(pipeline.TopicRejected):
        pipeline._voice_fit(LIVE_CFG, None, script, pack, tmp_path, prereviewed=True)


# ---- guards: the last segment of lessons, risks or body is never deleted by a repair -----------------------------------------------
# A removed only-lessons/risks/body segment cannot be rebuilt by code (_ensure_structure restores only hook, intro and conclusion),
# so the script would fail the structure checks for no good reason. The review decides instead.

from wealthdocs.llm.client import LLMError  # noqa: E402

UNSUPPORTED = BAD["en"]["unsupported"]
_SECTIONS = ("lessons", "risks", "body")


def _reindexed(script):
    for i, g in enumerate(script.segments):
        g.index = i
    return script


def _reduce(script, section, keep=1):
    """Keep only the first `keep` segments of `section`. Returns the kept segments."""
    same = [g for g in script.segments if g.section == section]
    gone = same[keep:]
    script.segments = [g for g in script.segments if not any(g is x for x in gone)]
    _reindexed(script)
    return same[:keep]


def _claim(idx, sentence):
    return {"unsupported_claims": {idx: ['segment %d: "%s" (the source does not say this)' % (idx, sentence)]}}


def _sections(script):
    return {g.section for g in script.segments}


def _base(kind="documentary"):
    pack = make_pack(kind, "en")
    return pack, build_fixture(CFG, pack)


@pytest.mark.parametrize("section", _SECTIONS)
def test_strict_repair_keeps_the_only_segment_of_a_section_that_is_called_unsupported(section):
    pack, script = _base()
    (only,) = _reduce(script, section)
    original = only.narration
    only.narration += " " + UNSUPPORTED
    log = engine._repair(script, pack, _claim(only.index, UNSUPPORTED), strict=True)
    assert section in _sections(script)
    assert [g for g in script.segments if g.section == section] == [only]
    assert only.narration == original  # only the named sentence went
    assert not any("removed segment" in x for x in log)


@pytest.mark.parametrize("section", _SECTIONS)
def test_strict_repair_keeps_the_only_segment_even_when_no_sentence_can_be_cut(section):
    pack, script = _base()
    (only,) = _reduce(script, section)
    only.narration = UNSUPPORTED  # a single short sentence: _drop_sentence refuses, so remove() is reached
    log = engine._repair(script, pack, _claim(only.index, UNSUPPORTED), strict=True)
    assert [g for g in script.segments if g.section == section] == [only]
    assert any("kept segment" in x and "last of its section" in x for x in log)


@pytest.mark.parametrize("section", ["lessons", "risks"])
def test_strict_repair_still_removes_an_unsupported_segment_from_a_section_with_several(section):
    pack, script = _base()
    (only,) = _reduce(script, section)
    only.narration += " " + UNSUPPORTED
    other = next(g for g in script.segments if g.section == "body" and g is not only)
    assert len([g for g in script.segments if g.section == "body"]) >= 3
    other.narration += " " + UNSUPPORTED
    flagged = _claim(only.index, UNSUPPORTED)
    flagged["unsupported_claims"].update(_claim(other.index, UNSUPPORTED)["unsupported_claims"])
    text = other.narration
    engine._repair(script, pack, flagged, strict=True)
    assert not any(g.narration == text for g in script.segments)  # the body segment went whole (strict)
    assert only in script.segments and section in _sections(script)


def test_strict_repair_keeps_a_risks_segment_while_removing_a_second_flagged_one_in_the_same_run():
    pack, script = _base()
    risks = [g for g in script.segments if g.section == "risks"]
    assert len(risks) >= 3
    _reduce(script, "risks", keep=2)
    a, b = [g for g in script.segments if g.section == "risks"]
    a.narration += " " + UNSUPPORTED
    b.narration += " " + UNSUPPORTED
    flagged = _claim(a.index, UNSUPPORTED)
    flagged["unsupported_claims"].update(_claim(b.index, UNSUPPORTED)["unsupported_claims"])
    engine._repair(script, pack, flagged, strict=True)
    left = [g for g in script.segments if g.section == "risks"]
    assert left == [b]  # the first goes, the last one of the section stays (its sentence is cut)
    assert UNSUPPORTED not in b.narration


@pytest.mark.parametrize("section,name,item", [
    (sec, name, item) for sec in _SECTIONS for name, item in (("no_repetition_or_filler", "segment {i}: repeats an earlier point"),
                                                             ("llm_no_filler", "segment {i}: repeats the earlier point"))
] + [("body", "llm_logical_flow", "segment {i}: abrupt pivot")])  # "breaks the story" removal applies to the body only
def test_remove_never_drops_the_last_segment_of_a_section(section, name, item):
    pack, script = _base()
    (only,) = _reduce(script, section)
    log = engine._repair(script, pack, {name: {only.index: [item.format(i=only.index)]}}, strict=True)
    assert [g for g in script.segments if g.section == section] == [only]
    assert any("last of its section" in x for x in log)


def test_remove_still_drops_a_repeating_segment_when_its_section_has_several():
    pack, script = _base()
    body = [g for g in script.segments if g.section == "body"]
    victim = body[5]
    engine._repair(script, pack, {"no_repetition_or_filler": {victim.index: ["segment %d: repeats an earlier point" % victim.index]}})
    assert victim not in script.segments and len([g for g in script.segments if g.section == "body"]) == len(body) - 1


# ---- _verify_added ------------------------------------------------------------------------------------------------------------------

class Unusable(Reviewer):
    """A fact-checker whose reply cannot be matched to the segments (empty object), like a truncated or garbled answer."""

    def json(self, prompt, **kw):
        if prompt.startswith("You are a strict fact-checker"):
            self.requests_made += 1
            self.prompts.append(prompt)
            return {}
        return super().json(prompt, **kw)


class Down(Reviewer):
    """A fact-checker whose call fails with an LLMError."""

    def __init__(self, lang, api_wide):
        super().__init__(lang)
        self.api_wide = api_wide

    def json(self, prompt, **kw):
        if prompt.startswith("You are a strict fact-checker"):
            raise LLMError("the reviewer is not reachable", api_wide=self.api_wide)
        return super().json(prompt, **kw)


def _seg(section, text, like):
    return Segment(index=0, section=section, narration=text, on_screen="New", claim_kind="fact", source_ids=["S1"], visual_kind="concept",
                   visual_query="calculator and coins on desk", entities=list(like.entities))


_FRESH = "The founder kept a paper ledger of every order in the first winter. Customers came back because the counter was always tidy."


def _added_script():
    """(old, new, fresh, rewritten): `fresh` is an entirely new body segment, `rewritten` keeps one sentence of the old script."""
    pack, old = _base()
    new = copy.deepcopy(old)
    body = [g for g in new.segments if g.section == "body"]
    rewritten = body[2]
    kept = rules.sentences(rewritten.narration)[0]
    rewritten.narration = kept + " The shop stayed open late on weekends to serve regular customers."
    fresh = _seg("body", _FRESH, body[0])
    new.segments.insert(new.segments.index(body[4]) + 1, fresh)
    _reindexed(new)
    return pack, old, new, fresh, rewritten


@pytest.mark.parametrize("make", [lambda: Unusable("en"), lambda: Down("en", api_wide=False)])
def test_an_unusable_reviewer_reply_drops_an_entirely_new_body_segment_and_keeps_a_rewritten_one(make):
    pack, old, new, fresh, rewritten = _added_script()
    before = len(new.segments)
    engine._verify_added(LIVE_CFG, make(), new, old, pack, False)
    texts = [g.narration for g in new.segments]
    assert _FRESH not in " ".join(texts)  # the extension nobody judged is gone
    assert rewritten.narration in texts  # a repaired segment stays for the full review, which asks again
    assert len(new.segments) == before - 1
    assert [g.index for g in new.segments] == list(range(len(new.segments)))


@pytest.mark.parametrize("section", _SECTIONS)
def test_an_unusable_reviewer_reply_keeps_an_entirely_new_segment_that_is_the_only_one_of_its_section(section):
    pack, old = _base()
    new = copy.deepcopy(old)
    (only,) = _reduce(new, section)
    only.narration = _FRESH  # entirely new text, and nothing else is left of the section
    engine._verify_added(LIVE_CFG, Unusable("en"), new, old, pack, False)
    assert [g.narration for g in new.segments if g.section == section] == [_FRESH]


def test_an_unusable_reviewer_reply_does_not_drop_new_segments_of_other_sections():
    pack, old = _base()
    new = copy.deepcopy(old)
    intro = next(g for g in new.segments if g.section == "intro")
    intro.narration = _FRESH
    engine._verify_added(LIVE_CFG, Unusable("en"), new, old, pack, False)
    assert _FRESH in " ".join(g.narration for g in new.segments)  # only body, lessons and risks are dropped


def test_an_unusable_reply_never_empties_a_section_of_new_segments():
    pack, old = _base()
    new = copy.deepcopy(old)
    (only,) = _reduce(new, "risks")
    only.narration = "Small shops can lose their savings when a single supplier stops delivering. Rent and wages fall due even in a slow month."
    extra = _seg("risks", _FRESH, only)
    new.segments.insert(new.segments.index(only) + 1, extra)
    _reindexed(new)
    engine._verify_added(LIVE_CFG, Unusable("en"), new, old, pack, False)
    left = [g for g in new.segments if g.section == "risks"]
    assert len(left) == 1  # the first new one goes, the section is never emptied


def test_an_api_wide_error_of_the_reviewer_propagates_out_of_verify_added():
    pack, old, new, fresh, rewritten = _added_script()
    with pytest.raises(LLMError) as exc:
        engine._verify_added(LIVE_CFG, Down("en", api_wide=True), new, old, pack, False)
    assert exc.value.api_wide


@pytest.mark.parametrize("section", _SECTIONS)
def test_a_flagged_segment_that_is_the_last_of_its_section_only_loses_the_named_sentence(section):
    pack, old = _base()
    new = copy.deepcopy(old)
    (only,) = _reduce(new, section)
    kept_text = only.narration
    only.narration += " " + UNSUPPORTED
    engine._verify_added(LIVE_CFG, Reviewer("en"), new, old, pack, False)
    left = [g for g in new.segments if g.section == section]
    assert len(left) == 1 and "moon base" not in left[0].narration
    assert left[0].narration == kept_text


def test_a_flagged_only_hook_becomes_the_neutral_line():
    pack, old = _base()
    new = copy.deepcopy(old)
    (hook,) = _reduce(new, "hook")
    hook.narration += " " + UNSUPPORTED
    engine._verify_added(LIVE_CFG, Reviewer("en"), new, old, pack, False)
    hooks = [g for g in new.segments if g.section == "hook"]
    assert len(hooks) == 1 and hooks[0].narration in engine.NEUTRAL["hook"]["en"]
    assert hooks[0].source_ids == [] and hooks[0].claim_kind == "lesson"


def test_a_flagged_ordinary_body_segment_is_removed_whole():
    pack, old = _base()
    new = copy.deepcopy(old)
    body = [g for g in new.segments if g.section == "body"]
    body[3].narration += " " + UNSUPPORTED
    doomed = body[3].narration
    engine._verify_added(LIVE_CFG, Reviewer("en"), new, old, pack, False)
    assert doomed not in [g.narration for g in new.segments]
    assert "moon base" not in " ".join(g.narration for g in new.segments)
    assert len([g for g in new.segments if g.section == "body"]) == len(body) - 1
    assert [g.index for g in new.segments] == list(range(len(new.segments)))


# ---- end to end -----------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["documentary", "opportunity"])
def test_strict_revise_keeps_every_section_when_the_only_lessons_and_risks_segments_are_flagged(kind):
    pack, script = _base(kind)
    (lesson,) = _reduce(script, "lessons")
    (risk,) = _reduce(script, "risks")
    lesson.narration += " " + UNSUPPORTED
    risk.narration += " " + UNSUPPORTED
    llm = Reviewer("en")
    rep = review(LIVE_CFG, llm, script, pack)
    assert not rep.passed
    fixed = revise(LIVE_CFG, llm, script, pack, rep, strict=True)
    assert {"hook", "intro", "body", "lessons", "risks", "conclusion"} <= _sections(fixed)
    assert "moon base" not in _text(fixed)
    assert len([g for g in fixed.segments if g.section == "lessons"]) >= 1 and len([g for g in fixed.segments if g.section == "risks"]) >= 1
    assert [g.index for g in fixed.segments] == list(range(len(fixed.segments)))


def test_strict_revise_keeps_the_body_when_it_is_down_to_one_flagged_segment():
    pack, script = _base()
    (only,) = _reduce(script, "body")
    only.narration += " " + UNSUPPORTED
    llm = Reviewer("en")
    rep = review(LIVE_CFG, llm, script, pack)
    try:
        fixed = revise(LIVE_CFG, llm, script, pack, rep, strict=True)
    except LLMError as exc:  # a one-segment body is too thin for a story: the run stops, it does not lose a section silently
        assert not exc.api_wide and "too thin" in str(exc)
        return
    assert "body" in _sections(fixed)
