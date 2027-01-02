"""Deterministic "does this picture match what is being said" rules (no vision model, no network).

A third-party picture is kept for a segment only if its own file metadata (title, description,
categories, structured-data depicts) ties it to the segment:
  * person segment: tied to that person (depicts, lead image, their category, or full name in
    title/description/categories, and not a description naming only other people);
  * other segments with entities: the entity's full name appears in that metadata, or the file is the
    entity article's lead image / in its own category;
  * segments with only a query: every informative query word appears in the metadata.
``gather`` records this metadata in ``visuals/relevance.json`` and swaps non-matching pictures for
designed cards. ``relevance_checks`` re-verifies the final asset list for the pipeline.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..models import Check, Script, Segment, VisualAsset
from . import commons

SIDECAR = "relevance.json"


def info_for(cand: "commons.Candidate") -> Dict[str, Any]:
    return {"title": cand.title, "description": cand.description, "categories": cand.categories,
            "tie": cand.tie, "lead": bool(cand.lead), "depicts": sorted(cand.depicts or []),
            "provider": getattr(cand, "provider", "commons"), "media": getattr(cand, "media", "image")}


def _cand(info: Dict[str, Any]) -> "commons.Candidate":
    c = commons.Candidate(title=str(info.get("title", "")), page_url="", image_url="", width=0, height=0, mime="",
                          author="", license="", license_url="", description=str(info.get("description", "")),
                          categories=str(info.get("categories", "")))
    c.tie, c.lead, c.depicts = info.get("tie", ""), bool(info.get("lead")), set(info.get("depicts") or [])
    return c


def subject_names(seg: Segment, script: Script) -> List[str]:
    names = [e for e in seg.entities if e and e.strip()]
    topic = script.topic
    if not names and seg.visual_kind == "person" and topic.kind == "documentary" and topic.subject:
        names = [topic.subject]
    return names


def matches(seg: Segment, script: Script, info: Optional[Dict[str, Any]], provider: str = "commons") -> Tuple[bool, str, bool]:
    """(ok, reason, wrong_person_risk)."""
    if provider == "generated":
        return True, "card", False
    if seg.visual_kind == "person":
        if provider != "commons" or not info:
            return False, "person segment needs a picture tied to the person", True
        names = subject_names(seg, script)
        if not names:
            return False, "person segment without a named person", True
        c = _cand(info)
        topic = script.topic
        qid = topic.wikidata_id if names[0].lower() == (topic.subject or "").lower() else ""
        level, why = commons.person_tie(c, names[0], qid, names)
        if level >= 2:
            return True, why, False
        # a picture of one of the segment's other named entities (company, place) is allowed
        for other in names[1:]:
            if commons.name_matches(other, c) >= 2 or c.lead:
                return True, "tied to " + other, False
        return False, why, True
    if provider not in ("commons", "openverse"):
        return True, "stock b-roll", False  # stock is only ever requested by query; never for people
    if not info:
        return False, "no metadata", False
    c = _cand(info)
    topic = script.topic
    if provider == "commons" and topic.kind == "documentary" and topic.subject and \
            commons.name_matches(topic.subject, c) >= 2 and not (POLITICS_RE.search(c.title + " " + c.description)
                                                                  or NOT_PHOTO_RE.search(c.title + " " + c.description)):
        return True, "shows the film's subject", False  # a documentary may show its own subject in any segment
    query_ok = bool(seg.visual_query.strip()) and commons.query_relevance(seg.visual_query, c) >= 0.99
    if re.search(r"\b(portrait|selfie|poses?|posing|headshot)\b", c.title + " " + c.description, re.I) and not query_ok:
        return False, "b-roll must not be a portrait", False
    if seg.visual_kind != "event" and not query_ok and _people_or_politics(c):
        return False, "b-roll must not be a portrait, speech or political photo", False
    if provider == "openverse":
        # third-party index: no "lead image / category" ties exist, only the query words in title and the
        # contributor's own tags count
        if seg.visual_query.strip() and commons.query_relevance(seg.visual_query, c) >= 0.99 and \
                _title_hit(seg.visual_query, c):
            return True, "matches query", False
        return False, "title/tags contain no query term", False
    q_norm = " " + commons.norm(seg.visual_query) + " "
    for name in subject_names(seg, script):
        # an entity justifies a picture only when the segment's own query is about it (an "AMD" chip photo
        # must not illustrate "Department of Justice building" just because AMD is also named in the segment)
        in_query = not seg.visual_query.strip() or all((" " + t + " ") in q_norm for t in commons.norm(name).split())
        if in_query and (commons.name_matches(name, c) >= 3 or c.lead or c.tie == "category"):
            return True, "tied to " + name, False
    if seg.visual_query.strip() and commons.query_relevance(seg.visual_query, c) >= 0.99:
        return True, "matches query", False
    return False, "title/description/categories contain no entity or query term", False


PEOPLE_RE = re.compile(r"\b(portrait|poses?|posing|selfies?|speaks?|speaking|speech|testif\w*|keynote|fireside|round ?table|"
                       r"participates?|attends?|ceo|president|governor|senator|representative|secretary|minister|"
                       r"chairman|founder|interview\w*|panel|audience|students|ceremony|award)\b", re.I)
NOT_PHOTO_RE = re.compile(r"\b(map|maps|folio|atlas|chart|diagram|logo|poster|screenshot|infographic|flowchart)\b", re.I)
POLITICS_RE = re.compile(r"\b(party|election|campaign|protest\w*|rally|demonstrat\w*|politician|parliament|legislat\w*|"
                         r"vote|voters|candidate|military|army|soldiers?|war)\b", re.I)


def _people_or_politics(c: "commons.Candidate") -> bool:
    text = c.title + " " + c.description + " " + c.categories
    return bool(PEOPLE_RE.search(text) or POLITICS_RE.search(text) or NOT_PHOTO_RE.search(text))


def _title_hit(query: str, c: "commons.Candidate") -> bool:
    title = " " + commons.norm(c.title[5:] if c.title.startswith("File:") else c.title) + " "
    return any((" " + w + " ") in title or (" " + w.rstrip("s") + " ") in title for w in commons.tokens(query))


def load_sidecar(assets: List[VisualAsset]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    seen = set()
    for a in assets:
        d = Path(a.path).parent
        if d in seen:
            continue
        seen.add(d)
        f = d / SIDECAR
        if f.exists():
            try:
                out.update(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
    return out


def relevance_checks(script: Script, assets: List[VisualAsset]) -> List[Check]:
    """One Check per problem; blocking only when a picture could show the wrong person.
    Always returns at least one passing summary Check."""
    side = load_sidecar(assets)
    by_seg = {s.index: s for s in script.segments}
    checks: List[Check] = []
    checked = 0
    for a in assets:
        seg = by_seg.get(a.segment)
        if seg is None or a.provider == "generated":
            continue
        checked += 1
        info = side.get(a.path)
        if info is None and a.provider in ("commons", "openverse"):  # no sidecar: fall back to what the asset carries
            info = {"title": (a.description if a.provider == "openverse"
                              else a.source_url.rsplit("/", 1)[-1].replace("_", " ")), "description": a.description,
                    "categories": "", "tie": "", "lead": False, "depicts": []}
        ok, why, wrong_person = matches(seg, script, info, a.provider)
        if not ok:
            checks.append(Check("visual_relevance", False,
                                "segment %d (%s): %s [%s]" % (a.segment, seg.visual_kind, why, a.source_url or a.path),
                                blocking=wrong_person))
    uses: Dict[str, int] = {}
    for a in assets:
        if a.provider != "generated" and a.source_url:
            uses[a.source_url] = uses.get(a.source_url, 0) + 1
    worst = max(uses.values()) if uses else 0
    if worst > 3:
        checks.append(Check("visual_repetition", False, "one picture is used %d times" % worst, blocking=False))
    if not any(not c.passed for c in checks):
        checks.append(Check("visual_relevance", True, "%d third-party pictures checked" % checked))
    return checks
