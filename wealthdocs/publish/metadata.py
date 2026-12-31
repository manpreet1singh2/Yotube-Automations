"""Build the YouTube title, description, tags and settings for a finished video."""
from __future__ import annotations

import re
from typing import Any, Dict, List

# Written into every description we upload. The duplicate-day guard looks for it.
MARKER = "wealthdocs-auto-upload"

MAX_TITLE = 100
DESCRIPTION_BYTE_LIMIT = 5000
DESCRIPTION_BYTE_TARGET = 4800  # safety margin below YouTube's limit
TAG_CHAR_LIMIT = 480            # YouTube allows 500 in total; keep a margin
TAG_MAX_LEN = 30
MIN_CHAPTERS = 3
MIN_CHAPTER_SECONDS = 10

TEXT = {
    "en": {
        "chapters": "Chapters",
        "sources": "Sources",
        "credits": "Media credits",
        "by": "by",
        "disclaimer": (
            "Disclaimer: This video is for education and information only. It is not financial, "
            "investment, tax or legal advice. Forecasts and opportunities are not guarantees, and "
            "you can lose money. Do your own research or ask a licensed adviser. "
            "The narration uses an AI-generated voice and the script was prepared with AI "
            "from the public sources listed above."
        ),
    },
    "hi": {
        "chapters": "अध्याय",
        "sources": "स्रोत",
        "credits": "मीडिया क्रेडिट",
        "by": "रचनाकार",
        "disclaimer": (
            "अस्वीकरण: यह वीडियो केवल शिक्षा और जानकारी के लिए है। यह वित्तीय, निवेश, कर या कानूनी सलाह नहीं है। "
            "अनुमान और अवसर कोई गारंटी नहीं हैं, और आपका पैसा डूब भी सकता है। अपना शोध खुद करें या "
            "लाइसेंस प्राप्त सलाहकार से पूछें। "
            "वीडियो की आवाज़ AI से बनाई गई है और स्क्रिप्ट ऊपर दिए गए सार्वजनिक स्रोतों से AI की मदद से तैयार की गई है।"
        ),
    },
}


_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b\u2060\ufeff\ud800-\udfff]")


def clean(text: Any) -> str:
    """Remove characters YouTube rejects and collapse whitespace."""
    text = _CONTROL.sub("", str(text or "")).replace("<", "").replace(">", "")
    return re.sub(r"[ \t]+", " ", text).strip()


def _one_line(text: Any) -> str:
    return re.sub(r"\s+", " ", clean(text)).strip()


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _truncate_chars(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0] or text[: limit - 1]
    return cut.rstrip(" ,;:-") + "…"


def _truncate_bytes(text: str, limit: int) -> str:
    if _size(text) <= limit:
        return text
    raw = text.encode("utf-8")[: max(limit - 3, 0)]
    return raw.decode("utf-8", errors="ignore").rstrip() + "…"


def make_title(script) -> str:
    title = _one_line(script.title) or _one_line(script.topic.title) or "Wealth Stories"
    return _truncate_chars(title, MAX_TITLE)


def timestamp(seconds: float) -> str:
    total = int(seconds)
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def chapter_lines(chapters: List[Dict[str, Any]], duration: float) -> List[str]:
    """YouTube chapters need: first at 0:00, at least 3, each at least 10 seconds. Else none."""
    items = []
    for c in chapters or []:
        try:
            items.append((float(c.get("start", 0)), _one_line(c.get("title", ""))[:100]))
        except (TypeError, ValueError, AttributeError):
            return []
    items.sort(key=lambda x: x[0])
    if len(items) < MIN_CHAPTERS or int(items[0][0]) != 0 or any(not t for _, t in items):
        return []
    for i, (start, _t) in enumerate(items):
        end = items[i + 1][0] if i + 1 < len(items) else float(duration or 0)
        if end - start < MIN_CHAPTER_SECONDS:
            return []
    # Timestamps are shown in whole seconds; re-check after rounding.
    starts = [int(s) for s, _ in items]
    if any(b - a < MIN_CHAPTER_SECONDS for a, b in zip(starts, starts[1:])):
        return []
    return [f"{timestamp(s)} {t}" for s, t in items]


def cited_sources(script, pack) -> List[Any]:
    seen: List[str] = []
    for seg in script.segments:
        for sid in seg.source_ids or []:
            if sid not in seen:
                seen.append(sid)
    out = []
    for sid in seen:
        src = pack.source(sid)
        if src is not None:
            out.append(src)
    return out


def source_line(src) -> str:
    head = _one_line(src.title)
    if src.publisher:
        head += f" ({_one_line(src.publisher)})"
    return f"- {head}: {_one_line(src.url)}"


