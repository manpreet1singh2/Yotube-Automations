"""Deterministic review checks. Each function returns a list of Check; details name the segment as 'segment N:'."""
from __future__ import annotations

import re
from typing import Any, List

from ..models import CLAIM_KINDS, SECTIONS, VISUAL_KINDS, Check, ResearchPack, Script
from . import rules

SOURCED_KINDS = ("fact", "opinion", "prediction", "possibility")
CURRENCY_FIGURE = re.compile(r"(\$|€|₹|£|\bpercent\b|\bper cent\b|\bmillions?\b|\bbillions?\b|\btrillions?\b|\d\s*(?:%|dollars|thousand)|\bthousand dollars\b)", re.I)
YEAR = re.compile(r"\b(1[5-9]\d\d|20\d\d)s?\b|\bas of\b|\b(?:last|this|next|coming) (?:year|fiscal year|decade)\b|\b(?:early|late|mid)[- ]?(?:1[5-9]|20)\d0s\b", re.I)


def target_words(cfg: Any, language: str) -> float:
    wpm = (cfg.get("voice.words_per_minute", {}) or {}).get(language, 150 if language == "en" else 135)
    return cfg.get("duration.target", 540) / 60.0 * wpm


def _fail(name: str, items: List[str], ok_detail: str = "") -> Check:
    if items:
        return Check(name, False, "; ".join(items[:6]) + (" (+%d more)" % (len(items) - 6) if len(items) > 6 else ""))
    return Check(name, True, ok_detail)


def language_script(script: Script) -> Check:
    bad = []
    for seg in script.segments:
        text = seg.narration
        dev = len(rules.DEVANAGARI.findall(text))
        lat = len(rules.LATIN.findall(text))
        total = dev + lat
        if not total:
            continue
        if script.language == "hi":
            if dev / total < 0.9:
                bad.append("segment %d: not Devanagari Hindi (Roman letters present): %s" % (seg.index, text[:90]))
        elif dev:
            bad.append("segment %d: Devanagari in English script" % seg.index)
    head = script.title + " " + script.thumbnail_text
    if script.language == "en" and rules.DEVANAGARI.search(head):
        bad.append("title/thumbnail text contains Devanagari")
    if script.language == "hi" and not rules.DEVANAGARI.search(script.title):
        bad.append("title is not in Hindi")
    return _fail("language_script", bad)


def tts_friendly(script: Script) -> Check:
    bad = []
    for seg in script.segments:
        t = seg.narration
        if re.search(r"[%$€₹£&@#*/=<>]", t):
            bad.append("segment %d: symbol that a voice may misread (write it as words)" % seg.index)
        elif script.language == "hi" and re.search(r"[0-9]", t):
            bad.append("segment %d: digits in Hindi narration (spell numbers in Devanagari words)" % seg.index)
    return _fail("numbers_readable_by_voice", bad)


def word_count(cfg: Any, script: Script) -> Check:
    n = script.word_count()
    tw = target_words(cfg, script.language)
    pad = cfg.get("duration.intro_seconds", 3.0) + cfg.get("duration.outro_seconds", 4.0)
    wpm = (cfg.get("voice.words_per_minute", {}) or {}).get(script.language, 150)
    lo = (cfg.get("duration.min", 480) - pad) / 60.0 * wpm * 0.85
    hi = cfg.get("duration.max", 600) / 60.0 * wpm * 1.1
    ok = lo <= n <= hi
    return Check("word_count_for_8_to_10_minutes", ok, "%d words (target about %d, allowed %d-%d)" % (n, tw, lo, hi))


def sources_valid(script: Script, pack: ResearchPack) -> Check:
    ids = {s.id for s in pack.sources}
    bad = []
    for seg in script.segments:
        unknown = [i for i in seg.source_ids if i not in ids]
        if unknown:
            bad.append("segment %d: unknown source ids %s" % (seg.index, unknown))
        elif seg.claim_kind in SOURCED_KINDS and not seg.source_ids:
            bad.append("segment %d: %s without source_ids" % (seg.index, seg.claim_kind))
    return _fail("claims_have_valid_sources", bad)


def _guarantee_hits(text: str, language: str) -> List[str]:
    pat, neg = (rules.GUARANTEE_HI, rules.NEGATION_HI) if language == "hi" else (rules.GUARANTEE_EN, rules.NEGATION_EN)
    hits = []
    for m in pat.finditer(text):
        window = text[max(0, m.start() - 40): m.end() + 25]
        if not neg.search(window):
            hits.append(m.group(0))
    return hits


def promises(script: Script) -> Check:
    bad = []
    patterns = [re.compile(p, re.I) for p in (rules.PROMISE_EN + rules.PROMISE_HI)]
    for seg in script.segments:
        texts = [seg.narration, seg.on_screen]
        for t in texts:
            for p in patterns:
                m = p.search(t)
                if m:
                    bad.append("segment %d: promise-like phrase '%s'" % (seg.index, m.group(0)))
            for h in _guarantee_hits(t, script.language):
                bad.append("segment %d: unqualified '%s'" % (seg.index, h))
    for p in patterns:
        m = p.search(script.title + " " + script.description + " " + script.thumbnail_text)
        if m:
            bad.append("title/description: promise-like phrase '%s'" % m.group(0))
    return _fail("no_promises_or_guarantees", bad)


