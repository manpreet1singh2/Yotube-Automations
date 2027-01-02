"""YouTube metadata quality: deterministic check and repair-in-code for title, description, tags and thumbnail text.

Title: specific and truthful, the subject's name in documentary titles, never over 95 characters (70 preferred),
no ALL CAPS, no clickbait. Hindi documentary titles are Devanagari with the name once in Latin script too (people search in
English). Description: the first two sentences say what the viewer will learn. Tags: relevant and specific. Thumbnail: 2-4 words.
"""
from __future__ import annotations

import copy
import re
from typing import Any, List

from ..models import Check, ResearchPack, Script
from . import rules

TITLE_MAX = 95
TITLE_PREFERRED = 70
THUMB_MIN, THUMB_MAX = 2, 4
KNOWN_ACRONYMS = {"NASA", "OPEC", "NATO", "ISRO", "NSE", "BSE", "SEBI", "NVIDIA", "AMD", "TSMC", "IBM", "BRICS", "ASEAN", "FDIC", "GDP", "IPO", "ETF", "UPI", "SIP", "AI", "EV", "EVS"}
_CAPS_WORD = re.compile(r"\b[A-Z]{4,}\b")
_SEPARATORS = (":", " - ", " | ", " \u2013 ", " \u2014 ", ", ")


def _source_acronyms(pack: ResearchPack) -> set:
    found = set(KNOWN_ACRONYMS)
    for s in pack.sources:
        found.update(_CAPS_WORD.findall(s.text or ""))
    return found


def _subject_parts(script: Script) -> List[str]:
    parts = [p for p in re.findall(r"[A-Za-z][A-Za-z.'-]+", script.topic.subject)]
    return [p for p in parts if len(p) >= 3]


def _has_subject(title: str, script: Script) -> bool:
    low = title.lower()
    subject = script.topic.subject.lower()
    if subject and subject in low:
        return True
    parts = _subject_parts(script)
    return bool(parts) and parts[-1].lower() in low  # the surname alone is accepted ("Buffett")


def _latin_name_in(title: str, script: Script) -> bool:
    return bool(_subject_parts(script)) and script.topic.subject.lower() in title.lower()


def _clickbait(text: str, language: str) -> str:
    for p in rules.CLICKBAIT_EN + (rules.CLICKBAIT_HI if language == "hi" else []):
        m = re.search(p, text, re.I)
        if m:
            return m.group(0)
    return ""


def _sentences(text: str) -> List[str]:
    out = []
    for line in text.splitlines():
        out.extend(rules.sentences(line))
    return out


def problems(script: Script, pack: ResearchPack) -> List[str]:
    out = []  # type: List[str]
    title = script.title.strip()
    lang = script.language
    if title:
        if len(title) > TITLE_MAX:
            out.append("title is %d characters (max %d, about %d preferred)" % (len(title), TITLE_MAX, TITLE_PREFERRED))
        acr = _source_acronyms(pack)
        loud = [w for w in _CAPS_WORD.findall(title) if w not in acr]
        letters = [c for c in title if c.isalpha() and c.isascii()]
        if loud or (len(letters) > 8 and sum(c.isupper() for c in letters) > 0.6 * len(letters)):
            out.append("title has ALL CAPS words (%s)" % ", ".join(loud[:3]))
        if "!" in title:
            out.append("title has an exclamation mark")
        bait = _clickbait(title, lang)
        if bait:
            out.append("title is clickbait ('%s')" % bait)
        if script.topic.kind == "documentary" and not _has_subject(title, script):
            out.append("documentary title must name %s" % script.topic.subject)
        if lang == "hi" and script.topic.kind == "documentary" and not _latin_name_in(title, script) and _subject_parts(script):
            out.append("Hindi documentary title needs the name in Latin script once: %s" % script.topic.subject)
    desc = script.description.strip()
    if desc:
        sents = _sentences(desc)
        if len(sents) < 2 or any(len(x.split()) < 4 for x in sents[:2]):
            out.append("description must open with two lines saying what the viewer will learn")
        bait = _clickbait(" ".join(sents[:3]), lang)
        if bait:
            out.append("description is clickbait ('%s')" % bait)
    tags = script.tags
    clean = {t.strip().lower() for t in tags}
    if len(tags) < 5:
        out.append("only %d tags (need at least 5)" % len(tags))
    if len(clean) != len(tags):
        out.append("duplicate tags")
    if any(len(t) > 30 or "#" in t or "," in t for t in tags):
        out.append("a tag is over 30 characters or has # or a comma")
    if sum(len(t) + 1 for t in tags) > 450:
        out.append("tags are longer than 450 characters in total")
    if script.topic.kind == "documentary" and tags and _subject_parts(script) and not any(_subject_parts(script)[-1].lower() in t.lower() for t in tags):
        out.append("tags do not include the subject's name")
    n = len(script.thumbnail_text.split())
    if not (THUMB_MIN <= n <= THUMB_MAX):
        out.append("thumbnail text has %d words (need %d-%d)" % (n, THUMB_MIN, THUMB_MAX))
    return out