def credit_lines(assets, by_word: str) -> List[str]:
    lines: List[str] = []
    seen = set()
    for a in assets or []:
        third_party = a.provider not in ("", "generated") and a.media != "card"
        if not third_party and not (a.author or a.license):
            continue
        key = (
            (a.source_url or a.description or a.path).strip().lower(),
            (a.author or "").strip().lower(),
            (a.license or "").strip().lower(),
        )
        if key in seen:
            continue
        seen.add(key)
        parts = [_one_line(a.description) or "Media"]
        if a.author:
            parts.append(f"{by_word} {_one_line(a.author)}")
        if a.license:
            lic = _one_line(a.license)
            if a.license_url:
                lic += f" ({_one_line(a.license_url)})"
            parts.append(lic)
        if a.source_url:
            parts.append(_one_line(a.source_url))
        lines.append("- " + " | ".join(parts))
    return lines


def _assemble(opening, chapters, sources, credits, tx) -> str:
    blocks = [opening]
    if chapters:
        blocks.append("\n".join(chapters))
    if sources:
        blocks.append(tx["sources"] + ":\n" + "\n".join(sources))
    if credits:
        blocks.append(tx["credits"] + ":\n" + "\n".join(credits))
    blocks.append(tx["disclaimer"] + "\n" + MARKER)
    return clean_block("\n\n".join(b for b in blocks if b))


def clean_block(text: str) -> str:
    return _CONTROL.sub("", text).replace("<", "").replace(">", "")


def build_description(script, pack, assets, result, tx) -> str:
    opening = clean_block(str(script.description or "").strip())
    chapters = chapter_lines(getattr(result, "chapters", []), getattr(result, "duration", 0))
    sources = [source_line(s) for s in cited_sources(script, pack)]
    credits = credit_lines(assets, tx["by"])
    limit = DESCRIPTION_BYTE_TARGET

    text = _assemble(opening, chapters, sources, credits, tx)
    # Trim sensibly: credit lines first, then sources, never the disclaimer.
    while _size(text) > limit and credits:
        credits.pop()
        text = _assemble(opening, chapters, sources, credits, tx)
    while _size(text) > limit and len(sources) > 1:
        sources.pop()
        text = _assemble(opening, chapters, sources, credits, tx)
    if _size(text) > limit:
        # Still too long: shorten the opening paragraph, then drop remaining sources.
        fixed = _size(_assemble("", chapters, sources, credits, tx))
        opening = _truncate_bytes(opening, max(limit - fixed, 200))
        text = _assemble(opening, chapters, sources, credits, tx)
    while _size(text) > limit and sources:
        sources.pop()
        text = _assemble(opening, chapters, sources, credits, tx)
    while _size(text) > limit and chapters:
        chapters = []
        text = _assemble(opening, chapters, sources, credits, tx)
    if _size(text) > limit:
        opening = _truncate_bytes(opening, 100)
        text = _assemble(opening, chapters, sources, credits, tx)
    return text


def build_tags(script_tags, default_tags) -> List[str]:
    tags: List[str] = []
    seen = set()
    total = 0
    for raw in list(script_tags or []) + list(default_tags or []):
        tag = _one_line(raw).replace(",", "").replace('"', "")[:TAG_MAX_LEN].strip()
        if not tag or tag.lower() in seen:
            continue
        cost = len(tag) + (2 if " " in tag else 0) + 1  # quotes for spaces, comma separator
        if total + cost > TAG_CHAR_LIMIT:
            continue
        seen.add(tag.lower())
        tags.append(tag)
        total += cost
    return tags


def build(cfg, script, pack, assets, result) -> dict:
    lang = script.language if script.language in TEXT else "en"
    tx = dict(TEXT[lang])
    # Some voice models (e.g. CC BY) must be credited. The line rides with the disclaimer so it is never trimmed.
    credit = (cfg.get("voice.credit", {}) or {}).get(lang, "")
    if credit and "piper" in (cfg.get("voice.engine_order", []) or []):
        tx["disclaimer"] = tx["disclaimer"] + "\n" + clean(credit)
    return {
        "title": make_title(script),
        "description": build_description(script, pack, assets, result, tx),
        "tags": build_tags(script.tags, cfg.get("publish.default_tags", [])),
        "category_id": str(cfg.get("publish.category_id", "27")),
        "privacy": cfg.get("publish.privacy", "public"),
        "language": lang,
        "made_for_kids": bool(cfg.get("publish.made_for_kids", False)),
        "contains_synthetic_media": bool(cfg.get("publish.contains_synthetic_media", True)),
        "thumbnail_path": getattr(result, "thumbnail_path", "") or "",
        "srt_path": getattr(result, "srt_path", "") or "",
    }
