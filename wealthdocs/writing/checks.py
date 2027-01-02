"""Deterministic review checks. Each function returns a list of Check; details name the segment as 'segment N:'."""
from __future__ import annotations

import re
from typing import Any, List

from ..models import CLAIM_KINDS, SECTIONS, VISUAL_KINDS, Check, ResearchPack, Script
from . import rules

SOURCED_KINDS = ("fact", "opinion", "prediction", "possibility")
CURRENCY_FIGURE = re.compile(r"((?<![\u0900-\u097F])(?:प्रतिशत|अरब|करोड़|लाख|मिलियन|बिलियन|ट्रिलियन|डॉलर|रुपये)(?![\u0900-\u097F])|\$|€|₹|£|\bpercent\b|\bper cent\b|\bmillions?\b|\bbillions?\b|\btrillions?\b|\d\s*(?:%|dollars|thousand)|\bthousand dollars\b)", re.I)
YEAR = re.compile(r"\b(1[5-9]\d\d|20\d\d)s?\b|\bas of\b|\bहाल ही\b|इस वर्ष|पिछले वर्ष|अगले वर्ष|\b(?:last|this|next|coming) (?:year|fiscal year|decade)\b|\b(?:early|late|mid)[- ]?(?:1[5-9]|20)\d0s\b", re.I)


def target_words(cfg: Any, language: str) -> float:
    wpm = (cfg.get("voice.words_per_minute", {}) or {}).get(language, 150 if language == "en" else 135)
    return cfg.get("duration.target", 540) / 60.0 * wpm


def _fail(name: str, items: List[str], ok_detail: str = "") -> Check:
    if items:
        return Check(name, False, "; ".join(items[:6]) + (" (+%d more)" % (len(items) - 6) if len(items) > 6 else ""))
    return Check(name, True, ok_detail)


def language_script(script: Script) -> Check:
    bad = []
    other = re.compile(r"[\u0250-\u08FF\u0980-\uFFFF]")  # any script except Latin, Devanagari and general punctuation
    for seg in script.segments:
        text = seg.narration
        dev = len(rules.DEVANAGARI.findall(text))
        lat = len(rules.LATIN.findall(text))
        stray = [c for c in other.findall(text) if not ("\u2000" <= c <= "\u206F" or "\u20A0" <= c <= "\u20CF" or c in "\u2122\u00a0")]
        if stray:
            bad.append("segment %d: characters from another script %r" % (seg.index, "".join(stray[:6])))
        if script.language == "hi":
            if lat:
                words = re.findall(r"[A-Za-z][A-Za-z'-]*", text)
                bad.append("segment %d: Roman-script words in Hindi narration (write them in Devanagari): %s" % (seg.index, ", ".join(words[:5])))
        elif dev:
            bad.append("segment %d: Devanagari in English script" % seg.index)
    head = script.title + " " + script.thumbnail_text
    if script.language == "en" and rules.DEVANAGARI.search(head):
        bad.append("title/thumbnail text contains Devanagari")
    if script.language == "hi" and not rules.DEVANAGARI.search(script.title):
        bad.append("title is not in Hindi")
    return _fail("language_script", bad)


_SYMBOLS_OK = "%$\u20b9\u20ac\u00a3"  # the audio normaliser reads these as words in both languages
_BAD_FORMS = [
    (re.compile(r"\d{1,3},\d{2},\d{3}"), "Indian digit grouping (write 125000 or '1.25 लाख')"),
    (re.compile(r"\b\d{4}s\b"), "decade like 1990s (write 'the 1990s' in English, '1990 के दशक' in Hindi)"),
    (re.compile(r"\d+वीं|\d+वें|\d+वां|\d+वाँ"), "ordinal with digits (spell the ordinal in words)"),
    (re.compile(r"\d\.\d*0\b"), "decimal with a trailing zero (write 144.7, not 144.70)"),
]


def tts_friendly(script: Script) -> Check:
    """Years, amounts and percentages are written as digits; the audio module speaks them. Only forms it
    cannot read are rejected (see wealthdocs/audio/text.py)."""
    bad = []
    for seg in script.segments:
        t = seg.narration
        syms = [c for c in re.findall(r"[%$€₹£&@#*/=<>]", t) if c not in _SYMBOLS_OK]
        if syms:
            bad.append("segment %d: symbol %s that a voice may misread (write it as words)" % (seg.index, "".join(syms[:3])))
            continue
        for pat, why in _BAD_FORMS:
            if script.language == "en" and pat is _BAD_FORMS[1][0]:
                continue  # the English normaliser reads 1990s correctly
            if pat.search(t):
                bad.append("segment %d: %s" % (seg.index, why))
                break
    return _fail("numbers_readable_by_voice", bad)


