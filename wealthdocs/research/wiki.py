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


_DROP_SECTIONS = _JUNK_SECTIONS | {"in popular culture", "awards and honors", "awards and honours", "honors",
                                   "honours", "awards", "publications", "works", "filmography", "discography",
                                   "selected works", "accolades", "recognition", "references and notes", "citations"}
_HIGH = re.compile(r"early|childhood|background|education|career|found|business|compan|history|rise|expan|acqui|"
                   r"turning|controvers|critic|legal|lawsuit|litigation|bankrupt|crisis|fail|setback|scandal|declin|"
                   r"depart|resign|ousted|fired|return|invest|wealth|net worth|leadership|strategy|innovation|"
                   r"competition|investigation|dispute|challenge|downturn|recession|crash|merger|ipo|growth|"
                   r"success|product|ventures?", re.I)
_LOW = re.compile(r"personal life|family|philanthrop|charit|legacy|politic|views|health|death|hobb|"
                  r"residence|relationships|private life|religion|speeches", re.I)


def _level(heading: str) -> int:
    m = re.match(r"(=+)", heading)
    return len(m.group(1)) if m else 1


def _weight(heading: str) -> str:
    name = re.sub(r"=", "", heading).strip()
    if _LOW.search(name) and not _HIGH.search(name):
        return "low"
    return "high" if _HIGH.search(name) else "normal"


