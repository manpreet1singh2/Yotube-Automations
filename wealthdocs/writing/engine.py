"""write_script / review / revise / fit_duration."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import logging
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..llm import LLMError, MockLLM
from ..models import CLAIM_KINDS, SECTIONS, VISUAL_KINDS, Check, QAReport, ResearchPack, Script, Segment
from . import checks, meta as metalib, rules

log = logging.getLogger("wealthdocs.writing")
PROMPTS = Path(__file__).parent / "prompts"
LANG_NAME = {"en": "English", "hi": "Hindi"}
LANG_RULES = {
    "en": ("Clear documentary English. Write years, amounts and percentages as DIGITS exactly as the source has them (2023, 6.9 billion dollars, "
           "75 percent): say 'percent' and 'dollars' in words, no symbols such as % $ & /, no thousands separators for amounts under a million "
           "(25000), no trailing zeros (144.7). Small numbers up to ten may be words."),
    "hi": ("Natural spoken Hindi in Devanagari script only, as people actually talk. Common English business words Hindi speakers use "
           "(जैसे बिज़नेस, कंपनी, स्टार्टअप, इन्वेस्टमेंट, मार्केट) are fine but must be written in Devanagari. NOT A SINGLE Latin letter may appear in the "
           "narration (acronyms and names too: आरबीआई, एआई, ज़ोहो, मिंट), no other scripts, no needless English mixing. "
           "Write years, amounts and percentages as DIGITS copied exactly from the source (2023, 44 अरब डॉलर, 7.5 प्रतिशत): never spell years or "
           "large numbers in words (the voice system reads digits correctly), never copy a digit from memory, no symbols (write प्रतिशत, डॉलर, रुपये), "
           "no comma digit grouping (write 125000 or 1.25 लाख), no '1990s' (write '1990 के दशक'), no digit ordinals like 5वीं, no trailing zeros (144.7). "
           "Small numbers up to ten may be words."),
}
FOCUS = {
    "documentary": "Focus on the person's decisions, bets, turning points, numbers that show scale, mistakes and the controversies sources report.",
    "opportunity": ("Focus on what is changing now and why, numbers that show scale or speed, which industries and people are affected, "
                    "skills and practical routes an ordinary person could use, costs, and risks and uncertainties. "
                    "Skip textbook definitions unless the video cannot be understood without one."),
}
SOURCE_CHARS_PER_REQUEST = 40000   # fact extraction: two requests cover a typical pack (3 at most)
MAX_SOURCE_CHARS = 7000        # per source, for the fact sheet
REVIEW_SOURCE_CHARS = 12000    # per cited source in the claim check
REVIEW_BATCH = 30              # segments per claim-check request (a 60-segment script needs two)
EVIDENCE_BATCH = 8             # segments per request of the sentence-by-sentence check that light reviewers do
SEGMENT_BATCH = 30             # segments written per request (a 60-segment script needs two)
MIN_SEGMENTS = 30              # below this a repaired script is too thin for a coherent 8-minute story
MIN_WORD_FRACTION = 0.7        # ... and so is one with fewer than this share of the target words

TIME_RULES = {
    False: "Time words: write 'recently' or 'this week' only for facts dated within the last two weeks; otherwise give the month and year.",
    True: ("EVERGREEN: this video may be published up to three weeks after it is written. Write EVERY time reference as an absolute date or "
           "year ('in March 2027', 'as of 2026'). Never use relative time words: recently, lately, currently, now, today, this week, last month, "
           "next year, latest, ongoing; in Hindi: हाल ही में, इस हफ्ते, पिछले महीने, फिलहाल, अभी, आज, आजकल, इस साल, नवीनतम. A fact that cannot be dated "
           "is left out or stated without any time word."),
}
META_RULES = {
    "en": "Write years and amounts as digits. Title, description and tags in English.",
    "hi": ("Title, description and tags in Hindi (Devanagari); years and amounts as digits. In the TITLE of a documentary also write the person's or "
           "company's name once in Latin script, for example 'बफे ने दौलत कैसे बनाई (Warren Buffett)', because people search in English. "
           "Tags may mix Hindi and English names."),
}
TITLE_RULE = {
    "documentary": "The title contains the subject's name ({{SUBJECT}}).",
    "opportunity": "The title names the concrete change or industry, not just a theme word.",
}


def _prompt(name: str, **values: str) -> str:
    text = (PROMPTS / (name + ".txt")).read_text(encoding="utf-8")
    for k, v in values.items():
        text = text.replace("{{%s}}" % k.upper(), str(v))
    return text


def _system() -> str:
    return (PROMPTS / "system.txt").read_text(encoding="utf-8")


def _is_mock(cfg: Any, llm: Any) -> bool:
    return bool(getattr(cfg, "mock", False)) or isinstance(llm, MockLLM)


def _wpm(cfg: Any, language: str) -> float:
    return float((cfg.get("voice.words_per_minute", {}) or {}).get(language, 150 if language == "en" else 135))


def _fmt_source(src: Any, limit: int) -> str:
    when = src.published or "date unknown"
    return "[%s] %s | %s | %s | published %s\n%s" % (src.id, src.title, src.publisher, src.kind, when, (src.text or "")[:limit])


def _chunks(pack: ResearchPack, per_request: int, per_source: int) -> List[str]:
    """Group sources (splitting long ones) into blocks that fit one request."""
    pieces: List[str] = []
    for s in pack.sources:
        body = (s.text or "")[:per_source]
        step = per_request - 400
        parts = [body[i:i + step] for i in range(0, max(len(body), 1), step)] or [""]
        for n, part in enumerate(parts):
            head = "[%s] %s | %s | %s | published %s%s\n" % (s.id, s.title, s.publisher, s.kind, s.published or "date unknown",
                                                           " (part %d)" % (n + 1) if len(parts) > 1 else "")
            pieces.append(head + part)
    for dp in pack.data_points[:40]:
        pieces.append("[%s] data: %s = %s" % (dp.get("source_id", ""), dp.get("label", ""), dp.get("value", "")))
    blocks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + len(p) > per_request:
            blocks.append(cur)
            cur = ""
        cur += p + "\n\n"
    if cur.strip():
        blocks.append(cur)
    return blocks


def _debug(llm: Any, label: str, prompt: str, raw: Any, note: str) -> None:
    saver = getattr(llm, "save_debug", None)
    if saver:
        saver(label, prompt, raw, note)


def _legend(pack: ResearchPack) -> str:
    return "; ".join("%s = %s (%s%s)" % (x.id, x.publisher or x.title, x.kind, ", " + x.published if x.published else "") for x in pack.sources)


def _as_list(data: Any, *keys: str) -> List[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), list):
                return data[k]
        for v in data.values():
            if isinstance(v, list):
                return v
    return []


# ------------------------------------------------------------------ write

def extract_facts(cfg: Any, llm: Any, pack: ResearchPack, max_facts: int = 70) -> List[Dict[str, Any]]:
    ids = {s.id for s in pack.sources}
    facts: List[Dict[str, Any]] = []
    blocks = _chunks(pack, SOURCE_CHARS_PER_REQUEST, MAX_SOURCE_CHARS)
    per = max(12, max_facts // max(1, len(blocks)))
    for block in blocks[:3]:
        data = llm.json(_prompt("facts", subject=pack.topic.subject, kind=pack.topic.kind, max_facts=per, focus=FOCUS[pack.topic.kind], sources=block),
                        system=_system(), temperature=0.2, role="fast", label="facts")
        for item in _as_list(data, "facts"):
            if not isinstance(item, dict) or not str(item.get("text", "")).strip():
                continue
            sids = [i for i in (item.get("source_ids") or []) if i in ids]
            if not sids:
                continue
            kind = item.get("kind") if item.get("kind") in ("fact", "opinion", "prediction", "possibility") else "fact"
            facts.append({"text": str(item["text"]).strip(), "kind": kind, "who": str(item.get("who", "") or ""),
                          "source_ids": sids, "date": str(item.get("date", "") or "")})
    for n, f in enumerate(facts[:max_facts + 20]):
        f["id"] = "F%d" % (n + 1)
    return facts[:max_facts + 20]


def _fmt_facts(facts: List[Dict[str, Any]]) -> str:
    return "\n".join("%s | %s | %s | %s | %s | %s" % (f["id"], f["kind"], f["who"] or "-", f["date"] or "-",
                                                    ",".join(f["source_ids"]), f["text"]) for f in facts)


def _n_segments(cfg: Any, language: str) -> int:
    words = checks.target_words(cfg, language)
    return max(38, min(60, int(round(words / 30.0))))


def _parse_day(text: str) -> Optional[dt.date]:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", text or "")
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
    except ValueError:
        return None


def has_recent_news(cfg: Any, pack: ResearchPack, today: Optional[dt.date] = None) -> bool:
    """True when the pack holds news published in the last `writing.latest_news_days` days (default 30) that is about the
    subject itself: its name (or surname) appears in the title or the opening of the article."""
    today = today or dt.date.today()
    days = int(cfg.get("writing.latest_news_days", 30))
    parts = [p.lower() for p in re.findall(r"[A-Za-z][A-Za-z.'-]{2,}", pack.topic.subject)]
    if not parts:
        return False
    for s in pack.sources:
        when = _parse_day(s.published)
        if s.kind != "news" or when is None or not (0 <= (today - when).days <= days):
            continue
        head = ((s.title or "") + " " + (s.text or "")[:600]).lower()
        if pack.topic.subject.lower() in head or parts[-1] in head:
            return True
    return False


def arc_for(cfg: Any, pack: ResearchPack, evergreen: bool = False) -> str:
    """The story arc for this kind. The 'latest developments' beat stays only for a documentary whose pack has recent news
    about the subject's own business, and never in an evergreen script."""
    arc = (PROMPTS / ("arc_%s.txt" % pack.topic.kind)).read_text(encoding="utf-8")
    keep = (not evergreen) and has_recent_news(cfg, pack)
    if keep:
        return arc.replace("<latest>", "").replace("</latest>", "")
    return re.sub(r"<latest>.*?</latest>\s*", "", arc, flags=re.S)


