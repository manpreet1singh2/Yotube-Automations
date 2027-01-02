"""write_script / review / revise / fit_duration."""
from __future__ import annotations

import copy
import logging
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..llm import LLMError, MockLLM
from ..models import CLAIM_KINDS, SECTIONS, VISUAL_KINDS, Check, QAReport, ResearchPack, Script, Segment
from . import checks, rules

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
SOURCE_CHARS_PER_REQUEST = 24000
MAX_SOURCE_CHARS = 7000        # per source, for the fact sheet
REVIEW_SOURCE_CHARS = 12000    # per cited source in the claim check
REVIEW_BATCH = 26              # segments per claim-check request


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


def build_outline(cfg: Any, llm: Any, pack: ResearchPack, facts: List[Dict[str, Any]], n_segments: int) -> List[Dict[str, Any]]:
    arc = (PROMPTS / ("arc_%s.txt" % pack.topic.kind)).read_text(encoding="utf-8")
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
        raise LLMError("The model returned no usable outline")
    beats.sort(key=lambda b: SECTIONS.index(b["section"]))  # keeps the required section order
    _ensure_sections(beats, pack.topic.kind)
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
        big = max((b for b in beats if b["segments"] > 1 and b["section"] not in ("hook", "conclusion")),
                  key=lambda b: b["segments"], default=None)
        if big is None:
            break
        big["segments"] -= 1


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
    on_screen = " ".join(str(raw.get("on_screen", "")).split()) or narration.split(".")[0][:40]
    return Segment(index=0, section=section, narration=narration, on_screen=on_screen, claim_kind=kind,
                   source_ids=sids, visual_kind=vk, visual_query=query, entities=ents, card=card)


def _write_segments(cfg: Any, llm: Any, pack: ResearchPack, facts: List[Dict[str, Any]], beats: List[Dict[str, Any]]) -> List[Segment]:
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
        if count >= 22:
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
                         language_rules=LANG_RULES[lang], words_per_segment=wps, previous=prev, beats=beat_text,
                         facts=_fmt_facts(sub), legend=_legend(pack))
        data = llm.json(prompt, system=_system(), temperature=0.5, max_output_tokens=16000, label="segments")
        raws = [r for r in _as_list(data, "segments") if isinstance(r, dict)]
        sections_plan = [b["section"] for b in batch for _ in range(b["segments"])]
        for n, raw in enumerate(raws):
            section = sections_plan[min(n, len(sections_plan) - 1)]
            try:
                beat_no = int(raw.get("beat"))
                if 1 <= beat_no <= len(batch):
                    section = batch[beat_no - 1]["section"]
            except (TypeError, ValueError):
                pass
            seg = _clean_segment(raw, section, valid, [pack.topic.subject])
            if seg:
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
                            language_rules=LANG_RULES[lang], digest=_digest(segs)), system=_system(), temperature=0.4, role="fast", label="meta")
    if isinstance(data, list) and data:
        data = data[0]
    data = data if isinstance(data, dict) else {}
    title = " ".join(str(data.get("title", "")).split())
    if len(title) > 95:
        title = title[:92].rsplit(" ", 1)[0] + "..."
    return {"title": title, "description": str(data.get("description", "")).strip(),
            "tags": [str(t).strip() for t in (data.get("tags") or []) if str(t).strip()][:15],
            "thumbnail_text": " ".join(str(data.get("thumbnail_text", "")).split())}