_NUM_RE = re.compile(r"\d+(?:[.,]\d+)*")
_DEV_DIGITS = str.maketrans("\u0966\u0967\u0968\u0969\u096a\u096b\u096c\u096d\u096e\u096f", "0123456789")


def _numbers(text: str) -> set:
    out = set()
    for tok in _NUM_RE.findall(text.translate(_DEV_DIGITS)):
        tok = tok.replace(",", "")
        try:
            out.add(float(tok))
        except ValueError:
            continue
    return out


_NAME_WITH_DIGITS = re.compile(r"[A-Za-z][A-Za-z-]*\d+\b|\b\d+(?:st|nd|rd|th)\b")  # CNBC-TV18, 17th: not figures


def numbers_match_sources(script: Script, pack: ResearchPack) -> Check:
    """Every year and number (except tiny whole numbers) in ANY segment, lessons included, must occur in a cited
    source (text, title, date) or data point; a segment with such a number and no source fails. Catches transcription
    slips such as 2013 for 2023 with no LLM call."""
    cache = {}
    bad = []
    for seg in script.segments:
        wanted = [n for n in _numbers(_NAME_WITH_DIGITS.sub(" ", seg.narration)) if not (n == int(n) and n <= 10)]
        if not wanted:
            continue
        hay = set()
        for sid in seg.source_ids:
            src = pack.source(sid)
            if src is None:
                continue
            if sid not in cache:
                extra = " ".join("%s %s" % (d.get("label", ""), d.get("value", "")) for d in pack.data_points if d.get("source_id") == sid)
                cache[sid] = _numbers(" ".join([src.text, src.title, src.published, src.retrieved, extra]))
            hay |= cache[sid]
        missing = sorted(n for n in wanted if n not in hay)
        if missing:
            shown = ", ".join(("%d" % n) if n == int(n) else ("%g" % n) for n in missing[:4])
            if not seg.source_ids:
                bad.append("segment %d: number(s) %s but no source cited" % (seg.index, shown))
            else:
                bad.append("segment %d: number(s) %s not found in the cited source(s) %s" % (seg.index, shown, ",".join(seg.source_ids)))
    return _fail("numbers_match_sources", bad)


_ATTRIB_EN = ("according to", "reported", "reports", "said", "says", "stated", "estimated", "estimates", "announced", "told", "wrote", "noted", "described",
              "recorded", "published", "revealed", "per ")
_ATTRIB_HI = ("के अनुसार", "ने बताया", "ने कहा", "रिपोर्ट", "अनुमान", "ने घोषणा", "का कहना", "के मुताबिक", "ने लिखा", "के हवाले")
_FIGURE_ANY = re.compile(r"\d{2,}|\d+\.\d+|\d\s*(?:%|percent)")


def figures_attributed(script: Script, pack: ResearchPack) -> Check:
    """A figure or date that rests on a single source must name that source in the narration."""
    bad = []
    marks = _ATTRIB_HI if script.language == "hi" else _ATTRIB_EN
    for seg in script.segments:
        if len(seg.source_ids) != 1 or seg.claim_kind not in SOURCED_KINDS:
            continue
        if not _FIGURE_ANY.search(_NAME_WITH_DIGITS.sub(" ", seg.narration)):
            continue
        src = pack.source(seg.source_ids[0])
        low = seg.narration.lower()
        names = [x.lower() for x in ((src.publisher, src.title) if src else ()) if x]
        if not (any(m in low for m in marks) or any(n in low for n in names)):
            bad.append("segment %d: figure or date from a single source without 'according to ...': %s" % (seg.index, seg.narration[:70]))
    return _fail("single_source_figures_attributed", bad)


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
    bad = []
    for seg in script.segments:
        if seg.claim_kind in ("fact", "opinion") and CURRENCY_FIGURE.search(seg.narration) and not YEAR.search(seg.narration):
            bad.append("segment %d: figure without a date: %s" % (seg.index, seg.narration[:80]))
    return _fail("figures_carry_dates", bad)


def all_deterministic(cfg: Any, script: Script, pack: ResearchPack) -> List[Check]:
    return [language_script(script), tts_friendly(script), word_count(cfg, script), sources_valid(script, pack),
            numbers_match_sources(script, pack), figures_attributed(script, pack),
            promises(script), hedging(script), repetition(script), title(script), sections(script),
            segment_fields(script), disclaimer(script), figure_dates(script)]
