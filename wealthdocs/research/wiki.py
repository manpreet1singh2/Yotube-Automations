"""English Wikipedia (plain-text extracts) and Wikidata facts."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List, Optional, Tuple

PER_SOURCE_LIMIT = 12000
_JUNK_SECTIONS = {"references", "external links", "see also", "further reading", "notes", "bibliography",
                  "citations", "sources", "footnotes", "works cited", "gallery", "awards and honors"}
_HEADING = re.compile(r"^(={2,6})\s*(.+?)\s*\1\s*$")


def wiki_url(title: str) -> str:
    return "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")


def fetch_page(client, title: str) -> Optional[Dict[str, Any]]:
    """Full plain-text article. None if missing or a disambiguation page."""
    data = client.wikipedia({
        "action": "query", "prop": "extracts|pageprops|info", "explaintext": 1, "exsectionformat": "wiki",
        "inprop": "url", "ppprop": "disambiguation|wikibase_item", "redirects": 1, "titles": title})
    pages = data.get("query", {}).get("pages", [])
    for page in pages:
        if page.get("missing") or not page.get("extract"):
            continue
        if "disambiguation" in (page.get("pageprops") or {}):
            continue
        return {"title": page["title"], "url": page.get("fullurl") or wiki_url(page["title"]),
                "text": page["extract"], "touched": (page.get("touched") or "")[:10],
                "qid": (page.get("pageprops") or {}).get("wikibase_item", "")}
    return None


def split_sections(text: str) -> List[Tuple[str, str]]:
    """[(heading, body)], the lead has heading ''. Heading level is kept in the heading text."""
    sections: List[Tuple[str, List[str]]] = [("", [])]
    for line in text.splitlines():
        m = _HEADING.match(line)
        if m:
            sections.append((m.group(1) + " " + m.group(2) + " " + m.group(1), []))
        else:
            sections[-1][1].append(line)
    return [(h, "\n".join(b).strip()) for h, b in sections]


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (". ", ".\n", "! ", "? "):
        i = cut.rfind(sep)
        if i > limit * 0.5:
            return cut[: i + 1]
    return cut.rsplit(" ", 1)[0] + " ..."


def trim_article(text: str, limit: int = PER_SOURCE_LIMIT) -> str:
    """Keep the section structure and drop boilerplate sections. When the article is too long,
    every section keeps a share proportional to its size, so the whole story stays covered."""
    parts = []
    for heading, body in split_sections(text):
        name = re.sub(r"=", "", heading).strip().lower()
        if name in _JUNK_SECTIONS:
            continue
        parts.append((heading, body))
    # drop headings with no body and no children (empty sections)
    kept = [(h, b) for h, b in parts if b or not h]
    total = sum(len(h) + len(b) + 3 for h, b in kept)
    if total <= limit:
        budget = {i: len(b) for i, (_, b) in enumerate(kept)}
    else:
        overhead = sum(len(h) + 3 for h, _ in kept)
        avail = max(limit - overhead, limit // 2)
        body_total = max(1, sum(len(b) for _, b in kept))
        budget = {}
        for i, (_, b) in enumerate(kept):
            share = int(avail * len(b) / body_total)
            budget[i] = min(len(b), max(share, 350 if i else 700))
    out = []
    for i, (h, b) in enumerate(kept):
        body = _cut(b, budget[i]) if len(b) > budget[i] else b
        out.append((h + "\n" if h else "") + body)
    result = "\n\n".join(out).strip()
    return _cut(result, limit) if len(result) > limit else result


# ---- Wikidata ----------------------------------------------------------------------------------
_PROPS = {  # property id -> label shown in the pack
    "P569": "Date of birth", "P570": "Date of death", "P19": "Place of birth", "P27": "Country of citizenship",
    "P106": "Occupation", "P108": "Employer", "P1830": "Owner of", "P169": "CEO of", "P488": "Chairperson of",
    "P69": "Educated at", "P2218": "Net worth", "P26": "Spouse", "P1344": "Participant in",
}
_ITEM_PROPS = ("P19", "P27", "P106", "P108", "P1830", "P169", "P488", "P69")


def _claims(entity: Dict[str, Any], prop: str) -> List[Dict[str, Any]]:
    return [c for c in entity.get("claims", {}).get(prop, []) if c.get("rank") != "deprecated"
            and c.get("mainsnak", {}).get("snaktype") == "value"]


def _item_ids(entity: Dict[str, Any]) -> List[str]:
    ids: List[str] = []
    for prop in _ITEM_PROPS + ("P2218",):
        for c in _claims(entity, prop):
            v = c["mainsnak"]["datavalue"]["value"]
            if prop == "P2218":
                unit = v.get("unit", "")
                if unit.startswith("http"):
                    ids.append(unit.rsplit("/", 1)[-1])
            elif isinstance(v, dict) and "id" in v:
                ids.append(v["id"])
    return list(dict.fromkeys(ids))


def fetch_entities(client, ids: List[str]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(ids), 40):
        chunk = ids[i:i + 40]
        data = client.wikidata({"action": "wbgetentities", "ids": "|".join(chunk),
                                "props": "claims|labels|sitelinks", "languages": "en", "sitefilter": "enwiki"})
        out.update(data.get("entities", {}))
    return out


def _label(ent: Optional[Dict[str, Any]], default: str = "") -> str:
    return ((ent or {}).get("labels", {}).get("en", {}) or {}).get("value", default)


def _enwiki(ent: Optional[Dict[str, Any]]) -> str:
    return ((ent or {}).get("sitelinks", {}).get("enwiki", {}) or {}).get("title", "")


def format_time(value: Dict[str, Any]) -> str:
    raw = value.get("time", "")
    m = re.match(r"([+-])(\d+)-(\d\d)-(\d\d)", raw)
    if not m:
        return raw
    year, month, day = int(m.group(2)), m.group(3), m.group(4)
    sign = "-" if m.group(1) == "-" else ""
    precision = value.get("precision", 11)
    if precision <= 9 or month == "00":
        return "%s%04d" % (sign, year)
    if precision == 10 or day == "00":
        return "%s%04d-%s" % (sign, year, month)
    return "%s%04d-%s-%s" % (sign, year, month, day)


def _qualifier_time(claim: Dict[str, Any], prop: str) -> str:
    for snak in claim.get("qualifiers", {}).get(prop, []):
        if snak.get("snaktype") == "value":
            return format_time(snak["datavalue"]["value"])
    return ""


def _money(amount: str, unit_label: str) -> str:
    try:
        n = float(amount)
    except ValueError:
        return "%s %s" % (amount, unit_label)
    if abs(n) >= 1e9:
        text = "%.2f billion" % (n / 1e9)
    elif abs(n) >= 1e6:
        text = "%.2f million" % (n / 1e6)
    else:
        text = "{:,.0f}".format(n)
    unit_label = {"United States dollar": "US$", "Indian rupee": "INR", "euro": "EUR", "pound sterling": "GBP",
                  "renminbi": "CNY", "yen": "JPY"}.get(unit_label, unit_label)
    return ("%s %s" % (unit_label, text)).strip()


def extract_facts(entity: Dict[str, Any], labels: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Facts as [{'label','value'}] plus related items {'companies': [(label, enwiki)], 'places': [...]}."""
    facts: List[Dict[str, str]] = []

    def names(prop: str) -> List[str]:
        out = []
        for c in _claims(entity, prop):
            v = c["mainsnak"]["datavalue"]["value"]
            lab = _label(labels.get(v.get("id", ""))) if isinstance(v, dict) else ""
            if lab and lab not in out:
                out.append(lab)
        return out

    for prop in ("P569", "P570"):
        for c in _claims(entity, prop)[:1]:
            facts.append({"label": _PROPS[prop], "value": format_time(c["mainsnak"]["datavalue"]["value"])})
    for prop in ("P19", "P27", "P106", "P69", "P108", "P1830", "P169", "P488"):
        vals = names(prop)
        if vals:
            facts.append({"label": _PROPS[prop], "value": "; ".join(vals[:6])})
    worth = []
    for c in _claims(entity, "P2218"):
        v = c["mainsnak"]["datavalue"]["value"]
        unit = v.get("unit", "").rsplit("/", 1)[-1]
        when = _qualifier_time(c, "P585")
        worth.append((when, _money(v.get("amount", ""), _label(labels.get(unit), unit)), when))
    for when, text, _ in sorted(worth, key=lambda t: t[0], reverse=True)[:6]:
        facts.append({"label": "Net worth", "value": text + (" (as of %s)" % when if when else " (date not stated)")})

    related = {"companies": [], "places": []}
    for prop in ("P108", "P1830", "P169", "P488"):
        for c in _claims(entity, prop):
            qid = c["mainsnak"]["datavalue"]["value"].get("id", "")
            lab, title = _label(labels.get(qid)), _enwiki(labels.get(qid))
            if lab and (lab, title) not in related["companies"]:
                related["companies"].append((lab, title))
    for c in _claims(entity, "P19"):
        qid = c["mainsnak"]["datavalue"]["value"].get("id", "")
        lab = _label(labels.get(qid))
        if lab:
            related["places"].append((lab, _enwiki(labels.get(qid))))
    return {"facts": facts, "related": related, "label": _label(entity)}


def fetch_person_facts(client, qid: str) -> Optional[Dict[str, Any]]:
    ents = fetch_entities(client, [qid])
    entity = ents.get(qid)
    if not entity or "missing" in entity or not entity.get("claims"):
        return None
    labels = fetch_entities(client, _item_ids(entity))
    result = extract_facts(entity, labels)
    result["qid"] = qid
    return result


def today_iso() -> str:
    return dt.date.today().isoformat()