def write_script(cfg: Any, llm: Any, pack: ResearchPack) -> Script:
    if _is_mock(cfg, llm):
        from .fixtures import build_fixture
        return build_fixture(cfg, pack)
    topic = pack.topic
    facts = extract_facts(cfg, llm, pack)
    if len(facts) < 8:
        raise LLMError("Only %d sourced facts could be extracted; not enough to write a video" % len(facts))
    beats = build_outline(cfg, llm, pack, facts, _n_segments(cfg, topic.language))
    segs = _write_segments(cfg, llm, pack, facts, beats)
    if not segs:
        raise LLMError("The model wrote no segments")
    draft = Script(topic=topic, language=topic.language, title="", description="", segments=segs)
    target = checks.target_words(cfg, topic.language)
    for _ in range(2):  # too short: ask for new sourced segments, never padding
        if draft.word_count() >= 0.9 * target:
            break
        log.info("Draft is %d words, target %d; asking for more real content", draft.word_count(), target)
        before = len(draft.segments)
        draft = _extend(cfg, llm, draft, pack, int(target - draft.word_count()))
        _reindex(draft.segments)
        if len(draft.segments) == before:
            break
    segs = draft.segments
    _ensure_disclaimer(draft)
    _shorten_hook(cfg, llm, draft)
    excess = draft.word_count() - 1.1 * checks.target_words(cfg, topic.language)
    if excess > 0:
        log.info("Draft is %d words, %d over the target; cutting the least valuable segments", draft.word_count(), excess)
        segs = _reindex(_cut(draft, int(excess)).segments)
    meta = _write_meta(cfg, llm, pack, segs)
    summ = getattr(llm, "summary", None)
    log.info("write_script: %d segments, %d words, requests so far: %s", len(segs), draft.word_count(), summ() if summ else "n/a")
    return Script(topic=topic, language=topic.language, title=meta["title"], description=meta["description"],
                  tags=meta["tags"], segments=segs, thumbnail_text=meta["thumbnail_text"])


# ------------------------------------------------------------------ review

def _cited_sources(pack: ResearchPack, segs: List[Segment]) -> str:
    ids: List[str] = []
    for s in segs:
        for i in s.source_ids:
            if i not in ids:
                ids.append(i)
    return "\n\n".join(_fmt_source(pack.source(i), REVIEW_SOURCE_CHARS) for i in ids if pack.source(i)) or "(no sources cited)"


def _claim_check(llm: Any, segs: List[Segment], pack: ResearchPack) -> Dict[int, List[str]]:
    seg_text = "\n".join("[%d] claim_kind=%s sources=%s :: %s" % (s.index, s.claim_kind, ",".join(s.source_ids) or "-", s.narration) for s in segs)
    data = llm.json(_prompt("review_claims", segments=seg_text, sources=_cited_sources(pack, segs)), system=_system(), role="review", temperature=0.0)
    out: Dict[int, List[str]] = {}
    for item in _as_list(data, "unsupported"):
        if isinstance(item, dict):
            try:
                out.setdefault(int(item.get("segment")), []).append(str(item.get("sentence", "")))
            except (TypeError, ValueError):
                pass
    return out


def llm_checks(cfg: Any, llm: Any, script: Script, pack: ResearchPack) -> List[Check]:
    out: List[Check] = []
    unsupported: List[str] = []
    try:
        factual = [s for s in script.segments if not _is_disclaimer(s, script.language)]
        for i in range(0, len(factual), REVIEW_BATCH):
            part = factual[i:i + REVIEW_BATCH]
            seg_text = "\n".join("[%d] claim_kind=%s sources=%s :: %s" % (s.index, s.claim_kind, ",".join(s.source_ids) or "-", s.narration) for s in part)
            data = llm.json(_prompt("review_claims", segments=seg_text, sources=_cited_sources(pack, part)),
                            system=_system(), role="review", temperature=0.0)
            for item in _as_list(data, "unsupported"):
                if isinstance(item, dict) and str(item.get("sentence", "")).strip():
                    unsupported.append("segment %s: \"%s\" (%s)" % (item.get("segment", "?"), str(item["sentence"]).strip(),
                                                                       str(item.get("reason", "")).strip()[:160]))
        out.append(Check("unsupported_claims", not unsupported, " || ".join(unsupported)[:4000]))
        narration = "\n".join("%d: %s" % (s.index, s.narration) for s in script.segments)
        data = llm.json(_prompt("review_overall", kind=script.topic.kind, subject=script.topic.subject,
                                language_name=LANG_NAME[script.language], narration=narration),
                        system=_system(), role="review", temperature=0.0, max_output_tokens=4000)
        data = data if isinstance(data, dict) else {}
        for name in ("logical_flow", "usefulness", "no_filler", "predictions_distinguished"):
            res = data.get(name) or {}
            issues = [str(x) for x in (res.get("issues") or [])] if isinstance(res, dict) else []
            ok = bool(res.get("pass", True)) if isinstance(res, dict) else True
            # A holistic judgement is blocking only when it lists more than three concrete issues; fewer are minor
            # and stay visible in the detail (this keeps the review from flip-flopping on style).
            out.append(Check("llm_" + name, ok, "; ".join(issues)[:1500], blocking=len(issues) > 3))
    except LLMError as exc:
        out.append(Check("llm_review_completed", False, "The review model could not run: %s" % str(exc)[:300]))
    return out