def hedging(script: Script) -> Check:
    hedges = rules.HEDGE_HI if script.language == "hi" else rules.HEDGE_EN
    bad = []
    for seg in script.segments:
        if seg.claim_kind in ("prediction", "possibility"):
            low = seg.narration.lower() + " "
            if not any(h in low for h in hedges):
                bad.append("segment %d: %s stated without hedging words" % (seg.index, seg.claim_kind))
    return _fail("predictions_are_hedged", bad)


def repetition(script: Script) -> Check:
    seen = []  # list of (index, word set, normalised)
    bad = []
    filler = rules.FILLER_HI if script.language == "hi" else rules.FILLER_EN
    for seg in script.segments:
        low = seg.narration.lower()
        for f in filler:
            if f in low:
                bad.append("segment %d: filler phrase '%s'" % (seg.index, f))
        for sent in rules.sentences(seg.narration):
            ws = rules.words(sent)
            if len(ws) < 6:
                continue
            wset = set(ws)
            for idx, other, _ in seen:
                inter = len(wset & other)
                union = len(wset | other)
                if union and inter / union >= 0.8:
                    bad.append("segment %d repeats a sentence from segment %d: %s" % (seg.index, idx, sent[:80]))
                    break
            seen.append((seg.index, wset, sent))
    return _fail("no_repetition_or_filler", bad)


def title(script: Script) -> Check:
    t = script.title.strip()
    problems = []
    if not t:
        problems.append("title empty")
    if len(t) > 95:
        problems.append("title is %d characters (max 95)" % len(t))
    if not script.description.strip():
        problems.append("description empty")
    return _fail("title_and_description", problems, t)


def sections(script: Script) -> Check:
    problems = []
    present = [s.section for s in script.segments]
    for sec in SECTIONS:
        if sec not in present:
            problems.append("missing section '%s'" % sec)
    if script.segments:
        if script.segments[0].section != "hook":
            problems.append("first segment is not the hook")
        if script.segments[-1].section != "conclusion":
            problems.append("last segment is not the conclusion")
        hook_words = sum(len(s.narration.split()) for s in script.segments if s.section == "hook")
        if hook_words > 75:
            problems.append("hook is %d words (must fit in about 15 seconds of speech plus one beat)" % hook_words)
        order = [SECTIONS.index(s) for s in present if s in SECTIONS]
        if order != sorted(order):
            problems.append("sections are out of order")
    else:
        problems.append("no segments")
    return _fail("required_sections", problems)


def segment_fields(script: Script) -> Check:
    bad = []
    for pos, seg in enumerate(script.segments):
        p = "segment %d:" % seg.index
        if seg.index != pos:
            bad.append("%s index should be %d" % (p, pos))
        if seg.section not in SECTIONS:
            bad.append("%s bad section" % p)
        if seg.claim_kind not in CLAIM_KINDS:
            bad.append("%s bad claim_kind" % p)
        if seg.visual_kind not in VISUAL_KINDS:
            bad.append("%s bad visual_kind" % p)
        n = len(seg.narration.split())
        if n < 8 or n > 80:
            bad.append("%s narration has %d words (expected 8-80)" % (p, n))
        if not seg.on_screen.strip():
            bad.append("%s on_screen empty" % p)
        if not seg.visual_query.strip() or not seg.visual_query.isascii():
            bad.append("%s visual_query must be non-empty English" % p)
        if any((not e.isascii()) for e in seg.entities):
            bad.append("%s entities must be English" % p)
        if seg.card is not None:
            c = seg.card
            ok = isinstance(c, dict) and ((c.get("type") == "stat" and c.get("value") and c.get("label")) or
                                          (c.get("type") == "bullets" and isinstance(c.get("items"), list) and c["items"]) or
                                          (c.get("type") == "timeline" and isinstance(c.get("items"), list) and c["items"]))
            if not ok:
                bad.append("%s malformed card" % p)
    return _fail("segment_fields_valid", bad)


def disclaimer(script: Script) -> Check:
    if script.topic.kind != "opportunity":
        return Check("disclaimer_present", True, "not needed for documentaries")
    marks = rules.DISCLAIMER_HI if script.language == "hi" else rules.DISCLAIMER_EN
    text = " ".join(s.narration for s in script.segments).lower()
    ok = any(m in text for m in marks)
    return Check("disclaimer_present", ok, "" if ok else "opportunity video needs a short spoken 'not financial advice' line")


def figure_dates(script: Script) -> Check:
    if script.language != "en":
        return Check("figures_carry_dates", True, "checked by the LLM review for Hindi")
    bad = []
    for seg in script.segments:
        if seg.claim_kind in ("fact", "opinion") and CURRENCY_FIGURE.search(seg.narration) and not YEAR.search(seg.narration):
            bad.append("segment %d: figure without a date: %s" % (seg.index, seg.narration[:80]))
    return _fail("figures_carry_dates", bad)


def all_deterministic(cfg: Any, script: Script, pack: ResearchPack) -> List[Check]:
    return [language_script(script), tts_friendly(script), word_count(cfg, script), sources_valid(script, pack),
            promises(script), hedging(script), repetition(script), title(script), sections(script),
            segment_fields(script), disclaimer(script), figure_dates(script)]