def check_meta(script: Script, pack: ResearchPack) -> Check:
    found = problems(script, pack)
    return Check("metadata_quality", not found, "; ".join(found)[:600])


# ------------------------------------------------------------------ repair in code

def _shorten_title(title: str, script: Script, limit: int) -> str:
    """Cut at a natural break so that the subject's name survives; never add an ellipsis."""
    if len(title) <= limit:
        return title
    for sep in _SEPARATORS:
        if sep in title:
            head = title.split(sep)[0].strip()
            if 20 <= len(head) <= limit and (script.topic.kind != "documentary" or _has_subject(head, script)):
                return head
    cut = title[:limit].rsplit(" ", 1)[0].rstrip(" ,:;-\u2013\u2014|")
    return cut if len(cut) >= 20 else title[:limit]


def _fallback_title(script: Script) -> str:
    s = script.topic.subject
    if script.language == "hi":
        return "%s ने दौलत कैसे बनाई (%s)" % (s, s) if script.topic.kind == "documentary" else "%s: क्या बदल रहा है और आम इंसान क्या समझे" % s
    return "The Wealth Story of %s: How the Fortune Was Built" % s if script.topic.kind == "documentary" else "%s: What Is Changing and What It Means for You" % s


def _headings(script: Script, n: int = 3) -> List[str]:
    out = []  # type: List[str]
    for seg in script.segments:
        if seg.section in ("body", "lessons", "risks") and seg.on_screen and seg.on_screen.strip() not in out and len(seg.on_screen) <= 40:
            out.append(seg.on_screen.strip())
    step = max(1, len(out) // n)
    return out[::step][:n]


def fix_meta(script: Script, pack: ResearchPack) -> List[str]:
    """Repair what can be repaired without the model. Returns a log of what changed."""
    log = []  # type: List[str]
    lang = script.language
    title = " ".join(script.title.split())
    acr = _source_acronyms(pack)
    if title:
        new = title.replace("!", "")
        new = re.sub(r"\b[A-Z]{4,}\b", lambda m: m.group(0) if m.group(0) in acr else m.group(0).capitalize(), new)
        letters = [c for c in new if c.isalpha() and c.isascii()]
        if len(letters) > 8 and sum(c.isupper() for c in letters) > 0.6 * len(letters):
            new = new.title()
        if _clickbait(new, lang):
            new = ""
        if new != title:
            log.append("title cleaned")
        title = new
    if not title:
        title = _fallback_title(script)
        log.append("title replaced by a plain one")
    if script.topic.kind == "documentary" and not _has_subject(title, script):
        title = "%s: %s" % (script.topic.subject, title)
        log.append("subject name added to the title")
    add = ""
    if lang == "hi" and script.topic.kind == "documentary" and _subject_parts(script) and not _latin_name_in(title, script):
        add = " (%s)" % script.topic.subject
    if len(title) + len(add) > TITLE_PREFERRED:
        title = _shorten_title(title, script, TITLE_PREFERRED - len(add))
    title = (title + add).strip()
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX].rsplit(" ", 1)[0]
    if title != script.title:
        script.title = title

    desc = script.description.strip()
    if not desc:
        desc = script.segments[0].narration if script.segments else script.title
    raw_sents = _sentences(desc)
    sents = [x for x in raw_sents if len(x.split()) >= 4]
    if len(raw_sents) < 2 or any(len(x.split()) < 4 for x in raw_sents[:2]):
        heads = _headings(script)
        for seg in script.segments:  # the opening of the story itself is a truthful first line
            if len(sents) >= 2 or not seg.section in ("intro", "hook"):
                continue
            first = rules.sentences(seg.narration)[0] if rules.sentences(seg.narration) else ""
            if len(first.split()) >= 4 and first not in sents and not first.endswith("?"):
                sents.append(first)
        if len(sents) < 2 and heads:
            sents.append(("You will see: %s." % ", ".join(heads)) if lang == "en" else ("इस वीडियो में: %s।" % ", ".join(heads)))
        if len(sents) >= 2:
            desc = "\n".join(sents[:2]) + ("\n" + " ".join(sents[2:]) if len(sents) > 2 else "")
            log.append("description rebuilt with two lines")
    if _clickbait(" ".join(_sentences(desc)[:3]), lang):
        desc = " ".join(x for x in _sentences(desc) if not _clickbait(x, lang))
    script.description = desc

    seen, tags = set(), []  # type: set, List[str]
    for t in list(script.tags):
        t = re.sub(r"\s+", " ", t.replace("#", "").replace(",", " ")).strip()
        if t and len(t) <= 30 and t.lower() not in seen:
            seen.add(t.lower())
            tags.append(t)
    extra = [script.topic.subject] + [e.get("name", "") for e in pack.entities if e.get("type") in ("person", "company")]
    extra += ["wealth stories", "business", "how wealth is built" if script.topic.kind == "documentary" else "business opportunity", "finance"]
    for t in extra:
        t = t.strip()
        if t and len(t) <= 30 and t.lower() not in seen and len(tags) < 15:
            if len(tags) >= 5 and t not in (script.topic.subject,):
                continue
            seen.add(t.lower())
            tags.append(t)
    while sum(len(t) + 1 for t in tags) > 450 and tags:
        tags.pop()
    if tags != script.tags:
        log.append("tags cleaned")
    script.tags = tags

    words = script.thumbnail_text.split()
    if not (THUMB_MIN <= len(words) <= THUMB_MAX):
        base = words if len(words) > THUMB_MAX else []
        if len(words) > THUMB_MAX:
            fixed = words[:THUMB_MAX]
        else:
            fixed = script.topic.subject.split()[:THUMB_MAX] if script.topic.kind == "documentary" else (script.title.split(":")[0].split()[:THUMB_MAX])
            if len(fixed) < THUMB_MIN:
                fixed = script.title.split()[:THUMB_MAX]
        if base:
            # prefer the part of the phrase before a separator so the thumbnail does not end mid-thought
            head = re.split(r"[:,\u2013\u2014|-]", script.thumbnail_text)[0].split()
            if THUMB_MIN <= len(head) <= THUMB_MAX:
                fixed = head
        script.thumbnail_text = " ".join(fixed)
        log.append("thumbnail text set to %d words" % len(fixed))
    return log


