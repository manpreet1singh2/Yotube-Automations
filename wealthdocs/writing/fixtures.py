"""Built-in scripts for mock runs (cfg.mock). Text is real, sensible prose about the topic's subject; it uses
the ResearchPack's source ids so that the deterministic review passes."""
from __future__ import annotations

from typing import Any, List, Tuple

from ..models import ResearchPack, Script, Segment
from . import fixtures_en as en
from . import fixtures_hi as hi

HI_DOC_DROP = {"सार्वजनिक चर्चा", "एक विशेषज्ञ की नज़र", "तेज़ी नहीं, गुणवत्ता", "मार्गदर्शकों से सीख", "प्रगति की माप",
               "बड़ा होना और ढाँचा", "समाज को लौटाना", "आसपास के लोग", "एक उत्पाद से आगे"}

_QUERIES = {
    "person": ["{s} portrait", "{s} interview", "{s} speaking on stage"],
    "company": ["{s} company office", "business team meeting office", "startup founders working"],
    "place": ["city skyline business district", "small town main street", "office building exterior"],
    "industry": ["factory production line", "technology data center", "shipping port containers"],
    "event": ["business conference audience", "stock exchange trading floor", "newspaper headlines"],
    "concept": ["planning notebook desk", "person reading financial report", "calculator and coins on desk"],
    "stat": ["financial chart on screen", "growth graph presentation", "coins stacked growing"],
    "title": ["{s}", "{s} portrait", "city skyline sunrise"],
}


def _insert_extra(main: list, extra: list) -> list:
    at = max(i for i, t in enumerate(main) if t[0] == "body") + 1
    return main[:at] + extra + main[at:]


def _rows(kind: str, language: str) -> List[Tuple[str, str, str, str, str]]:
    if language == "en":
        base = _insert_extra(en.DOCUMENTARY, en.DOCUMENTARY_EXTRA) if kind == "documentary" else _insert_extra(en.OPPORTUNITY, en.OPPORTUNITY_EXTRA)
        return list(base)
    if kind == "documentary":
        meta = _insert_extra(en.DOCUMENTARY, en.DOCUMENTARY_EXTRA)
        texts = hi.DOCUMENTARY
    else:
        meta = list(en.OPPORTUNITY)
        texts = hi.OPPORTUNITY
    rows = []
    for m, (on_screen, narration) in zip(meta, texts):
        if kind == "documentary" and on_screen in HI_DOC_DROP:
            continue
        rows.append((m[0], m[1], m[2], on_screen, narration))
    return rows


def _bonus_rows(kind: str, language: str):
    if language == "en":
        return list(en.DOC_BONUS if kind == "documentary" else en.OPP_BONUS)
    meta = en.DOC_BONUS if kind == "documentary" else en.OPP_BONUS
    texts = hi.DOC_BONUS if kind == "documentary" else hi.OPP_BONUS
    return [(m[0], m[1], m[2], t[0], t[1]) for m, t in zip(meta, texts)]


def _local_subject(kind: str, language: str, subject: str) -> str:
    if language == "hi":
        return "हमारे नायक" if kind == "documentary" else "इस क्षेत्र"
    return subject


def _segments(pack: ResearchPack, rows: list, language: str) -> List[Segment]:
    kind = pack.topic.kind
    subject = pack.topic.subject
    local = _local_subject(kind, language, subject)
    ids = [s.id for s in pack.sources] or ["S1"]
    out: List[Segment] = []
    for i, (section, claim, vk, on_screen, narration) in enumerate(rows):
        sids = [] if claim == "lesson" else [ids[i % len(ids)]]
        if sids and len(ids) > 1 and i % 3 == 0:
            sids.append(ids[(i + 1) % len(ids)])
        queries = _QUERIES[vk]
        card = None
        out.append(Segment(
            index=i, section=section, narration=narration.replace("{s}", local), on_screen=on_screen.replace("{s}", local),
            claim_kind=claim, source_ids=sids, visual_kind=vk,
            visual_query=queries[i % len(queries)].replace("{s}", subject),
            entities=[subject] if vk in ("person", "company", "title") else [], card=card))
    # One summary card listing the lessons.
    lessons = [s for s in out if s.section == "lessons"]
    if lessons:
        title = "Key lessons" if language == "en" else "मुख्य सबक़"
        items = [s.on_screen.split(":", 1)[-1].strip() for s in lessons]
        lessons[0].card = {"type": "bullets", "title": title, "items": items}
    return out


def build_fixture(cfg: Any, pack: ResearchPack) -> Script:
    topic = pack.topic
    lang, kind, subject = topic.language, topic.kind, topic.subject
    segs = _segments(pack, _rows(kind, lang), lang)
    if lang == "en":
        title = ("How %s Built Their Wealth: The Documented Story" if kind == "documentary" else "%s: Opportunities and Risks Explained") % subject
        desc = ("A calm, source-based look at %s: what is documented, what is opinion, and what ordinary viewers can learn. General information only, not financial advice." % subject)
        tags = ["wealth", "money", "business", subject.lower(), "documentary" if kind == "documentary" else "opportunities"]
        thumb = "THE REAL STORY" if kind == "documentary" else "WHAT TO KNOW"
    else:
        title = ("%s ने दौलत कैसे बनाई: दर्ज कहानी" if kind == "documentary" else "%s: अवसर और जोखिम, आसान भाषा में") % subject
        desc = "%s पर एक शांत, स्रोतों पर आधारित नज़र: क्या दर्ज है, क्या सिर्फ़ राय है, और आम दर्शक क्या सीख सकते हैं। यह सामान्य जानकारी है, वित्तीय सलाह नहीं।" % subject
        tags = ["wealth", "money", "business", subject.lower(), "hindi"]
        thumb = "असली कहानी" if kind == "documentary" else "क्या जानें"
    tags = [t for t in tags if len(t) <= 30]  # YouTube's tag rule (a long subject is not a tag)
    if len(tags) < 5:
        tags.append("finance")
    return Script(topic=topic, language=lang, title=title[:95], description=desc, tags=tags, segments=segs, thumbnail_text=thumb)


def bonus_segments(cfg: Any, pack: ResearchPack) -> List[Segment]:
    return _segments(pack, _bonus_rows(pack.topic.kind, pack.topic.language), pack.topic.language)