def build_outline(cfg: Any, llm: Any, pack: ResearchPack, facts: List[Dict[str, Any]], n_segments: int, evergreen: bool = False) -> List[Dict[str, Any]]:
    arc = arc_for(cfg, pack, evergreen)
    prompt = _prompt("outline", subject=pack.topic.subject, kind=pack.topic.kind, language=LANG_NAME[pack.topic.language],
                     n_segments=n_segments, arc=arc, facts=_fmt_facts(facts), legend=_legend(pack),
                     topic_focus=("how this person built their wealth" if pack.topic.kind == "documentary" else "the opportunity and what an ordinary person can do"))
    data = llm.json(prompt, system=_system(), temperature=0.3, label="outline", max_output_tokens=8192)
    beats = []
    for b in _as_list(data, "beats", "outline"):
        if not isinstance(b, dict):
            continue
        sec = b.get("section") if b.get("section") in SECTIONS else "body"
        beats.append({"section": sec, "purpose": str(b.get("purpose", "")), "fact_ids": [str(x) for x in b.get("fact_ids", []) or []],
                      "claim_kind": b.get("claim_kind") if b.get("claim_kind") in CLAIM_KINDS else "fact",
                      "segments": max(1, min(4, int(b.get("segments", 1) or 1)))})
    if not beats:
        _debug(llm, "outline-unusable", prompt, data, "no beats could be read from the outline reply")
        raise LLMError("The model returned no usable outline", api_wide=False)
    beats.sort(key=lambda b: SECTIONS.index(b["section"]))  # keeps the required section order
    _ensure_sections(beats, pack.topic.kind)
    if pack.topic.kind == "opportunity":  # practical steps are the point of an opportunity video: at least three lesson segments
        lessons = [b for b in beats if b["section"] == "lessons"]
        if sum(b["segments"] for b in lessons) < 3:
            lessons[0]["segments"] += 3 - sum(b["segments"] for b in lessons)
            lessons[0]["claim_kind"] = "lesson"
    _scale(beats, n_segments)
    used = set()
    for b in beats:  # a fact is told once; only the hook may preview a fact the story tells later
        b["fact_ids"] = [f for f in b["fact_ids"] if f not in used]
        if b["section"] != "hook":
            used.update(b["fact_ids"])
    if beats[0]["section"] != "hook":
        beats.insert(0, {"section": "hook", "purpose": "Open with the most striking sourced fact", "fact_ids": beats[0]["fact_ids"][:1],
                         "claim_kind": "fact", "segments": 1})
    if beats[-1]["section"] != "conclusion":
        beats.append({"section": "conclusion", "purpose": "A meaningful closing thought", "fact_ids": [], "claim_kind": "lesson", "segments": 1})
    return beats


def _ensure_sections(beats: List[Dict[str, Any]], kind: str) -> None:
    """A video must have lessons and risks (and intro/body) whatever the model planned."""
    have = {b["section"] for b in beats}
    defaults = {
        "hook": ("Open with the most striking true moment or number, then pose the question the video answers", "fact", 2),
        "intro": ("Who or what this is about and why it matters, in plain words", "fact", 2),
        "body": ("The key developments, in cause-and-effect order", "fact", 6),
        "lessons": ("Practical takeaways an ordinary viewer can apply, drawn from the facts already told", "lesson", 3),
        "risks": ("Honest risks, uncertainties and what is still unknown, using sourced facts", "fact", 3),
        "conclusion": ("A meaningful closing thought that answers the opening question", "lesson", 1),
    }
    for sec, (purpose, claim, n) in defaults.items():
        if sec not in have:
            beats.append({"section": sec, "purpose": purpose, "fact_ids": [], "claim_kind": claim, "segments": n})
    beats.sort(key=lambda b: SECTIONS.index(b["section"]))


def _scale(beats: List[Dict[str, Any]], n_segments: int) -> None:
    """Shrink the biggest beats until the plan fits the target length; the hook stays at 2 segments."""
    for b in beats:
        if b["section"] == "hook":
            b["segments"] = min(b["segments"], 2)
    while sum(b["segments"] for b in beats) > n_segments:
        big = max((b for b in beats if b["segments"] > 1 and b["section"] not in ("hook", "conclusion")
                   and (b["section"] != "lessons" or b["segments"] > 3)), key=lambda b: b["segments"], default=None)
        if big is None:
            break
        big["segments"] -= 1