def fallback_meta(script: Script) -> List[str]:
    """Claim-free metadata built only from the subject and the kind of video: used when the model's title, description or
    tags cannot be tied to the narration that survived repair. Nothing here states a fact."""
    subject = script.topic.subject
    documentary = script.topic.kind == "documentary"
    if script.language == "hi":
        script.description = ("यह वीडियो उपलब्ध स्रोतों के आधार पर पूरी कहानी को क्रम से समझाता है।\n"
                              "इसमें बताया गया है कि स्रोत क्या कहते हैं, राय और अनुमान क्या हैं, और कहाँ अनिश्चितता बची है।")
    else:
        script.description = ("This video walks through what the published sources report about %s.\n"
                              "It keeps documented facts apart from opinion and prediction, and shows where the evidence ends." % subject)
    script.title = ""  # fix_meta builds the plain title from the subject and the kind
    kind_tag = "documentary" if documentary else "business opportunity"
    script.tags = [subject, "wealth stories", "business", kind_tag, "finance", "economy", "personal finance", "investing"]
    script.thumbnail_text = ""
    return ["metadata replaced by a claim-free title, description and tags"]


def is_fallback(script: Script, pack: ResearchPack) -> bool:
    """True when the title and the description are exactly the claim-free ones this module builds by itself (fallback_meta, then
    fix_meta). Text written by code from the subject and the kind states no fact, so the AI claim check has nothing to judge in
    it; anything else, even one changed character, is checked in full."""
    if not (script.title.strip() and script.description.strip()):
        return False
    probe = copy.deepcopy(script)
    fallback_meta(probe)
    fix_meta(probe, pack)
    return probe.title == script.title and probe.description == script.description