def trim_article(text: str, limit: int = PER_SOURCE_LIMIT) -> str:
    """Section-aware trim. Drops boilerplate and trivia sections, then gives every remaining section a
    guaranteed share (more for early life, founding, career, setbacks and legal/controversy sections, less
    for personal life and honours) and spreads the rest by size. Output keeps the article's order and
    headings, so late sections (failures, comebacks) are never cut off by a simple head truncation."""
    secs = []  # [heading, body, level, class]
    for heading, body in split_sections(text):
        name = re.sub(r"=", "", heading).strip().lower()
        if name in _DROP_SECTIONS:
            continue
        secs.append([heading, body, _level(heading) if heading else 0, _weight(heading) if heading else "lead"])
    # keep an empty heading only when a deeper sub-section follows it
    kept = []
    for i, (h, b, lvl, cls) in enumerate(secs):
        if b or not h:
            kept.append([h, b, lvl, cls])
        elif i + 1 < len(secs) and secs[i + 1][2] > lvl:
            kept.append([h, b, lvl, cls])
    overhead = sum(len(h) + 3 for h, _, _, _ in kept)
    if overhead + sum(len(b) for _, b, _, _ in kept) <= limit:
        return "\n\n".join(((h + "\n") if h else "") + b for h, b, _, _ in kept).strip()
    avail = max(limit - overhead, limit // 2)
    floor_for = {"lead": 1800, "high": 800, "normal": 450, "low": 220}
    budget = [min(len(b), floor_for[c]) for _, b, _, c in kept]
    if sum(budget) > avail:  # very many sections: shrink the floors evenly, never below 150 characters
        scale = avail / float(sum(budget))
        budget = [min(len(b), max(150, int(x * scale))) for x, (_, b, _, _) in zip(budget, kept)]
    mult = {"lead": 1.0, "high": 2.0, "normal": 1.0, "low": 0.35}
    for _ in range(6):  # hand out what is left, in proportion to unused text x importance
        spare = avail - sum(budget)
        if spare <= 50:
            break
        want = [(len(b) - x) * mult[c] for x, (_, b, _, c) in zip(budget, kept)]
        total = sum(want)
        if total <= 0:
            break
        for i, w in enumerate(want):
            budget[i] = min(len(kept[i][1]), budget[i] + int(spare * w / total))
    out = []
    for (h, b, _, _), cap in zip(kept, budget):
        body = _cut(b, cap) if len(b) > cap else b
        out.append(((h + "\n") if h else "") + body)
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
    """Usable claims only: tolerates missing or malformed Wikidata structures."""
    out = []
    claims = entity.get("claims", {}) if isinstance(entity, dict) else {}
    for c in (claims.get(prop, []) if isinstance(claims, dict) else []):
        try:
            snak = c["mainsnak"]
            if c.get("rank") != "deprecated" and snak.get("snaktype") == "value" and "value" in snak["datavalue"]:
                out.append(c)
        except (KeyError, TypeError, AttributeError):
            continue
    return out


def _item_ids(entity: Dict[str, Any]) -> List[str]:
    ids: List[str] = []
    for prop in _ITEM_PROPS + ("P2218",):
        for c in _claims(entity, prop):
            v = c["mainsnak"]["datavalue"]["value"]
            if not isinstance(v, dict):
                continue
            if prop == "P2218":
                unit = str(v.get("unit", ""))
                if unit.startswith("http"):
                    ids.append(unit.rsplit("/", 1)[-1])
            elif "id" in v:
                ids.append(str(v["id"]))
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
    raw = str(value.get("time", "")) if isinstance(value, dict) else ""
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
        try:
            if snak.get("snaktype") == "value":
                return format_time(snak["datavalue"]["value"])
        except (KeyError, TypeError, AttributeError):
            continue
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
            when = format_time(c["mainsnak"]["datavalue"]["value"])
            if when:
                facts.append({"label": _PROPS[prop], "value": when})
    for prop in ("P19", "P27", "P106", "P69", "P108", "P1830", "P169", "P488"):
        vals = names(prop)
        if vals:
            facts.append({"label": _PROPS[prop], "value": "; ".join(vals[:6])})
    worth = []
    for c in _claims(entity, "P2218"):
        v = c["mainsnak"]["datavalue"]["value"]
        if not isinstance(v, dict) or not v.get("amount"):
            continue
        unit = str(v.get("unit", "")).rsplit("/", 1)[-1]
        when = _qualifier_time(c, "P585")
        worth.append((when, _money(str(v.get("amount", "")), _label(labels.get(unit), unit)), when))
    for when, text, _ in sorted(worth, key=lambda t: t[0], reverse=True)[:6]:
        facts.append({"label": "Net worth", "value": text + (" (as of %s)" % when if when else " (date not stated)")})

    related = {"companies": [], "places": []}
    for prop in ("P108", "P1830", "P169", "P488"):
        for c in _claims(entity, prop):
            v = c["mainsnak"]["datavalue"]["value"]
            qid = v.get("id", "") if isinstance(v, dict) else ""
            lab, title = _label(labels.get(qid)), _enwiki(labels.get(qid))
            if lab and (lab, title) not in related["companies"]:
                related["companies"].append((lab, title))
    for c in _claims(entity, "P19"):
        v = c["mainsnak"]["datavalue"]["value"]
        qid = v.get("id", "") if isinstance(v, dict) else ""
        lab = _label(labels.get(qid))
        if lab:
            related["places"].append((lab, _enwiki(labels.get(qid))))
    return {"facts": facts, "related": related, "label": _label(entity)}


def fetch_person_facts(client, qid: str) -> Optional[Dict[str, Any]]:
    """Facts for a Wikidata item. None when the item is missing or unusable. Network errors propagate
    (the caller decides); malformed claim structures never do."""
    ents = fetch_entities(client, [qid])
    entity = ents.get(qid)
    if not isinstance(entity, dict) or "missing" in entity or not entity.get("claims"):
        return None
    try:
        labels = fetch_entities(client, _item_ids(entity))
        result = extract_facts(entity, labels)
    except (KeyError, TypeError, AttributeError, ValueError):
        return None
    result["qid"] = qid
    result["enwiki"] = _enwiki(entity)
    return result


def today_iso() -> str:
    return dt.date.today().isoformat()


# ---- companies mentioned in a person's article ----------------------------------------------------
_COMPANY_CAT = re.compile(r"compan|conglomerate|corporation|\bbrands?\b|retailers|manufacturers|holding|start-?ups|"
                          r"airlines|\bbanks\b|\bfirms\b|enterprises|multinational|chaebol|zaibatsu|e-commerce", re.I)
_NOT_COMPANY_CAT = re.compile(r"people|births|deaths|alumni|players|teams|franchises|films|songs|albums|"
                              r"universities|schools|colleges|stadiums|amusement|theme park|resorts|slums|"
                              r"villages|cities|districts|neighbou?rhoods|towns|rivers|lists of|magazines|newspapers|"
                              r"websites|publications|rankings|awards", re.I)


def linked_titles(client, title: str) -> List[str]:
    data = client.wikipedia({"action": "query", "prop": "links", "titles": title, "pllimit": "max",
                             "plnamespace": 0, "redirects": 1})
    out: List[str] = []
    for page in data.get("query", {}).get("pages", []):
        out += [l["title"] for l in page.get("links", []) if l.get("title")]
    return out


def company_like(client, titles: List[str]) -> Dict[str, bool]:
    """title -> True when the article sits in company-type Wikipedia categories (and not team/place ones)."""
    result: Dict[str, bool] = {}
    for i in range(0, len(titles), 20):
        chunk = titles[i:i + 20]
        data = client.wikipedia({"action": "query", "prop": "categories", "titles": "|".join(chunk),
                                 "cllimit": "max", "clshow": "!hidden", "redirects": 1})
        q = data.get("query", {})
        names = {x["to"]: x["from"] for x in q.get("redirects", [])}
        for page in q.get("pages", []):
            cats = [c.get("title", "") for c in page.get("categories", [])]
            ok = any(_COMPANY_CAT.search(c) for c in cats) and not any(_NOT_COMPANY_CAT.search(c) for c in cats)
            result[page.get("title", "")] = ok
            if page.get("title") in names:
                result[names[page["title"]]] = ok
    return result


def lead_companies(client, page_title: str, text: str, extra: List[str], limit: int = 3) -> List[str]:
    """Companies a person is associated with, in the order the article's lead mentions them, then `extra`
    (Wikidata employers/owned companies). Every title is checked to be company-like."""
    lead = text[:3500]
    linked = [t for t in linked_titles(client, page_title) if t != page_title and t in lead]
    linked.sort(key=lambda t: lead.index(t))
    cands = list(dict.fromkeys(linked[:15] + list(extra)))
    if not cands:
        return []
    flags = company_like(client, cands)
    return [t for t in cands if flags.get(t)][:limit]