def _words_up_to(text: str, limit: int) -> str:
    """At most `limit` characters, cut at a word boundary (never inside a word or a Devanagari syllable)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut or text[:limit]


def _clean_segment(raw: Dict[str, Any], section: str, valid_ids: set, entities_default: List[str]) -> Optional[Segment]:
    narration = " ".join(str(raw.get("narration", "")).split())
    if not narration:
        return None
    kind = raw.get("claim_kind") if raw.get("claim_kind") in CLAIM_KINDS else "fact"
    vk = raw.get("visual_kind") if raw.get("visual_kind") in VISUAL_KINDS else "concept"
    sids = [i for i in (raw.get("source_ids") or []) if i in valid_ids]
    ents = [str(e) for e in (raw.get("entities") or []) if str(e).isascii()] or list(entities_default)
    query = str(raw.get("visual_query", "")).strip()
    if not query or not query.isascii():
        query = (ents[0] if ents else "business") + " " + vk
    card = raw.get("card") if isinstance(raw.get("card"), dict) else None
    on_screen = " ".join(str(raw.get("on_screen", "")).split()) or _words_up_to(re.split(r"[.!?\u0964]", narration)[0], 40)
    return Segment(index=0, section=section, narration=narration, on_screen=on_screen, claim_kind=kind,
                   source_ids=sids, visual_kind=vk, visual_query=query, entities=ents, card=card)


def _write_segments(cfg: Any, llm: Any, pack: ResearchPack, facts: List[Dict[str, Any]], beats: List[Dict[str, Any]], evergreen: bool = False) -> List[Segment]:
    lang = pack.topic.language
    valid = {s.id for s in pack.sources}
    by_id = {f["id"]: f for f in facts}
    total = sum(b["segments"] for b in beats)
    wps = int(round(checks.target_words(cfg, lang) / max(total, 1)))
    out: List[Segment] = []
    batch: List[Dict[str, Any]] = []
    batches: List[List[Dict[str, Any]]] = []
    count = 0
    for b in beats:
        batch.append(b)
        count += b["segments"]
        if count >= SEGMENT_BATCH:
            batches.append(batch)
            batch, count = [], 0
    if batch:
        batches.append(batch)
    for batch in batches:
        need = sum(b["segments"] for b in batch)
        fact_ids = []
        for b in batch:
            for fid in b["fact_ids"]:
                if fid in by_id and fid not in fact_ids:
                    fact_ids.append(fid)
        sub = [by_id[i] for i in fact_ids]
        if not sub or any(b["section"] in ("lessons", "risks") and not b["fact_ids"] for b in batch):
            sub = sub + [f for f in facts if f["id"] not in fact_ids][:25]
        beat_text = "\n".join("%d. section=%s, %d segment(s), claim_kind=%s, facts=%s: %s" % (
            n + 1, b["section"], b["segments"], b["claim_kind"], ",".join(b["fact_ids"]) or "-", b["purpose"]) for n, b in enumerate(batch))
        prev = "\n".join(s.narration for s in out[-3:]) or "(this is the start of the video)"
        if len(out) > 3:
            prev = ("ALREADY COVERED (do not retell any of it):\n" + "\n".join("- " + " ".join(s.narration.split()[:16]) for s in out[:-3])
                    + "\n\nLAST SEGMENTS:\n" + prev)
        prompt = _prompt("segments", kind=pack.topic.kind, subject=pack.topic.subject, language_name=LANG_NAME[lang],
                         language_rules=LANG_RULES[lang], time_rules=TIME_RULES[evergreen], words_per_segment=wps, previous=prev, beats=beat_text,
                         facts=_fmt_facts(sub), legend=_legend(pack))
        data = llm.json(prompt, system=_system(), temperature=0.5, max_output_tokens=16000, label="segments")
        raws = [r for r in _as_list(data, "segments") if isinstance(r, dict)]
        beat_plan = [b for b in batch for _ in range(b["segments"])]
        for n, raw in enumerate(raws):
            beat = beat_plan[min(n, len(beat_plan) - 1)]
            try:
                beat_no = int(raw.get("beat"))
                if 1 <= beat_no <= len(batch):
                    beat = batch[beat_no - 1]
            except (TypeError, ValueError):
                pass
            seg = _clean_segment(raw, beat["section"], valid, [pack.topic.subject])
            if seg:
                if not seg.source_ids and seg.claim_kind != "lesson":  # the writer forgot the codes: the beat's own facts are the sources
                    sids = []  # type: List[str]
                    for fid in beat["fact_ids"]:
                        for sid in (by_id.get(fid) or {}).get("source_ids", []):
                            if sid not in sids:
                                sids.append(sid)
                    seg.source_ids = sids[:3]
                out.append(seg)
        if len(raws) < need * 0.6:
            log.warning("Model wrote %d of %d requested segments", len(raws), need)
            _debug(llm, "segments-short", prompt, data, "%d of %d segments" % (len(raws), need))
    for i, s in enumerate(out):
        s.index = i
    return out


def _digest(segs: List[Segment]) -> str:
    return "\n".join("%d: %s" % (s.index, " ".join(s.narration.split()[:14])) for s in segs)


def _write_meta(cfg: Any, llm: Any, pack: ResearchPack, segs: List[Segment]) -> Dict[str, Any]:
    lang = pack.topic.language
    data = llm.json(_prompt("meta", language_name=LANG_NAME[lang], kind=pack.topic.kind, subject=pack.topic.subject,
                            meta_rules=META_RULES[lang], title_rule=TITLE_RULE[pack.topic.kind].replace("{{SUBJECT}}", pack.topic.subject),
                            digest=_digest(segs)), system=_system(), temperature=0.4, label="meta")  # title quality matters: text chain, not the lite models
    if isinstance(data, list) and data:
        data = data[0]
    data = data if isinstance(data, dict) else {}
    desc = str(data.get("description", "")).strip()
    return {"title": " ".join(str(data.get("title", "")).split()), "description": desc,
            "tags": [str(t).strip() for t in (data.get("tags") or []) if str(t).strip()][:15],
            "thumbnail_text": " ".join(str(data.get("thumbnail_text", "")).split())}


def _budget_left(llm: Any) -> Optional[int]:
    budget = getattr(llm, "req_budget", None)
    return budget.left() if budget is not None else None


def _log_requests(llm: Any, where: str) -> None:
    logger = getattr(llm, "log_summary", None)
    if logger:
        logger("LLM requests after %s" % where)


def write_script(cfg: Any, llm: Any, pack: ResearchPack, evergreen: bool = False) -> Script:
    """Write one script. `evergreen=True` is for spare scripts that may be published up to three weeks later: no 'latest
    developments' beat, every time reference an absolute date; the flag is kept in Topic.reason so that review() and
    revise() apply the matching check later (see checks.mark_evergreen)."""
    if _is_mock(cfg, llm):
        from .fixtures import build_fixture
        script = build_fixture(cfg, pack)
        if evergreen:
            script.topic = copy.deepcopy(script.topic)  # the caller's pack keeps its own, unmarked topic
            checks.mark_evergreen(script)
        return script
    need = int(cfg.get("llm.min_requests_per_subject", 0) or 0)
    left = _budget_left(llm)
    if need and left is not None and left < need:
        raise LLMError("Only %d LLM requests are left in this run's ceiling; a subject needs about %d. Stopping so a later slot retries." % (left, need),
                       api_wide=True)
    topic = pack.topic
    facts = extract_facts(cfg, llm, pack)
    if len(facts) < 8:
        raise LLMError("Only %d sourced facts could be extracted; not enough to write a video" % len(facts), api_wide=False)
    beats = build_outline(cfg, llm, pack, facts, _n_segments(cfg, topic.language), evergreen=evergreen)
    segs = _write_segments(cfg, llm, pack, facts, beats, evergreen=evergreen)
    if not segs:
        raise LLMError("The model wrote no segments", api_wide=False)
    draft = Script(topic=topic, language=topic.language, title="", description="", segments=segs)
    target = checks.target_words(cfg, topic.language)
    for _ in range(2):  # too short: ask for new sourced segments, never padding
        if draft.word_count() >= 0.9 * target:
            break
        log.info("Draft is %d words, target %d; asking for more real content", draft.word_count(), target)
        before = len(draft.segments)
        draft = _extend(cfg, llm, draft, pack, int(target - draft.word_count()), evergreen=evergreen)
        _reindex(draft.segments)
        if len(draft.segments) == before:
            break
    _ensure_structure(draft)
    _ensure_disclaimer(draft)
    _shorten_hook(cfg, llm, draft)
    _trim_hook(draft)
    excess = draft.word_count() - 1.1 * checks.target_words(cfg, topic.language)
    if excess > 0:
        log.info("Draft is %d words, %d over the target; cutting the least valuable segments", draft.word_count(), excess)
        draft = _cut(draft, int(excess))
    segs = _reindex(draft.segments)
    meta = _write_meta(cfg, llm, pack, segs)
    script = Script(topic=topic, language=topic.language, title=meta["title"], description=meta["description"],
                    tags=meta["tags"], segments=segs, thumbnail_text=meta["thumbnail_text"])
    for line in metalib.fix_meta(script, pack):
        log.info("metadata: %s", line)
    _ensure_meta_numbers(script, pack)
    if evergreen:
        script.topic = copy.deepcopy(script.topic)
        checks.mark_evergreen(script)
    _log_requests(llm, "write_script (%d segments, %d words)" % (len(segs), script.word_count()))
    return script


def _ensure_structure(script: Script) -> None:
    """Required sections are restored in code where that is honest: a missing conclusion becomes the last segment, a missing
    hook the first one, a missing intro the first body segment (what is told right after the hook is the introduction), and
    sections are put back in order. A missing lessons or risks section cannot be invented."""
    segs = script.segments
    if not segs:
        return
    have = {s.section for s in segs}
    if "hook" not in have and len(segs) > 4:
        segs[0].section = "hook"
    if "conclusion" not in have and len(segs) > 4:
        segs[-1].section = "conclusion"
    body = [s for s in segs if s.section == "body"]
    if "intro" not in {s.section for s in segs} and len(body) > 4:
        body[0].section = "intro"
    order = [SECTIONS.index(s.section) for s in segs if s.section in SECTIONS]
    if order != sorted(order):
        segs.sort(key=lambda s: SECTIONS.index(s.section) if s.section in SECTIONS else 2)  # stable: story order inside a section stays
    _reindex(segs)


def _trim_hook(script: Script, limit: int = 75, max_words: int = 65) -> bool:
    """Deterministic fallback for a hook over the limit: keep whole sentences from the start, up to max_words."""
    hook = [s for s in script.segments if s.section == "hook"]
    if not hook or sum(len(s.narration.split()) for s in hook) <= limit:
        return False
    budget = max_words
    kept_any = False
    for seg in hook:
        keep = []
        for sent in rules.sentences(seg.narration):
            n = len(sent.split())
            if n <= budget or not kept_any and not keep:
                keep.append(sent)
                budget -= n
                kept_any = True
        if keep and sum(len(x.split()) for x in keep) >= 8:
            seg.narration = " ".join(keep)
        elif budget <= 0:
            seg.narration = ""
    script.segments = [s for s in script.segments if s.narration.strip()]
    if not any(s.section == "hook" for s in script.segments):
        return False
    _reindex(script.segments)
    return True


# ------------------------------------------------------------------ review

def _cited_sources(pack: ResearchPack, segs: List[Segment]) -> str:
    ids: List[str] = []
    for s in segs:
        for i in s.source_ids:
            if i not in ids:
                ids.append(i)
    return "\n\n".join(_fmt_source(pack.source(i), REVIEW_SOURCE_CHARS) for i in ids if pack.source(i)) or "(no sources cited)"


def _cache(llm: Any) -> Dict[str, Any]:
    """Review results are remembered on the LLM object for the run: a segment or narration that was judged once is not
    sent again (the final review after the voice step, or a review of an unchanged script, costs no request)."""
    c = getattr(llm, "_wd_cache", None)
    if not isinstance(c, dict):
        c = {"claims": {}, "overall": {}, "rounds": {}, "models": {}, "overall_model": {}, "sentences": {}}
        try:
            setattr(llm, "_wd_cache", c)
        except Exception:  # noqa: BLE001  (objects that refuse attributes simply do not cache)
            pass
    return c


def _hash(*parts: Any) -> str:
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def _ckey(s: Segment, pack: ResearchPack) -> str:
    return _hash(s.narration, s.claim_kind, ",".join(s.source_ids), ",".join(str(len(pack.source(i).text or "")) if pack.source(i) else "0" for i in s.source_ids))


def _skey(seg: Segment, sentence: str, pack: ResearchPack) -> str:
    """One sentence as the sentence-by-sentence check judged it: its words, its kind of claim and the sources it cites."""
    return _hash(_norm(sentence), seg.claim_kind, ",".join(seg.source_ids),
                 ",".join(str(len(pack.source(i).text or "")) if pack.source(i) else "0" for i in seg.source_ids))


def _sentences_clean(llm: Any, seg: Segment, pack: ResearchPack) -> bool:
    """Every sentence of this segment already has a clean verdict of its own (from the light reviewers' sentence check), so
    the segment needs no new request: this is what is left of a segment after its unsupported sentences were cut."""
    clean = _cache(llm).get("sentences") or {}
    sents = rules.sentences(seg.narration) or [seg.narration]
    return bool(clean) and all(_skey(seg, x, pack) in clean for x in sents)


def _claim_line(s: Segment) -> str:
    return "[%d] claim_kind=%s sources=%s :: %s" % (s.index, s.claim_kind, ",".join(s.source_ids) or "-", s.narration)


META_INDEX = 1000000   # pseudo segment number of the "title and description" item in the claim check
_ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")
_RETRY_NOTE = ("\n\nYour previous reply could not be used. Reply with ONLY the JSON object {\"unsupported\": [...], \"checked\": [...]}: "
               "\"checked\" is the LAST key and lists the number of EVERY segment you checked; each unsupported item copies its sentence "
               "exactly from the narration.")


def _norm(text: Any) -> str:
    """Comparable form of a sentence: NFC, zero-width characters and whitespace collapsed, case-folded, edge punctuation trimmed."""
    t = _ZERO_WIDTH.sub("", unicodedata.normalize("NFC", str(text))).casefold()
    return " ".join(t.split()).strip(" .\u0964\"'\u201c\u201d\u2018\u2019!?,;:")


def _tokens(text: Any) -> set:
    return set(rules.words(_norm(text)))


def _locate(sentence: str, part: List[Segment], number: Optional[int]) -> Optional[Any]:
    """Find the flagged sentence in the batch: (segment, the narration's own sentence or None when only the number could place it)."""
    need = _norm(sentence)
    if not need:
        return None
    by_num = next((s for s in part if s.index == number), None)
    want = _tokens(sentence)
    exact, inside, best = [], [], (0.0, None, None)
    for seg in part:
        for sent in rules.sentences(seg.narration) or [seg.narration]:
            ns = _norm(sent)
            if ns and need in ns:
                exact.append((seg, sent))
                continue
            if len(ns) >= 12 and ns in need:
                inside.append((seg, sent))  # the reviewer quoted more than this sentence
                continue
            toks = _tokens(sent)
            if want and toks:
                score = len(want & toks) / float(len(want | toks))
                if score > best[0]:
                    best = (score, seg, sent)
    if exact:
        return next((e for e in exact if e[0] is by_num), exact[0])
    if inside:  # a quote spanning several sentences of one segment cannot be cut sentence by sentence: the whole segment is flagged
        seg = next((i[0] for i in inside if i[0] is by_num), inside[0][0])
        mine = [i for i in inside if i[0] is seg]
        return (seg, mine[0][1]) if len(mine) == 1 else (seg, None)
    if best[1] is not None and best[0] >= 0.5 and len(want) >= 3:
        return best[1], best[2]
    if by_num is not None:
        return by_num, None
    return None


def _parse_verdict(data: Any, part: List[Segment]) -> Optional[Dict[int, List[Any]]]:
    """A usable claim-check reply: an object with a list under "unsupported" and, written last, a "checked" list that covers every
    segment of the batch. Every flagged item must be placed in a segment. None = unusable (partial, truncated or malformed)."""
    if not isinstance(data, dict) or not isinstance(data.get("unsupported"), list) or not isinstance(data.get("checked"), list):
        return None
    got = set()
    for c in data["checked"]:
        try:
            got.add(int(str(c).strip().strip("[]")))
        except ValueError:
            continue
    if not {s.index for s in part} <= got:
        return None
    res = {}  # type: Dict[int, List[Any]]
    for item in data["unsupported"]:
        if isinstance(item, str):
            sentence, reason, number = item.strip(), "", None
        elif isinstance(item, dict) and str(item.get("sentence", "")).strip():
            sentence, reason = str(item["sentence"]).strip(), str(item.get("reason", "")).strip()[:160]
            try:
                number = int(item.get("segment"))
            except (TypeError, ValueError):
                number = None
        else:
            return None
        found = _locate(sentence, part, number)
        if found is None:
            return None
        seg, actual = found
        res.setdefault(seg.index, []).append((actual or sentence, reason))
    return res


def _last_model(llm: Any, role: str) -> str:
    last = getattr(llm, "last_model", None)
    return str(last.get(role, "")) if isinstance(last, dict) else ""


def _has_light(llm: Any) -> bool:
    """Light reviewers are configured (llm.light_review_chain): they take over when no strong reviewer is usable."""
    chain = getattr(llm, "chain", None)
    if not callable(chain):
        return False
    try:
        return bool(chain("light_review"))
    except Exception:  # noqa: BLE001  (an LLM object without chains has no light reviewers)
        return False


def _to_light(llm: Any, exc: LLMError) -> bool:
    """The strong reviewers cannot answer at all (quota, outage; not the run's own ceiling) and light ones exist."""
    return bool(exc.api_wide) and "ceiling reached" not in str(exc) and _has_light(llm)


def _list_check(llm: Any, part: List[Segment], pack: ResearchPack) -> Dict[int, List[Any]]:
    """The strong reviewers' claim check of one batch: they list what is unsupported and confirm every segment they checked."""
    prompt = _prompt("review_claims", segments="\n".join(_claim_line(s) for s in part), sources=_cited_sources(pack, part))
    more = {"no_wait": True} if _has_light(llm) else {}  # with light reviewers behind them an overload is not sat out
    verdict, data = None, None
    for attempt in (0, 1):
        data = llm.json(prompt + (_RETRY_NOTE if attempt else ""), system=_system(), role="review", temperature=0.0, **more)
        verdict = _parse_verdict(data, part)
        if verdict is not None:
            break
    if verdict is None:
        _debug(llm, "claims-unusable", prompt, data, "the claim check reply was incomplete or could not be matched")
        raise LLMError("The reviewer's claim check was incomplete or could not be matched to the segments (asked twice)", api_wide=False)
    return verdict


_QUOTE_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_QUOTE_GAP = re.compile(r"\.{3,}|\u2026|\[\.\.\.\]")
_QUOTE_SENT = re.compile(r"(?<=[.!?\u0964])[\"'\u201d\u2019)]*\s+|\s*\n+\s*")
_EVIDENCE_RETRY = ("\n\nYour previous reply could not be used. Reply with ONLY the JSON object {\"verdicts\": [...]} that has one item, "
                   "with \"id\" and \"verdict\", for EVERY sentence id listed above.")
_VERDICTS = ("unsupported", "supported", "no_claim")  # the worst one wins when a sentence is answered twice


def _quote_tokens(text: Any) -> List[str]:
    return [w.casefold() for w in _QUOTE_WORD.findall(unicodedata.normalize("NFC", str(text)))]


def _quote_index(tokens: List[str]) -> Dict[str, List[int]]:
    index: Dict[str, List[int]] = {}
    for pos, w in enumerate(tokens):
        index.setdefault(w, []).append(pos)
    return index


def _stands(q: List[str], tokens: List[str], index: Dict[str, List[int]]) -> bool:
    """At least 80 percent of these words stand together in the sources, in a stretch a little longer than they are, and
    every number among them does. Fewer than four words prove nothing."""
    if len(q) < 4:
        return False
    want: Dict[str, int] = {}
    for w in q:
        want[w] = want.get(w, 0) + 1
    width = len(q) + 6
    starts = set()
    for w in sorted(want, key=len, reverse=True)[:4]:  # look only where the longest words occur
        for pos in index.get(w, ()):
            starts.update(range(max(0, pos - width), pos + 1))
    need = 0.8 * len(q)
    figures = [w for w in want if any(ch.isdigit() for ch in w)]
    for st in starts:
        seen: Dict[str, int] = {}
        hit = 0
        for w in tokens[st:st + width]:
            if seen.get(w, 0) < want.get(w, 0):
                seen[w] = seen.get(w, 0) + 1
                hit += 1
        if hit >= need and all(seen.get(w, 0) >= want[w] for w in figures):
            return True
    return False


def _quote_pieces(parts: List[str]) -> List[List[str]]:
    """The word lists of a quote's pieces; a piece of fewer than four words is judged together with the piece before it."""
    out: List[List[str]] = []
    for part in parts:
        q = _quote_tokens(part)
        if not q:
            continue
        if out and (len(q) < 4 or len(out[-1]) < 4):
            out[-1] = out[-1] + q
        else:
            out.append(q)
    return out


def _quote_in(quote: Any, tokens: List[str], index: Dict[str, List[int]]) -> bool:
    """The reviewer's quote really stands in the sources: at least 80 percent of its words, together, in a stretch of text a
    little longer than the quote (so a changed punctuation mark or a dropped word does not matter, a paraphrase or an
    invented quote does), and every number of the quote among them: a quote with another figure is not the source's.
    A reviewer often answers one sentence with two passages, joined by dots or simply one after the other (measured
    2027-01-02): then every piece must stand in the sources on its own."""
    text = str(quote)
    if _stands(_quote_tokens(text), tokens, index):
        return True
    for splitter in (_QUOTE_GAP, _QUOTE_SENT):
        pieces = _quote_pieces(splitter.split(text))
        if len(pieces) > 1 and all(_stands(q, tokens, index) for q in pieces):
            return True
    return False


def _parse_evidence(data: Any, ids: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A usable sentence check: a verdict for EVERY sentence id of the batch. None = unusable (a sentence left out, another shape)."""
    if not isinstance(data, dict) or not isinstance(data.get("verdicts"), list):
        return None
    got: Dict[str, Any] = {}
    for item in data["verdicts"]:
        if not isinstance(item, dict):
            return None
        sid = str(item.get("id", "")).strip().strip("[]")
        verdict = str(item.get("verdict", "")).strip().casefold().replace(" ", "_").replace("-", "_")
        if sid not in ids or verdict not in _VERDICTS:
            continue
        if sid in got and _VERDICTS.index(got[sid][0]) <= _VERDICTS.index(verdict):
            continue
        got[sid] = (verdict, str(item.get("quote") or ""), str(item.get("problem") or item.get("reason") or "").strip())
    return got if set(ids) <= set(got) else None


def _evidence_check(llm: Any, part: List[Segment], pack: ResearchPack) -> Dict[int, List[Any]]:
    """The light reviewers' claim check of one batch. They are too lenient when asked to list what is wrong (measured, see
    docs/GEMINI.md), so they answer for EVERY sentence: "supported" with a quote copied from the sources, "unsupported", or
    "no_claim". The code then looks every quote up in the source text. Unsupported = the reviewer says so, or its quote is
    not in the sources, or it calls a sentence with a figure "no claim". Fails closed like the list check."""
    sources = _cited_sources(pack, part)
    ids: Dict[str, Any] = {}
    lines: List[str] = []
    for s in part:
        for n, sent in enumerate(rules.sentences(s.narration) or [s.narration], 1):
            sid = "%d.%d" % (s.index, n)
            ids[sid] = (s, sent)
            lines.append("%s | %s | %s :: %s" % (sid, s.claim_kind, ",".join(s.source_ids) or "-", sent))
    hindi = any(re.search("[\u0900-\u097f]", sent) for _, sent in ids.values())
    prompt = _prompt("review_evidence", sources=sources, language_name=LANG_NAME["hi" if hindi else "en"], sentences="\n".join(lines))
    got, data = None, None
    for attempt in (0, 1):
        data = llm.json(prompt + (_EVIDENCE_RETRY if attempt else ""), system=_system(), role="light_review", temperature=0.0)
        got = _parse_evidence(data, ids)
        if got is not None:
            break
    if got is None:
        _debug(llm, "evidence-unusable", prompt, data, "the sentence check left sentences out or had another shape")
        raise LLMError("The light reviewer's sentence check was incomplete (asked twice)", api_wide=False)
    tokens = _quote_tokens(sources)
    index = _quote_index(tokens)
    clean = _cache(llm).setdefault("sentences", {})
    model = _last_model(llm, "review")
    res: Dict[int, List[Any]] = {}
    for sid, (seg, sent) in ids.items():
        verdict, quote, problem = got[sid]
        if verdict == "supported":
            if _quote_in(quote, tokens, index):
                clean[_skey(seg, sent, pack)] = model
                continue
            log.info("Light review, sentence %s: the quote given is not in the cited sources: %s", sid, quote[:240])
            reason = "the reviewer could not show where the cited sources say this"
        elif verdict == "no_claim":
            if not re.search(r"\d", sent):
                clean[_skey(seg, sent, pack)] = model
                continue
            reason = "a sentence with a figure needs a source"
        else:
            reason = problem or "not stated in the cited sources"
        res.setdefault(seg.index, []).append((sent, reason[:160]))
    return res


def _claim_check(llm: Any, segs: List[Segment], pack: ResearchPack) -> Dict[int, List[str]]:
    """Unsupported sentences per segment index. Strong reviewers get up to REVIEW_BATCH segments per request and list what
    is unsupported. When none of them is usable and light reviewers are configured, those finish the job with the
    sentence-by-sentence evidence check (EVIDENCE_BATCH segments per request). Fails closed: a batch is cached as clean only
    when the reply was complete and every flagged sentence was placed; an unusable reply is asked for once more and then
    raises a (not api-wide) LLMError, which becomes the blocking llm_review_completed check."""
    cache = _cache(llm)
    claims, models = cache["claims"], cache.setdefault("models", {})
    out: Dict[int, List[str]] = {}
    todo: List[Segment] = []
    for s in segs:
        key = _ckey(s, pack)
        if key in claims:
            if claims[key]:
                out[s.index] = [x[0] for x in claims[key]]
        elif _sentences_clean(llm, s, pack):
            claims[key] = []
            models[key] = cache["sentences"].get(_skey(s, (rules.sentences(s.narration) or [s.narration])[0], pack), "")
        else:
            todo.append(s)
    light = False
    pos = 0
    while pos < len(todo):
        part = todo[pos:pos + (EVIDENCE_BATCH if light else REVIEW_BATCH)]
        if light:
            verdict = _evidence_check(llm, part, pack)
        else:
            try:
                verdict = _list_check(llm, part, pack)
            except LLMError as exc:
                if not _to_light(llm, exc):
                    raise
                log.warning("No strong reviewer is usable (%s): the light reviewers check every sentence against a source quote",
                            str(exc)[:140])
                light = True
                continue
        model = _last_model(llm, "review")
        for s in part:
            key = _ckey(s, pack)
            claims[key] = verdict.get(s.index, [])
            models[key] = model
            if claims[key]:
                out[s.index] = [x[0] for x in claims[key]]
        pos += len(part)
    return out


def _claim_reasons(llm: Any, s: Segment, pack: ResearchPack) -> List[Any]:
    return _cache(llm)["claims"].get(_ckey(s, pack), [])


def _meta_item(script: Script) -> Optional[Segment]:
    """Title and description as one extra item of the claim check (its sources: the most cited ones of the script)."""
    if not (script.title.strip() or script.description.strip()):
        return None
    ids = [i for i, _ in Counter(i for s in script.segments for i in s.source_ids).most_common(6)]
    text = "TITLE: %s | DESCRIPTION: %s" % (script.title, script.description)
    return Segment(index=META_INDEX, section="body", narration=" ".join(text.split()), on_screen="metadata", claim_kind="fact",
                   source_ids=ids, visual_kind="concept", visual_query="metadata")


_SEG_REF = re.compile(r"segments? (\d+)", re.I)
_ADVICE_WORDS = re.compile(r"advice|prescriptive|recommend|सलाह|निर्देश", re.I)
DISCLAIMER_TALK = re.compile(r"disclaimer|not financial advice|general information|सामान्य जानकारी|वित्तीय सलाह|डिस्क्लेमर", re.I)


HOLISTIC = ("logical_flow", "usefulness", "no_filler", "predictions_distinguished")
_OVERALL_RETRY = ("\n\nYour previous reply could not be used. Reply with ONLY the JSON object that has all four keys "
                  "logical_flow, usefulness, no_filler and predictions_distinguished, each as {\"pass\": true or false, \"issues\": [...]}.")


def _overall_json(llm: Any, prompt: str) -> Any:
    """The overall review: the strong reviewers (an overload is waited out), and the light ones when none of them is usable."""
    try:
        return llm.json(prompt, system=_system(), role="review", temperature=0.0, max_output_tokens=4000)
    except LLMError as exc:
        if not _to_light(llm, exc):
            raise
        log.warning("No strong reviewer is usable for the overall review (%s): asking the light reviewers", str(exc)[:140])
        return llm.json(prompt, system=_system(), role="light_review", temperature=0.0, max_output_tokens=4000)


def _overall_usable(data: Any) -> bool:
    """A usable overall review judges all four criteria; anything less (empty object, other schema, cut-off reply) is unusable."""
    return isinstance(data, dict) and all(isinstance(data.get(n), dict) and "pass" in data[n] for n in HOLISTIC)


def _holistic_issues(raw: Any, script: Script, name: str) -> List[str]:
    """The reviewer's issues for one criterion, minus the ones the rules of this channel already settle: the spoken
    disclaimer and general practical guidance are REQUIRED content, so complaints about them are not issues."""
    res = raw if isinstance(raw, dict) else {}
    by_index = {s.index: s for s in script.segments}
    found = res.get("issues") or []
    if isinstance(found, (str, bytes)):
        found = [found]  # one issue, not one per character
    elif not isinstance(found, (list, tuple)):
        found = []
    keep = []
    for issue in [str(x) for x in found if str(x).strip()]:
        m = _SEG_REF.search(issue)
        seg = by_index.get(int(m.group(1))) if m else None
        if seg is not None and _looks_like_disclaimer(seg, script.language) and name in ("no_filler", "usefulness", "logical_flow", "predictions_distinguished"):
            continue
        if seg is None and DISCLAIMER_TALK.search(issue) and name in ("no_filler", "usefulness"):
            continue
        if name == "usefulness" and seg is not None and seg.claim_kind == "lesson" and _ADVICE_WORDS.search(issue):
            continue  # general guidance is required; no_personal_advice (deterministic) guards the real thing
        keep.append(issue)
    return keep


def llm_checks(cfg: Any, llm: Any, script: Script, pack: ResearchPack) -> List[Check]:
    out: List[Check] = []
    cache = _cache(llm)
    # A subjective criterion blocks only on many concrete issues, and the bar is the same in every round (a later review is never
    # weaker than the first). Predictions presented as facts are a hard rule of the channel: more than one issue blocks.
    block_above = int(cfg.get("writing.holistic_block_above", 3))
    limits = {"predictions_distinguished": 1}
    try:
        factual = [s for s in script.segments if not _is_code_line(s, script.language)]
        code_meta = metalib.is_fallback(script, pack)  # written by code from the subject and the kind: nothing to judge
        meta_seg = None if code_meta else _meta_item(script)
        checked = factual + ([meta_seg] if meta_seg is not None else [])
        bad = _claim_check(llm, checked, pack)
        meta_bad = bad.pop(META_INDEX, [])
        unsupported: List[str] = []
        by_index = {s.index: s for s in script.segments}
        for idx in sorted(bad):
            seg = by_index.get(idx)
            reasons = dict(_claim_reasons(llm, seg, pack)) if seg is not None else {}
            for sentence in bad[idx]:
                unsupported.append("segment %s: \"%s\" (%s)" % (idx, sentence, reasons.get(sentence, "")))
        out.append(Check("unsupported_claims", not unsupported, " || ".join(unsupported)[:12000]))
        if meta_seg is not None:
            out.append(Check("metadata_claims", not meta_bad, "title or description: " + " || ".join(meta_bad)[:500] if meta_bad else ""))
        elif code_meta:
            out.append(Check("metadata_claims", True, "claim-free title and description written by code"))
        narration = "\n".join("%d: %s" % (s.index, s.narration) for s in script.segments)
        okey = _hash(script.topic.kind, script.language, narration)
        if okey in cache["overall"]:
            data = cache["overall"][okey]
        else:
            oprompt = _prompt("review_overall", kind=script.topic.kind, subject=script.topic.subject,
                              language_name=LANG_NAME[script.language], narration=narration)
            data = None
            for attempt in (0, 1):  # an empty or partial answer is "not reviewed", never "passed"
                data = _overall_json(llm, oprompt + (_OVERALL_RETRY if attempt else ""))
                if _overall_usable(data):
                    break
            if not _overall_usable(data):
                _debug(llm, "overall-unusable", oprompt, data, "the overall review reply was incomplete")
                raise LLMError("The reviewer's overall review was incomplete (asked twice)", api_wide=False)
            cache["overall"][okey] = data
            cache.setdefault("overall_model", {})[okey] = _last_model(llm, "review")
        for name in HOLISTIC:
            res = data.get(name) or {}
            issues = _holistic_issues(res, script, name)
            ok = (bool(res.get("pass", True)) if isinstance(res, dict) else True) or not issues
            out.append(Check("llm_" + name, ok, "; ".join(issues)[:4000], blocking=len(issues) > limits.get(name, block_above)))
        who = {cache.get("models", {}).get(_ckey(s, pack), "") for s in checked}
        who.add(cache.get("overall_model", {}).get(okey, ""))
        who.discard("")
        out.append(Check("reviewed_by", True, ", ".join(sorted(who)) or "unknown", blocking=False))
    except LLMError as exc:
        if exc.api_wide:
            raise  # no usable reviewer (or the ceiling): never pass or fail a script without one, let a later slot retry
        out.append(Check("llm_review_completed", False, "The review model could not run: %s" % str(exc)[:300]))
    return out


def review(cfg: Any, llm: Any, script: Script, pack: ResearchPack, evergreen: Optional[bool] = None) -> QAReport:
    """Deterministic checks plus the AI review. `evergreen=None` reads the flag written by write_script(evergreen=True)."""
    ev = checks.is_evergreen(script) if evergreen is None else bool(evergreen)
    report = QAReport(checks=checks.all_deterministic(cfg, script, pack, evergreen=ev))
    if _is_mock(cfg, llm):
        report.checks.append(Check("llm_review_skipped_in_mock", True, "mock run", blocking=False))
        return report
    report.extend(llm_checks(cfg, llm, script, pack))
    _log_requests(llm, "review")
    return report


# ------------------------------------------------------------------ revise

def _reindex(segs: List[Segment]) -> List[Segment]:
    for i, s in enumerate(segs):
        s.index = i
    return segs


_REPEAT_WORDS = re.compile(r"repeat|redundan|restat|already (?:cover|stated|said|told|mention)|duplicate|same (?:fact|information)|rehash|दोहर|पहले (?:ही )?(?:बताया|कहा)", re.I)


def _flagged(report: QAReport) -> Dict[str, Dict[int, List[str]]]:
    """check name -> {segment index: [issue text]} for every failing (blocking) check, plus tolerated LLM notes."""
    found: Dict[str, Dict[int, List[str]]] = {}
    for c in report.checks:
        if c.passed:
            continue
        if not c.blocking and not c.name.startswith("llm_"):
            continue
        for part in re.split(r" \|\| |; (?=segment )|\.; (?=segment )", c.detail):
            m = re.search(r"segment (\d+)", part)
            if m:
                found.setdefault(c.name, {}).setdefault(int(m.group(1)), []).append(part.strip())
    return found


def _drop_sentence(seg: Segment, needle: str) -> bool:
    """Remove the sentence containing `needle` from seg; False if nothing sensible would remain."""
    sents = rules.sentences(seg.narration)
    key = _norm(needle)[:60]
    keep = [x for x in sents if key and key not in _norm(x)]
    if len(keep) == len(sents) or not keep or sum(len(x.split()) for x in keep) < 10:
        return False
    seg.narration = " ".join(keep)
    return True


def _drop_where(seg: Segment, bad: "Any") -> bool:
    """Remove every sentence for which bad(sentence) is true; False if nothing was bad or too little would remain."""
    sents = rules.sentences(seg.narration)
    keep = [x for x in sents if not bad(x)]
    if len(keep) == len(sents) or not keep or sum(len(x.split()) for x in keep) < 10:
        return False
    seg.narration = " ".join(keep)
    return True


def _sentence_with(seg: Segment, pattern: "re.Pattern") -> Optional[str]:
    for x in rules.sentences(seg.narration):
        if pattern.search(x):
            return x
    return None


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text[:1].isupper() and not text[:2].isupper() else text


def _fix_readable(seg: Segment, language: str) -> None:
    """Rewrite the forms the voice cannot read (the audio module speaks the rest)."""
    t = seg.narration
    t = re.sub(r"(?<=\d),(?=\d{2}\b)", "", t)
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)
    t = re.sub(r"(\d\.\d*?)0+\b", lambda m: m.group(1).rstrip(".") if m.group(1).endswith(".") else m.group(1), t)
    if language == "hi":
        t = re.sub(r"\b(\d{4})s\b", r"\1 के दशक", t)
        t = t.replace("&", " और ")
    else:
        t = t.replace("&", " and ")
    t = re.sub(r"\s*[/@#*=<>]\s*", " ", t)
    seg.narration = " ".join(t.split())


def _source_year(seg: Segment, pack: ResearchPack) -> str:
    for sid in seg.source_ids:
        src = pack.source(sid)
        m = re.match(r"(\d{4})", (src.published if src else "") or "")
        if m:
            return m.group(1)
    return ""


_PUBLISHERS_HI = {
    "reuters": "रॉयटर्स", "bloomberg": "ब्लूमबर्ग", "forbes": "फोर्ब्स", "financial times": "फाइनेंशियल टाइम्स", "wall street journal": "वॉल स्ट्रीट जर्नल",
    "new york times": "न्यूयॉर्क टाइम्स", "washington post": "वॉशिंगटन पोस्ट", "economic times": "इकनॉमिक टाइम्स", "times of india": "टाइम्स ऑफ इंडिया",
    "hindustan times": "हिंदुस्तान टाइम्स", "hindu": "द हिंदू", "business standard": "बिज़नेस स्टैंडर्ड", "mint": "मिंट", "livemint": "लाइवमिंट",
    "moneycontrol": "मनीकंट्रोल", "business insider": "बिज़नेस इनसाइडर", "the guardian": "द गार्जियन", "guardian": "द गार्जियन", "fortune": "फॉर्च्यून",
    "wikidata": "विकिडेटा", "wikipedia": "विकिपीडिया", "associated press": "एसोसिएटेड प्रेस", "techcrunch": "टेकक्रंच", "the verge": "द वर्ज",
}


def _publisher_name(src: Any, language: str) -> str:
    """The publisher's name as it may appear in the narration: Hindi narration has no Latin letters, so a Latin name is written
    in Devanagari only when it is a known brand or an acronym the voice module spells; otherwise "" (cannot be named)."""
    name = (getattr(src, "publisher", "") or "").strip()
    if not name or language != "hi" or not rules.LATIN.search(name):
        return name
    from ..audio import text as audio_text
    known = _PUBLISHERS_HI.get(re.sub(r"^the\s+", "", name.lower()).strip())
    if known:
        return known
    out = []
    for word in re.findall(r"[A-Za-z]+|[\u0900-\u097F]+", name):
        if rules.DEVANAGARI.search(word):
            out.append(word)
        elif word.lower() in audio_text._BRANDS_HI:
            out.append(audio_text._BRANDS_HI[word.lower()])
        elif word.isupper() and len(word) <= 5:
            out.append("".join(audio_text._LETTER_HI[c] for c in word))
        else:
            return ""
    return " ".join(out)


def _attribute(seg: Segment, pack: ResearchPack, language: str) -> bool:
    """Put the single cited source's publisher in front of the narration; False when it cannot be named."""
    src = pack.source(seg.source_ids[0]) if seg.source_ids else None
    name = _publisher_name(src, language) if src else ""
    if not name:
        return False
    seg.narration = ("%s के अनुसार, %s" % (name, seg.narration)) if language == "hi" else "According to %s, %s" % (name, _lower_first(seg.narration))
    return True


def _date_it(seg: Segment, pack: ResearchPack, language: str) -> bool:
    """A figure without a date is tied to the dated report that states it, which is always true: 'According to a <year> report by
    <publisher>, ...'. Without a publisher or a year nothing is guessed and the caller drops the sentence."""
    year = _source_year(seg, pack)
    src = next((pack.source(i) for i in seg.source_ids if pack.source(i) and pack.source(i).published.startswith(year)), None) if year else None
    name = _publisher_name(src, language) if src else ""
    if not year or not name or checks.YEAR.search(seg.narration):
        return False
    if language == "hi":
        seg.narration = "%s की %s की एक रिपोर्ट के अनुसार, %s" % (name, year, seg.narration)
    else:
        seg.narration = "According to a %s report by %s, %s" % (year, name, _lower_first(seg.narration))
    return True


# Claim-free lines that replace a hook or conclusion segment whose unsupported content cannot be cut out (it may not be deleted: the
# video needs a hook and a conclusion). They state no fact, name nothing and contain no Latin letter or digit.
NEUTRAL = {
    "hook": {"en": ["What did it take to get here, and what can an ordinary person learn from it?",
                    "Let us follow the story as the published sources tell it, step by step."],
             "hi": ["यह सब कैसे हुआ, और एक आम इंसान इस कहानी से क्या सीख सकता है?",
                    "आइए उपलब्ध स्रोतों के आधार पर इस कहानी को एक-एक कदम करके समझते हैं।"]},
    "conclusion": {"en": ["The sources tell a story worth understanding, and the honest lesson is to keep both its promise and its limits in mind.",
                          "Whatever the numbers show, good decisions come from understanding the facts, the risks and your own situation."],
                   "hi": ["स्रोत एक ऐसी कहानी बताते हैं जिसे समझना ज़रूरी है, और सही सीख यही है कि इसकी संभावनाओं और सीमाओं दोनों को याद रखा जाए।",
                          "आंकड़े जो भी कहें, अच्छे फ़ैसले तथ्यों, जोखिमों और अपनी स्थिति को समझने से ही आते हैं।"]},
}


def _neutralise(seg: Segment, script: Script) -> bool:
    """Replace the narration of a protected (hook or conclusion) segment by a claim-free line not yet used in the script."""
    lines = NEUTRAL.get(seg.section, {}).get(script.language, [])
    used = {x.narration for x in script.segments}
    line = next((l for l in lines if l not in used), None)
    if line is None:
        return False
    seg.narration, seg.claim_kind, seg.source_ids, seg.card = line, "lesson", [], None
    return True


def _removable(seg: Segment, script: Script, drop: set) -> bool:
    """A segment the video can lose: not the hook, the conclusion or the disclaimer, not the last segment of its section, and not
    one of the last three practical steps of an opportunity video (blocking checks need those)."""
    if _protected(seg, script):
        return False
    left = [x for x in script.segments if x.index not in drop]
    if sum(1 for x in left if x.section == seg.section) <= 1:
        return False
    steps = lambda x: x.section == "lessons" and x.claim_kind == "lesson"  # noqa: E731
    return not (script.topic.kind == "opportunity" and steps(seg) and sum(1 for x in left if steps(x)) <= 3)


def _last_of_section(seg: Segment, script: Script, drop: set) -> bool:
    """True when `seg` is the only segment left of a section that code cannot restore (a missing hook, intro or conclusion is
    rebuilt by _ensure_structure; lessons, risks and body are not). Removing it would cost the whole subject."""
    return seg.section in ("lessons", "risks", "body") and \
        sum(1 for x in script.segments if x.section == seg.section and x.index not in drop) <= 1


def _repair(script: Script, pack: ResearchPack, flagged: Dict[str, Dict[int, List[str]]], strict: bool = False,
            blocking: Any = ()) -> List[str]:
    """Deterministic repair: fix what can be fixed exactly, delete what cannot be verified. Deleting an unsupported or
    unreadable sentence is always safe; a whole segment goes only when nothing sensible remains of it.

    `strict` is for a second or later repair of the same script. A segment the reviewer still calls unsupported goes as a whole
    (cutting one more sentence would only hand the reviewer a new text to object to), and so does a segment named by a criterion
    that blocks (`blocking`: the names of the failing blocking checks) when the video can lose it. Every round therefore leaves
    less that can be rejected, and the review that follows still judges whatever is left in full."""
    log_lines: List[str] = []
    by_index = {s.index: s for s in script.segments}
    drop = set()
    valid = {s.id for s in pack.sources}
    lang = script.language

    def remove(idx: int, why: str, neutral: bool = True) -> None:
        seg = by_index.get(idx)
        if seg is None:
            return
        # The hook and the conclusion may lose a segment only while another one of the same section remains; the last one is
        # replaced by a claim-free line instead, so the subject survives.
        same = [x for x in script.segments if x.section == seg.section and x.index not in drop]
        if seg.section in ("hook", "conclusion") and len(same) < 2:
            if neutral and _neutralise(seg, script):
                log_lines.append("replaced %s segment %d by a claim-free line (%s)" % (seg.section, idx, why))
            return
        if _last_of_section(seg, script, drop):
            log_lines.append("kept segment %d, the last of its section (%s); the review decides" % (idx, why))
            return
        drop.add(idx)
        log_lines.append("removed segment %d (%s)" % (idx, why))

    for idx, items in flagged.get("unsupported_claims", {}).items():
        seg = by_index.get(idx)
        if seg is None:
            continue
        if strict and not _last_of_section(seg, script, drop):
            remove(idx, "unsupported claim again after a repair")
            continue
        for item in items:
            m = re.search(r'"(.*?)" \(', item) or re.search(r'"(.*)"', item)
            if not (m and _drop_sentence(seg, m.group(1))):
                remove(idx, "unsupported claim")
                break
            log_lines.append("removed unsupported sentence from segment %d" % idx)
    for name in ("language_script", "numbers_readable_by_voice", "numbers_match_sources", "single_source_figures_attributed", "figures_carry_dates",
                 "predictions_are_hedged", "no_promises_or_guarantees", "no_personal_advice", "lessons_are_general", "evergreen_absolute_dates",
                 "segment_fields_valid", "claims_have_valid_sources"):
        for idx, items in flagged.get(name, {}).items():
            seg = by_index.get(idx)
            if seg is None or idx in drop:
                continue
            if name == "claims_have_valid_sources":
                seg.source_ids = [i for i in seg.source_ids if i in valid]
                if seg.claim_kind in ("fact", "opinion", "prediction", "possibility") and not seg.source_ids:
                    remove(idx, "no valid source")
            elif name == "segment_fields_valid":
                if not seg.visual_query.isascii() or not seg.visual_query.strip():
                    seg.visual_query = (seg.entities[0] if seg.entities else script.topic.subject).encode("ascii", "ignore").decode() or "business"
                if any(not e.isascii() for e in seg.entities):
                    seg.entities = [e for e in seg.entities if e.isascii()]
                if not seg.on_screen.strip():
                    seg.on_screen = " ".join(seg.narration.split()[:4])
                if seg.claim_kind not in CLAIM_KINDS:
                    seg.claim_kind = "fact"
                if seg.visual_kind not in VISUAL_KINDS:
                    seg.visual_kind = "concept"
                if seg.card is not None and not checks.segment_fields(Script(topic=script.topic, language=script.language, title="t", description="d",
                                                                              segments=[seg])).passed:
                    seg.card = None
                n = len(seg.narration.split())
                if n < 8 or n > 80:
                    remove(idx, "narration length", neutral=False)
            elif name == "numbers_readable_by_voice":
                _fix_readable(seg, lang)
                if not checks.tts_friendly(Script(topic=script.topic, language=lang, title="t", description="d", segments=[seg])).passed:
                    remove(idx, name)
            elif name == "numbers_match_sources":
                if not _drop_where(seg, lambda x: checks.sentence_numbers_unsupported(x, seg, pack)):
                    remove(idx, "a number is not in the cited source")
                else:
                    log_lines.append("removed sentence with an unsupported number from segment %d" % idx)
            elif name == "single_source_figures_attributed":
                if _attribute(seg, pack, lang):
                    log_lines.append("attributed the figure in segment %d to its source" % idx)
                elif _drop_where(seg, lambda x: bool(checks._FIGURE_ANY.search(checks._NAME_WITH_DIGITS.sub(" ", x)))):
                    log_lines.append("removed the unattributed figure sentence from segment %d (the publisher cannot be named)" % idx)
                else:
                    remove(idx, name)
            elif name == "figures_carry_dates":
                if _date_it(seg, pack, lang):
                    log_lines.append("dated the figure in segment %d with its source's year" % idx)
                elif not _drop_where(seg, lambda x: bool(checks.CURRENCY_FIGURE.search(x)) and not checks.YEAR.search(x)):
                    remove(idx, name)
            elif name == "language_script":
                if not _drop_where(seg, lambda x: bool(rules.LATIN.search(x)) if lang == "hi" else bool(rules.DEVANAGARI.search(x))):
                    remove(idx, name)
            elif name == "no_promises_or_guarantees":
                hit = None
                for pat in rules.PROMISE_EN + rules.PROMISE_HI:
                    hit = _sentence_with(seg, re.compile(pat, re.I))
                    if hit:
                        break
                if not (hit and _drop_sentence(seg, hit)):
                    remove(idx, name)
            elif name == "no_personal_advice":
                pats = [re.compile(p, re.I) for p in (rules.ADVICE_HI if lang == "hi" else rules.ADVICE_EN)]
                if not _drop_where(seg, lambda x: any(p.search(x) for p in pats)):
                    remove(idx, name)
            elif name == "evergreen_absolute_dates":
                pat = rules.RELATIVE_TIME_HI if lang == "hi" else rules.RELATIVE_TIME_EN
                if not _drop_where(seg, lambda x: bool(pat.search(x)) and not rules.ABSOLUTE_DATE.search(x)):
                    remove(idx, name)
            elif name == "lessons_are_general":
                names = [t for e in pack.entities if e.get("type") in ("person", "company") for t in re.findall(r"[A-Z][A-Za-z]{3,}", e.get("name", ""))]
                if not _drop_where(seg, lambda x: any(re.search(r"\b%s\b" % re.escape(n), x) for n in names)):
                    remove(idx, name)
            else:
                remove(idx, name)
    for idx, items in flagged.get("no_repetition_or_filler", {}).items():
        seg = by_index.get(idx)
        if seg is not None and idx not in drop and any("filler phrase" in i for i in items):
            fillers = rules.FILLER_HI if lang == "hi" else rules.FILLER_EN
            if _drop_where(seg, lambda x: any(f in x.lower() for f in fillers)):
                continue
        remove(idx, "repetition or filler", neutral=False)
    cue = rules.PREDICTION_HI if lang == "hi" else rules.PREDICTION_EN
    hedges = rules.HEDGE_HI if lang == "hi" else rules.HEDGE_EN
    for idx in flagged.get("llm_predictions_distinguished", {}):
        seg = by_index.get(idx)
        if seg is None or idx in drop:
            continue
        if _drop_where(seg, lambda x: bool(cue.search(x)) and not any(h in x.lower() for h in hedges)):
            log_lines.append("removed unhedged prediction from segment %d" % idx)
        else:
            remove(idx, "reviewer: prediction or possibility told as fact")
    spare = max(3, len(script.segments) // 6)  # body segments that may be cut for breaking the story
    for name in ("llm_logical_flow", "llm_no_filler", "llm_usefulness", "llm_predictions_distinguished"):
        for idx, items in flagged.get(name, {}).items():
            seg = by_index.get(idx)
            if any(_REPEAT_WORDS.search(i) for i in items):
                remove(idx, "reviewer: repeats earlier content", neutral=False)
            elif seg is None or idx in drop or spare <= 0:
                continue
            elif name in ("llm_logical_flow", "llm_no_filler") and seg.section == "body":
                remove(idx, "reviewer: breaks the story", neutral=False)
                spare -= 1
            elif strict and name in blocking and _removable(seg, script, drop):
                remove(idx, "reviewer: %s" % name[4:].replace("_", " "), neutral=False)
                spare -= 1
    script.segments = [x for x in script.segments if x.index not in drop]
    return log_lines


def _is_disclaimer(seg: Segment, language: str) -> bool:
    """Only the line this code inserts itself skips the claim check; any other text, whatever it says, is checked in full."""
    return _norm(seg.narration) == _norm(DISCLAIMER_LINE[language])


def _is_code_line(seg: Segment, language: str) -> bool:
    """A line this code writes itself states no fact by construction: the disclaimer, and the claim-free line that replaces a hook
    or conclusion whose own text could not be kept. Only an exact match counts."""
    if _is_disclaimer(seg, language):
        return True
    text = _norm(seg.narration)
    return any(text == _norm(line) for line in NEUTRAL.get(seg.section, {}).get(language, []))


def _looks_like_disclaimer(seg: Segment, language: str) -> bool:
    low = seg.narration.lower()
    marked = any(m in low for m in (rules.DISCLAIMER_HI if language == "hi" else rules.DISCLAIMER_EN))
    return marked and (not seg.source_ids or len(seg.narration.split()) <= 32)  # a short disclaimer line, with or without source codes


def _llm_requests(llm: Any) -> int:
    return int(getattr(llm, "requests_made", 0) or 0)


def _state(script: Script) -> str:
    return _hash(*[s.narration + s.section + ",".join(s.source_ids) for s in script.segments])


def _fixpoint(cfg: Any, script: Script, pack: ResearchPack, evergreen: bool, rounds: int = 6) -> None:
    """Repair the deterministic failures until none is left. A check lists at most six segments per report, so one pass is
    not enough for a script with many small problems; every pass only fixes or deletes, so this always ends."""
    for _ in range(rounds):
        before = _state(script)
        rep = QAReport(checks=checks.all_deterministic(cfg, script, pack, evergreen=evergreen))
        flagged = {k: v for k, v in _flagged(rep).items() if not k.startswith("llm_") and k != "unsupported_claims"}
        if not flagged:
            return
        for line in _repair(script, pack, flagged):
            log.info("revise: %s", line)
        _reindex(script.segments)
        if _state(script) == before:
            return


def revise(cfg: Any, llm: Any, script: Script, pack: ResearchPack, report: QAReport, evergreen: Optional[bool] = None,
           strict: bool = False) -> Script:
    """Converges without more review calls: unsupported or unverifiable content is fixed or deleted in code, the hook is
    shortened, the disclaimer and section structure restored, the metadata repaired, and the length rebuilt with new sourced
    segments. Raises a (not api-wide) LLMError only when what remains is too thin for a coherent 8-minute story.

    `strict=True` is for a script that was repaired before and failed its review again: whole segments go instead of single
    sentences, and a title or description that failed again becomes the claim-free one written by code (see _repair)."""
    ev = checks.is_evergreen(script) if evergreen is None else bool(evergreen)
    mock = _is_mock(cfg, llm)
    new = copy.deepcopy(script)
    start = _llm_requests(llm)
    before_segments = len(new.segments)
    blocking = {c.name for c in report.checks if not c.passed and c.blocking}
    for line in _repair(new, pack, _flagged(report), strict=strict, blocking=blocking):
        log.info("revise: %s", line)
    _reindex(new.segments)
    _fixpoint(cfg, new, pack, ev)
    _ensure_structure(new)
    hook_words = sum(len(s.narration.split()) for s in new.segments if s.section == "hook")
    if not mock and hook_words > 75:
        _shorten_hook(cfg, llm, new)
    _trim_hook(new)
    _ensure_disclaimer(new)
    target = checks.target_words(cfg, new.language)
    if not mock:
        # What the repair rewrote is judged here, before the length is rebuilt, so that a sentence the reviewer objects to next
        # costs its segment now instead of the whole subject at the following review (which finds these verdicts remembered).
        _verify_added(cfg, llm, new, script, pack, ev)
        _ensure_structure(new)
        if new.word_count() < 0.92 * target and len(new.segments) >= 12:
            before = len(new.segments)
            new = _extend(cfg, llm, new, pack, int(target - new.word_count()), evergreen=ev)
            _reindex(new.segments)
            _verify_added(cfg, llm, new, script, pack, ev)
            log.info("revise: extended %d -> %d segments", before, len(new.segments))
        if new.topic.kind == "opportunity" and not checks.practical_steps(new).passed:
            steps = ("Write the new segments as practical step-by-step lessons for an ordinary person (how to explore it, which skills to build, "
                     "what to realistically expect): section lessons, claim_kind lesson, general guidance only, no figure, no named person or company, "
                     "no advice on what to buy or sell. 'after' must be the index of a segment in the lessons section.")
            new = _extend(cfg, llm, new, pack, 3 * 60, evergreen=ev, focus=steps)
            _reindex(new.segments)
            _verify_added(cfg, llm, new, script, pack, ev)
    meta_failed = any(c.name in ("metadata_claims", "metadata_supported") and not c.passed for c in report.checks)
    _settle_meta(cfg, llm, new, pack, rebuild=meta_failed or [x.narration for x in new.segments] != [x.narration for x in script.segments],
                 mock=mock, plain=strict and meta_failed)
    _reindex(new.segments)
    log.info("revise: %d -> %d segments, %d words, %d requests", before_segments, len(new.segments), new.word_count(), _llm_requests(llm) - start)
    _log_requests(llm, "revise")
    if not mock and (len(new.segments) < MIN_SEGMENTS or new.word_count() < MIN_WORD_FRACTION * target):
        raise LLMError("After removing what could not be verified only %d segments and %d words remain (need %d and %d): too thin for a coherent story"
                       % (len(new.segments), new.word_count(), MIN_SEGMENTS, MIN_WORD_FRACTION * target), api_wide=False)
    return new


def _ensure_meta_numbers(script: Script, pack: ResearchPack) -> None:
    """Title, description and tags may only carry numbers the narration has; otherwise they are replaced by claim-free ones."""
    if not checks.metadata_supported(script, pack).passed:
        for line in metalib.fallback_meta(script):
            log.info("metadata: %s", line)
        metalib.fix_meta(script, pack)


def _settle_meta(cfg: Any, llm: Any, script: Script, pack: ResearchPack, rebuild: bool, mock: bool, plain: bool = False) -> None:
    """After repair: the metadata must be backed by the narration that survived. It is rebuilt when sentences were deleted (or it
    failed a check); if the rebuilt one still fails the numbers check or the claim check it becomes a claim-free one built from the
    subject and the kind. Nothing is published with a title or description the narration and sources do not support.
    `plain`: the model's metadata failed the claim check a second time, so the claim-free one is used without asking again."""
    if plain and not mock:
        for line in metalib.fallback_meta(script):
            log.info("metadata: %s", line)
        metalib.fix_meta(script, pack)
        return
    for line in metalib.fix_meta(script, pack):
        log.info("metadata: %s", line)
    if mock:
        _ensure_meta_numbers(script, pack)
        return
    if rebuild or not script.title.strip() or not script.description.strip():
        try:
            m = _write_meta(cfg, llm, pack, script.segments)
            script.title, script.description = m["title"] or script.title, m["description"] or script.description
            script.tags = m["tags"] if len(m["tags"]) >= 5 else (script.tags or m["tags"])
            script.thumbnail_text = m["thumbnail_text"] or script.thumbnail_text
            metalib.fix_meta(script, pack)
        except LLMError as exc:
            if exc.api_wide:
                raise
            log.warning("metadata could not be rebuilt (%s)", str(exc)[:100])
            script.title = script.description = ""
    ok = bool(script.title.strip() and script.description.strip()) and checks.metadata_supported(script, pack).passed
    if ok:
        try:
            item = _meta_item(script)
            ok = item is None or not _claim_check(llm, [item], pack)
        except LLMError as exc:
            if exc.api_wide:
                raise
            ok = False
    if not ok:
        for line in metalib.fallback_meta(script):
            log.info("metadata: %s", line)
        metalib.fix_meta(script, pack)


def _verify_added(cfg: Any, llm: Any, new: Script, old: Script, pack: ResearchPack, evergreen: bool) -> None:
    """Text the reviewer has not judged yet (new segments, and segments a repair rewrote) is judged now: deterministic repair,
    then one claim check on those segments only. A segment that is flagged goes as a whole: cutting it again would only make a
    third text to judge. The only hook or conclusion is replaced by a claim-free line instead. The verdicts are remembered, so
    the review that follows does not ask about these segments again."""
    _fixpoint(cfg, new, pack, evergreen)
    old_text = {x.narration for x in old.segments}
    added = [x for x in new.segments if x.narration not in old_text and not _is_code_line(x, new.language)]
    if not added:
        return
    try:
        bad = _claim_check(llm, added, pack)
    except LLMError as exc:
        if exc.api_wide:
            raise
        # The reviewer gave no usable answer. Text that is entirely new (an extension) cannot stay unjudged and goes; a segment
        # the repair only rewrote stays for the full review, which asks again and fails closed if there is still no answer.
        known = {_norm(y) for o in old.segments for y in rules.sentences(o.narration)}
        fresh = [x for x in added if x.section in ("body", "lessons", "risks")
                 and not any(_norm(y) in known for y in rules.sentences(x.narration))]
        log.warning("could not check the changed segments (%s); removing the %d new ones, the review judges the rest", exc, len(fresh))
        bad = {x.index: [] for x in fresh}
    drop = set()
    for seg in [x for x in new.segments if x.index in bad]:
        same = [x for x in new.segments if x.section == seg.section and x.index not in drop]
        if seg.section in ("hook", "conclusion") and len(same) < 2:
            if _neutralise(seg, new):
                log.info("revise: replaced %s segment %d by a claim-free line (unsupported after the repair)", seg.section, seg.index)
            continue
        if _last_of_section(seg, new, drop):  # the video cannot lose it: cut what was named, the review judges what is left
            cut = sum(1 for sentence in bad[seg.index] if _drop_sentence(seg, sentence))
            log.info("revise: kept segment %d, the last of its section (%d unsupported sentence(s) cut)", seg.index, cut)
            continue
        why = "; ".join(str(r) for _, r in _claim_reasons(llm, seg, pack) if r)[:200]
        if _cut_to_checked(llm, seg, bad[seg.index], pack):
            log.info("revise: cut the unsupported sentence(s) from segment %d, every sentence left has its own verdict (%s)", seg.index, why)
            continue
        drop.add(seg.index)
        log.info("revise: removed segment %d (unsupported after the repair: %s)", seg.index, why)
    new.segments = [x for x in new.segments if x.index not in drop]
    _reindex(new.segments)


def _cut_to_checked(llm: Any, seg: Segment, sentences: List[str], pack: ResearchPack) -> bool:
    """After the sentence-by-sentence check a flagged segment need not go as a whole: its flagged sentences are cut and it
    stays, provided enough is left and every sentence that is left has a clean verdict of its own (so no text is left
    unjudged). After the strong reviewers' list check there are no such verdicts and this is never the case."""
    if not sentences or not (_cache(llm).get("sentences") or {}):
        return False
    trial = copy.copy(seg)
    for sentence in sentences:
        if not _drop_sentence(trial, sentence):
            return False
    if not _sentences_clean(llm, trial, pack):
        return False
    seg.narration = trial.narration
    return True


DISCLAIMER_LINE = {
    "en": "This is general information, not personal financial advice, so please weigh your own situation before any money decision.",
    "hi": "यह सामान्य जानकारी है, निजी वित्तीय सलाह नहीं है, इसलिए पैसे से जुड़ा कोई भी फ़ैसला अपनी स्थिति देखकर ही लें।",
}


def _ensure_disclaimer(script: Script) -> None:
    """Opportunity videos always carry one spoken 'not financial advice' line (added in code, not left to the model)."""
    if script.topic.kind != "opportunity" or checks.disclaimer(script).passed:
        return
    pos = max((i for i, s in enumerate(script.segments) if s.section == "risks"), default=len(script.segments) - 2)
    ents = list(script.segments[pos].entities)
    seg = Segment(index=0, section="risks" if script.segments[pos].section == "risks" else "conclusion",
                  narration=DISCLAIMER_LINE[script.language], on_screen="Not financial advice" if script.language == "en" else "वित्तीय सलाह नहीं",
                  claim_kind="lesson", source_ids=[], visual_kind="concept", visual_query="calculator and notebook on desk", entities=ents)
    script.segments.insert(pos + 1, seg)
    _reindex(script.segments)


def _shorten_hook(cfg: Any, llm: Any, script: Script) -> bool:
    hook = [s for s in script.segments if s.section == "hook"]
    if not hook or sum(len(s.narration.split()) for s in hook) <= 60:
        return False
    try:
        data = llm.json(_prompt("hook", kind=script.topic.kind, subject=script.topic.subject, language_name=LANG_NAME[script.language],
                                language_rules=LANG_RULES[script.language], n=len(hook), hook="\n".join(s.narration for s in hook)),
                        system=_system(), temperature=0.3, role="fast", label="hook")
    except LLMError as exc:
        if exc.api_wide:
            raise
        log.warning("hook rewrite failed (%s); the deterministic trim is used", str(exc)[:100])
        return False
    texts = [str(t).strip() for t in _as_list(data, "hook", "segments") if isinstance(t, str) and str(t).strip()]
    if len(texts) != len(hook) or sum(len(t.split()) for t in texts) >= sum(len(s.narration.split()) for s in hook):
        return False
    for seg, text in zip(hook, texts):
        seg.narration = " ".join(text.split())
    return True


def _protected(seg: Segment, script: Script) -> bool:
    if seg.section in ("hook", "conclusion"):
        return True
    low = seg.narration.lower()
    marks = rules.DISCLAIMER_HI if script.language == "hi" else rules.DISCLAIMER_EN
    return any(m in low for m in marks)


def _value(seg: Segment, script: Script) -> float:
    sections = [s for s in script.segments if s.section == seg.section]
    v = 1.0 + 0.5 * len(seg.source_ids) + (1.0 if seg.card else 0.0)
    v += {"fact": 0.5, "opinion": 0.3, "prediction": 0.4, "possibility": 0.2, "lesson": 0.6}.get(seg.claim_kind, 0)
    if sections and sections[0] is seg:
        v += 2.0  # first beat of a section introduces it
    if seg.section in ("lessons", "risks"):
        v += 0.5
    return v


def _cut(script: Script, words_to_cut: int) -> Script:
    pool = [s for s in script.segments if not _protected(s, script)]
    pool.sort(key=lambda s: (_value(s, script) / max(len(s.narration.split()), 1), -s.index))
    drop, cut = set(), 0
    min_keep = MIN_SEGMENTS
    steps = lambda x: x.section == "lessons" and x.claim_kind == "lesson"  # noqa: E731  (practical steps: a blocking check needs three)
    for s in pool:
        if cut >= words_to_cut or len(script.segments) - len(drop) <= min_keep:
            break
        if sum(1 for x in script.segments if x.section == s.section and x.index not in drop) <= 1:
            continue  # the last segment of a section is what the required_sections check needs
        if script.topic.kind == "opportunity" and steps(s) and sum(1 for x in script.segments if steps(x) and x.index not in drop) <= 3:
            continue
        n = len(s.narration.split())
        if cut + n > words_to_cut * 1.35 and cut > 0:
            continue
        drop.add(s.index)
        cut += n
    script.segments = [s for s in script.segments if s.index not in drop]
    return script


def _extension_sources(pack: ResearchPack, script: Script) -> str:
    """The block of sources for an extension: the one whose sources the script has used least, so new segments can draw on
    material the video has not told yet (the first block alone would leave later sources invisible)."""
    blocks = _chunks(pack, 30000, 7000) if pack.sources else []
    if not blocks:
        return ""
    used = Counter(i for s in script.segments for i in s.source_ids)
    def load(block: str) -> float:
        ids = set(re.findall(r"(?m)^\[([^\]\n]+)\] ", block))
        return sum(used[i] for i in ids) / float(max(1, len(ids)))
    return min(blocks, key=load)


def _extend(cfg: Any, llm: Any, script: Script, pack: ResearchPack, missing_words: int, evergreen: bool = False, focus: str = "") -> Script:
    if _is_mock(cfg, llm):
        from .fixtures import bonus_segments
        have = {s.narration for s in script.segments}
        extra = [s for s in bonus_segments(cfg, pack) if s.narration not in have]
        got = 0
        while extra and got < missing_words:
            seg = extra.pop(0)
            got += len(seg.narration.split())
            at = max(i for i, s in enumerate(script.segments) if s.section == "body")
            script.segments.insert(at + 1, seg)
        return script
    lang = script.language
    wps = 26 if lang == "en" else 24
    n_new = max(1, min(12, int(math.ceil(missing_words / float(wps)))))
    existing = "\n".join("%d [%s]: %s" % (s.index, s.section, s.narration) for s in script.segments)
    block = _extension_sources(pack, script)
    data = llm.json(_prompt("extend", kind=script.topic.kind, subject=script.topic.subject, language_name=LANG_NAME[lang],
                            language_rules=LANG_RULES[lang], time_rules=TIME_RULES[evergreen], focus=focus, missing_words=missing_words,
                            n_new=n_new, words_per_segment=wps, existing=existing, sources=block),
                    system=_system(), temperature=0.5, max_output_tokens=8000)
    valid = {s.id for s in pack.sources}
    inserts = []
    for raw in _as_list(data, "segments"):
        if not isinstance(raw, dict):
            continue
        try:
            after = int(raw.get("after"))
        except (TypeError, ValueError):
            continue
        anchor = next((s for s in script.segments if s.index == after), None)
        if anchor is None or anchor.section in ("hook", "conclusion"):
            continue
        seg = _clean_segment(raw, anchor.section, valid, [pack.topic.subject])
        if seg and seg.narration not in {s.narration for s in script.segments}:
            inserts.append((anchor, seg))
    grouped: Dict[int, List[Segment]] = {}
    anchors: Dict[int, Segment] = {}
    for anchor, seg in inserts:
        grouped.setdefault(id(anchor), []).append(seg)
        anchors[id(anchor)] = anchor
    for key, segs in grouped.items():
        pos = next(i for i, s in enumerate(script.segments) if s is anchors[key])
        script.segments[pos + 1:pos + 1] = segs
    return script


def fit_duration(cfg: Any, llm: Any, script: Script, pack: ResearchPack, measured_seconds: float) -> Script:
    new = copy.deepcopy(script)
    target = float(cfg.get("duration.target", 540))
    delta = target - float(measured_seconds)
    words = max(new.word_count(), 1)
    pad = cfg.get("duration.intro_seconds", 3.0) + cfg.get("duration.outro_seconds", 4.0)
    wps = words / max(measured_seconds - pad, 1.0)  # words per second as actually spoken
    need = int(abs(delta) * wps)
    if need < 15:
        return new
    if delta > 0:
        ev = checks.is_evergreen(new)
        new = _extend(cfg, llm, new, pack, need, evergreen=ev)
        _reindex(new.segments)
        if not _is_mock(cfg, llm):
            _verify_added(cfg, llm, new, script, pack, ev)  # new text is judged now, so the final review finds it cached
    else:
        new = _cut(new, need)
    _ensure_meta_numbers(new, pack)  # a cut may have removed what a number in the title or tags rested on
    return Script(topic=new.topic, language=new.language, title=new.title, description=new.description, tags=new.tags,
                  segments=_reindex(new.segments), thumbnail_text=new.thumbnail_text)