def review(cfg: Any, llm: Any, script: Script, pack: ResearchPack) -> QAReport:
    report = QAReport(checks=checks.all_deterministic(cfg, script, pack))
    if _is_mock(cfg, llm):
        report.checks.append(Check("llm_review_skipped_in_mock", True, "mock run", blocking=False))
        return report
    report.extend(llm_checks(cfg, llm, script, pack))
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
    key = " ".join(needle.split()).strip(" .\"'")[:60]
    keep = [x for x in sents if key and key not in " ".join(x.split())]
    if len(keep) == len(sents) or not keep or sum(len(x.split()) for x in keep) < 10:
        return False
    seg.narration = " ".join(keep)
    return True


def _sentence_with(seg: Segment, pattern: "re.Pattern") -> Optional[str]:
    for x in rules.sentences(seg.narration):
        if pattern.search(x):
            return x
    return None


def _repair(script: Script, pack: ResearchPack, flagged: Dict[str, Dict[int, List[str]]]) -> List[str]:
    """Deterministic repair: delete what cannot be verified. Deleting an unsupported or unreadable sentence is always safe."""
    log_lines: List[str] = []
    by_index = {s.index: s for s in script.segments}
    drop = set()
    valid = {s.id for s in pack.sources}

    def remove(idx: int, why: str) -> None:
        seg = by_index.get(idx)
        if seg is None:
            return
        # The hook and the conclusion may lose a segment only while another one of the same section remains.
        same = [x for x in script.segments if x.section == seg.section and x.index not in drop]
        if seg.section in ("hook", "conclusion") and len(same) < 2:
            return
        drop.add(idx)
        log_lines.append("removed segment %d (%s)" % (idx, why))

    for idx, items in flagged.get("unsupported_claims", {}).items():
        seg = by_index.get(idx)
        if seg is None:
            continue
        for item in items:
            m = re.search(r'"(.*?)" \(', item) or re.search(r'"(.*)"', item)
            if not (m and _drop_sentence(seg, m.group(1))):
                remove(idx, "unsupported claim")
                break
            log_lines.append("removed unsupported sentence from segment %d" % idx)
    for name in ("numbers_match_sources", "single_source_figures_attributed", "language_script", "numbers_readable_by_voice", "predictions_are_hedged",
                 "no_promises_or_guarantees", "figures_carry_dates", "segment_fields_valid", "claims_have_valid_sources"):
        for idx, items in flagged.get(name, {}).items():
            seg = by_index.get(idx)
            if seg is None:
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
            elif name == "no_promises_or_guarantees":
                hit = None
                for pat in rules.PROMISE_EN + rules.PROMISE_HI:
                    hit = _sentence_with(seg, re.compile(pat, re.I))
                    if hit:
                        break
                if not (hit and _drop_sentence(seg, hit)):
                    remove(idx, name)
            else:
                remove(idx, name)
    for idx, items in flagged.get("no_repetition_or_filler", {}).items():
        remove(idx, "repetition or filler")
    spare = max(3, len(script.segments) // 6)  # body segments that may be cut for breaking the story
    for name in ("llm_logical_flow", "llm_no_filler", "llm_usefulness", "llm_predictions_distinguished"):
        for idx, items in flagged.get(name, {}).items():
            seg = by_index.get(idx)
            if any(_REPEAT_WORDS.search(i) for i in items):
                remove(idx, "reviewer: repeats earlier content")
            elif name in ("llm_logical_flow", "llm_no_filler") and seg is not None and seg.section == "body" and spare > 0:
                remove(idx, "reviewer: breaks the story")
                spare -= 1
    script.segments = [x for x in script.segments if x.index not in drop]
    return log_lines


def _is_disclaimer(seg: Segment, language: str) -> bool:
    low = seg.narration.lower()
    return not seg.source_ids and any(m in low for m in (rules.DISCLAIMER_HI if language == "hi" else rules.DISCLAIMER_EN))


def _llm_requests(llm: Any) -> int:
    return int(getattr(llm, "requests_made", 0) or 0)


def revise(cfg: Any, llm: Any, script: Script, pack: ResearchPack, report: QAReport) -> Script:
    """Converges without more review calls: unsupported or unverifiable content is deleted in code, the hook is
    shortened and the disclaimer restored if needed, and the length is rebuilt with new sourced segments."""
    new = copy.deepcopy(script)
    start = _llm_requests(llm)
    flagged = _flagged(report)
    for line in _repair(new, pack, flagged):
        log.info("revise: %s", line)
    if _is_mock(cfg, llm):
        return Script(topic=new.topic, language=new.language, title=new.title, description=new.description, tags=new.tags,
                      segments=_reindex(new.segments), thumbnail_text=new.thumbnail_text)
    _reindex(new.segments)
    if any(c.name == "required_sections" and "hook is" in c.detail for c in report.failures()):
        _shorten_hook(cfg, llm, new)
    _ensure_disclaimer(new)
    target = checks.target_words(cfg, new.language)
    if new.word_count() < 0.92 * target and len(new.segments) >= 12:
        before = len(new.segments)
        new = _extend(cfg, llm, new, pack, int(target - new.word_count()))
        _reindex(new.segments)
        # New content has not been judged yet: deterministic checks, then one claim check on the new segments only.
        fresh = QAReport(checks=checks.all_deterministic(cfg, new, pack))
        for line in _repair(new, pack, _flagged(fresh)):
            log.info("revise (new content): %s", line)
        old_text = {x.narration for x in script.segments}
        added = [x for x in new.segments if x.narration not in old_text]
        if added:
            try:
                bad = _claim_check(llm, added, pack)
            except LLMError as exc:
                log.warning("could not check the new segments (%s); removing them", exc)
                bad = {x.index: ['"x"'] for x in added}
            drop_new = set(bad)
            new.segments = [x for x in new.segments if x.index not in drop_new]
        log.info("revise: extended %d -> %d segments", before, len(new.segments))
    if any(c.name == "title_and_description" for c in report.failures()):
        meta = _write_meta(cfg, llm, pack, new.segments)
        if meta["title"]:
            new.title, new.thumbnail_text = meta["title"], meta["thumbnail_text"] or new.thumbnail_text
        if meta["description"]:
            new.description = meta["description"]
    _reindex(new.segments)
    log.info("revise: %d segments, %d words, %d requests", len(new.segments), new.word_count(), _llm_requests(llm) - start)
    return new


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
    data = llm.json(_prompt("hook", kind=script.topic.kind, subject=script.topic.subject, language_name=LANG_NAME[script.language],
                            language_rules=LANG_RULES[script.language], n=len(hook), hook="\n".join(s.narration for s in hook)),
                    system=_system(), temperature=0.3, role="fast", label="hook")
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
    min_keep = 36
    for s in pool:
        if cut >= words_to_cut or len(script.segments) - len(drop) <= min_keep:
            break
        n = len(s.narration.split())
        if cut + n > words_to_cut * 1.35 and cut > 0:
            continue
        drop.add(s.index)
        cut += n
    script.segments = [s for s in script.segments if s.index not in drop]
    return script


def _extend(cfg: Any, llm: Any, script: Script, pack: ResearchPack, missing_words: int) -> Script:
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
    data = llm.json(_prompt("extend", kind=script.topic.kind, subject=script.topic.subject, language_name=LANG_NAME[lang],
                            language_rules=LANG_RULES[lang], missing_words=missing_words, n_new=n_new, words_per_segment=wps,
                            existing=existing, sources=_chunks(pack, 30000, 7000)[0] if pack.sources else ""),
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
        new = _extend(cfg, llm, new, pack, need)
    else:
        new = _cut(new, need)
    return Script(topic=new.topic, language=new.language, title=new.title, description=new.description, tags=new.tags,
                  segments=_reindex(new.segments), thumbnail_text=new.thumbnail_text)
