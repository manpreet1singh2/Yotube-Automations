"""Wikimedia Commons provider (MediaWiki API, no key) and the licence filter."""
from __future__ import annotations

import html
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

log = logging.getLogger("wealthdocs.visuals")

USER_AGENT = "wealthdocs/1.0 (YouTube documentary bot)"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
MIN_WIDTH = 1000
MAX_DOWNLOAD = 40_000_000
THUMB_WIDTH = 1920
OK_MIME = {"image/jpeg", "image/png", "image/webp"}
DEFAULT_ALLOWED = ["Public domain", "CC0", "CC BY"]


# --- HTML / text helpers ------------------------------------------------------

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def strip_html(value: Any) -> str:
    """Plain text from an extmetadata field (Artist is often an HTML link)."""
    if value is None:
        return ""
    text = re.sub(r"<br\s*/?>", ", ", str(value), flags=re.I)
    text = re.sub(r"</(p|div|li)>", " ", text, flags=re.I)
    text = _TAG.sub("", text)
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    text = _WS.sub(" ", text).strip(" ,;\n\t")
    return text


def norm(text: str) -> str:
    """Lowercase ASCII-folded alphanumerics for name matching."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


# --- licence filter ------------------------------------------------------------

def _canonical_license(short: str, usage_terms: str = "") -> str:
    """Map a Commons LicenseShortName to a family: PD, CC0, CC BY, CC BY-SA, or the raw
    lowercase string for anything else (which is never accepted by default)."""
    s = (short or "").strip().lower().replace("_", " ")
    s = re.sub(r"\s+", " ", s)
    if not s:
        return ""
    if re.match(r"^(cc0|cc[- ]zero)", s) or "public domain dedication" in s and "cc" in s:
        return "CC0"
    if re.match(r"^(public domain|pd([- ]|$)|no restrictions)", s) or s.startswith("public-domain"):
        return "Public domain"
    m = re.match(r"^cc[- ]by((?:[- ][a-z]{2})*)[- ]?(\d(?:\.\d)?)?(?:[- ].*)?$", s)
    if m:
        mods = m.group(1).replace("-", " ").split()
        if not mods:
            return "CC BY"
        if mods == ["sa"]:
            return "CC BY-SA"
        return "CC " + "-".join(["BY"] + [x.upper() for x in mods])  # NC / ND: never allowed
    return s


def license_family(short: str, usage_terms: str = "") -> str:
    return _canonical_license(short, usage_terms)


def license_ok(short: str, allowed: Iterable[str], usage_terms: str = "") -> bool:
    """True only when the licence family is in ``allowed`` ("Public domain", "CC0", "CC BY",
    and "CC BY-SA" only if listed). Fair use, NC, ND, GFDL-only etc. are never accepted."""
    fam = _canonical_license(short, usage_terms)
    if not fam:
        return False
    low = (short + " " + (usage_terms or "")).lower()
    if "fair use" in low or "non-free" in low or "nonfree" in low:
        return False
    allowed_norm = {a.strip().lower() for a in allowed}
    return fam.lower() in allowed_norm


BAD_TITLE_RE = re.compile(
    r"\b(logos?|wordmark|emblem|seal|coats? of arms|icons?|signatures?|autographs?|stamps?|banknotes?|coins?|"
    r"maps?|flags?|diagrams?|charts?|graphs?|plots?|infographics?|screenshots?|posters?|flyers?|brochures?|banners?|"
    r"advertisements?|book covers?|covers?|gravestones?|graves?|cartoons?|caricatures?|sketch(es)?|comics?|"
    r"scans?|scanned|newspapers?|documents?|certificates?|letters?|manuscripts?|pages?|tables?|slides?|"
    r"drawings?|paintings?|illustrations?|engravings?|lithographs?|stock certificates?|svg|pdf|"
    r"badges?|plaques?|signs?|signage|labels?|stickers?|nameplates?|tickets?|receipts?)\b", re.I)
# Titles that name these are fine for historical-event pictures (an engraving of a stock crash is legitimate).
BAD_TITLE_WORDS = ()


@dataclass
class Candidate:
    title: str  # "File:Name.jpg"
    page_url: str
    image_url: str
    width: int
    height: int
    mime: str
    author: str
    license: str
    license_url: str
    description: str
    categories: str
    year: int = 0
    pageid: int = 0
    tie: str = ""  # how it is tied to the subject: lead | category | article | search
    depicts: Any = field(default_factory=set)  # Wikidata ids from structured data (P180)
    score: float = 0.0
    lead: bool = False
    key: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)


def _year(text: str) -> int:
    m = re.search(r"\b(1[89]\d\d|20\d\d)\b", text or "")
    return int(m.group(1)) if m else 0


def evaluate(info: Dict[str, Any], allowed: Iterable[str]) -> Tuple[Optional[Candidate], str]:
    """Turn one imageinfo page into a Candidate, or (None, reason). Pure: easy to test."""
    title = info.get("title", "")
    ii = (info.get("imageinfo") or [{}])[0]
    meta = ii.get("extmetadata") or {}

    def val(key: str) -> str:
        return strip_html((meta.get(key) or {}).get("value", ""))

    short = val("LicenseShortName")
    terms = val("UsageTerms")
    if not license_ok(short, allowed, terms):
        return None, f"licence '{short or 'unknown'}' not allowed"
    if val("NonFree").lower() in ("true", "1", "yes"):
        return None, "non-free flag"
    restrictions = val("Restrictions").lower()
    if "trademark" in restrictions:
        return None, "trademarked (restrictions)"
    mime = (ii.get("mime") or "").lower()
    if mime not in OK_MIME:
        return None, f"mime {mime}"
    width, height = int(ii.get("width") or 0), int(ii.get("height") or 0)
    if width < MIN_WIDTH:
        return None, f"too small ({width}px)"
    if height < 400:
        return None, "too short"
    m = BAD_TITLE_RE.search(title[5:] if title.startswith("File:") else title)
    if m:
        return None, f"title looks like '{m.group(0).lower()}'"
    cats = val("Categories").lower()
    if re.search(r"\blogos?\b|trademark", cats):
        return None, "logo category"
    image_url = ii.get("thumburl") or ii.get("url") or ""
    if not image_url:
        return None, "no url"
    author = val("Artist") or val("Credit") or ""
    if len(author) > 160:
        author = author[:157].rstrip() + "..."
    cand = Candidate(
        title=title,
        page_url=ii.get("descriptionurl") or "https://commons.wikimedia.org/wiki/" + title.replace(" ", "_"),
        image_url=image_url,
        width=width,
        height=height,
        mime=mime,
        author=author or "Unknown author",
        license=short,
        license_url=val("LicenseUrl"),
        description=val("ImageDescription") or val("ObjectName") or title[5:],
        categories=val("Categories"),
        year=_year(val("DateTimeOriginal") or val("DateTime")),
        pageid=int(info.get("pageid") or 0),
    )
    cand.key = title
    return cand, ""


def name_matches(name: str, cand: Candidate) -> int:
    """0 = no relation, 1 = surname/last token only, 2 = every token of the name appears
    in title/description/categories, 3 = every token appears in the file title."""
    tokens = [t for t in norm(name).split() if len(t) > 1]
    if not tokens:
        return 0
    title = " " + norm(cand.title[5:]) + " "
    hay = title + norm(cand.description) + " " + norm(cand.categories) + " "
    if all(" " + t + " " in title for t in tokens):
        return 3
    if all(" " + t + " " in hay for t in tokens):
        return 2
    if " " + tokens[-1] + " " in hay and len(tokens) > 1:
        return 1
    return 0


def score(cand: Candidate, name: str, kind: str) -> float:
    m = name_matches(name, cand)
    sc = m * 10.0
    if cand.lead:
        sc += 8
    if cand.width >= 1920:
        sc += 2
    aspect = cand.width / max(1, cand.height)
    if 1.2 <= aspect <= 2.0:
        sc += 1
    if kind == "person" and aspect > 2.2:
        sc -= 3
    if kind == "person" and re.search(r"\b(and|with|meets?|meeting|&|vs)\b", cand.title[5:].lower()):
        sc -= 6  # probably several people: prefer a solo portrait
    return sc


# --- HTTP ----------------------------------------------------------------------

class BudgetExceeded(RuntimeError):
    """The overall time budget for visuals is spent; callers fall back to generated cards."""


class SearchBusy(RuntimeError):
    """Commons' search backend (CirrusSearch) is overloaded. Not a network failure: other API paths still work."""


class Client:
    """Small polite client: one request at a time, spacing, backoff on 429/5xx."""

    def __init__(self, session: Optional[requests.Session] = None, delay: float = 0.3, retries: int = 3,
                 deadline: Optional[float] = None):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.delay = delay
        self.retries = retries
        self._last = 0.0
        self.deadline = deadline  # time.time() value after which every request fails fast

    def _wait(self) -> None:
        gap = time.time() - self._last
        if gap < self.delay:
            time.sleep(self.delay - gap)
        self._last = time.time()

    def request(self, url: str, params: Optional[dict] = None, stream: bool = False,
                headers: Optional[dict] = None) -> requests.Response:
        """GET with retries. Error text never includes the URL or query (it may hold an API key)."""
        wait = 2.0
        last = "error"
        for attempt in range(self.retries + 1):
            if self.deadline is not None and time.time() > self.deadline:
                raise BudgetExceeded("time budget exhausted")
            self._wait()
            try:
                resp = self.session.get(url, params=params, timeout=(10, 25), stream=stream, headers=headers)
            except requests.RequestException as exc:
                last = type(exc).__name__
            else:
                if resp.status_code == 429 or resp.status_code >= 500:
                    try:
                        wait = max(wait, min(float(resp.headers.get("Retry-After", 0)), 20))
                    except ValueError:
                        pass
                    last = f"HTTP {resp.status_code}"
                elif resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code} from {url.split('?')[0]}")
                else:
                    return resp
            if attempt < self.retries:
                time.sleep(wait)
                wait = min(wait * 2, 20)
        raise RuntimeError(f"request failed ({last}): {url.split('?')[0]}")

    def api(self, url: str, params: dict) -> dict:
        """MediaWiki API call. API-level errors arrive as HTTP 200 with an ``error`` object (notably
        ``maxlag`` when the servers are busy): retry those after a pause instead of treating them as
        "no results"."""
        p = dict(params)
        p.update({"format": "json", "formatversion": "2", "maxlag": "10"})
        for attempt in range(4):
            data = self.request(url, p).json()
            err = data.get("error") if isinstance(data, dict) else None
            if not err:
                return data if isinstance(data, dict) else {}
            code = str(err.get("code", "error")) if isinstance(err, dict) else "error"
            busy_search = code == "cirrussearch-too-busy-error" and attempt < 1
            if (code in ("maxlag", "ratelimited", "readonly") and attempt < 3) or busy_search:
                if self.deadline is not None and time.time() > self.deadline:
                    raise BudgetExceeded("time budget exhausted")
                time.sleep(min(5.0 * (attempt + 1), 15.0))
                continue
            if code.startswith("cirrussearch"):
                raise SearchBusy(code)
            raise RuntimeError(f"API error {code}")
        raise RuntimeError("API error")


IMAGEINFO = {
    "prop": "imageinfo",
    "iiprop": "url|size|mime|extmetadata",
    "iiurlwidth": str(THUMB_WIDTH),
    "iiextmetadatafilter": "LicenseShortName|LicenseUrl|UsageTerms|Artist|Credit|ImageDescription|ObjectName|"
                           "Restrictions|NonFree|Categories|DateTimeOriginal|DateTime",
}


STOP = set("a an the of and or in on at for to with from by is are was were this that image photo photograph picture "
           "view file jpg jpeg png at near new old big small modern".split())
# Words that start a capitalised pair but are not people (used by other_people_named).
NOT_PEOPLE = set("""new york united states national park stock exchange business school university city hall
head office annual meeting general motors world bank supreme court white house wall street silicon valley
asia pacific south africa middle east north america south america great depression black monday""".split())


def tokens(text: str) -> List[str]:
    return [t for t in norm(text).split() if len(t) > 2 and t not in STOP]


def other_people_named(text: str, subject: str, known: Iterable[str] = ()) -> List[str]:
    """Capitalised two/three-word names in ``text`` that are not the subject or a known entity.
    Deterministic and deliberately simple: used to refuse images whose description names only others."""
    skip = {norm(subject)} | {norm(k) for k in known}
    subj_tokens = set(norm(subject).split())
    found = []
    for m in re.finditer(r"\b([A-Z][a-z]{2,}(?:\s+[A-Z]\.?)?(?:\s+[A-Z][a-z]{2,}))\b", text or ""):
        name = m.group(1)
        n = norm(name)
        words = n.split()
        if n in skip or any(w in subj_tokens for w in words):
            continue
        if any(w in NOT_PEOPLE for w in words) or any(n in k or k in n for k in skip if k):
            continue
        found.append(name)
    return found


def is_group_title(title: str) -> bool:
    return bool(re.search(r"\b(and|with|meets?|meeting|&|vs|together|family|group|panel|team)\b",
                          title[5:].lower() if title.startswith("File:") else title.lower()))


def person_tie(cand: Candidate, name: str, qid: str = "", known: Iterable[str] = ()) -> Tuple[int, str]:
    """How firmly a file is tied to the named person: (level, why). 0 means do not use.
    4 depicts (P180) names them; 3 lead image / their own category / full name in the file title;
    2 full name in description or categories (rejected if the description names only other people)."""
    if qid and qid in cand.depicts:
        return 4, "depicts"
    m = name_matches(name, cand)
    if cand.lead:
        return 3, "lead image"
    structured_other = bool(cand.depicts) and bool(qid) and qid not in cand.depicts
    if cand.tie == "category" and not structured_other:
        return 3, "subject category"
    if m == 3:
        return 3, "name in title"
    if m == 2:
        desc_has_name = name_matches(name, Candidate(cand.title, "", "", 0, 0, "", "", "", "", cand.description, "")) >= 2
        others = other_people_named(cand.title[5:] + ". " + cand.description, name, known)
        if structured_other:
            return 0, "structured data depicts others"
        if others and not desc_has_name:
            return 0, "description names only other people: " + ", ".join(others[:2])
        return 2, "name in description/categories"
    return 0, "no tie"


def query_relevance(query: str, cand: Candidate) -> float:
    """Share of the query's informative words found in title, description or categories (0..1)."""
    q = tokens(query)
    if not q:
        return 0.0
    hay = " " + norm(cand.title[5:] + " " + cand.description + " " + cand.categories) + " "
    stem = lambda w: w[:-1] if w.endswith("s") and len(w) > 4 else w  # noqa: E731
    hits = sum(1 for w in q if (" " + w + " ") in hay or (" " + stem(w)) in hay)
    return hits / float(len(q))


def photo_score(cand: Candidate, historic_ok: bool) -> float:
    sc = 0.0
    if cand.width >= 1920:
        sc += 3
    elif cand.width >= 1400:
        sc += 1.5
    aspect = cand.width / max(1, cand.height)
    if 1.3 <= aspect <= 2.0:
        sc += 3
    elif aspect < 0.9:
        sc -= 2
    elif aspect > 2.4:
        sc -= 3
    if cand.year and not historic_ok:
        sc += 2 if cand.year >= 2008 else (-3 if cand.year < 1995 else 0)
    return sc


USEFUL_SUBCATS = re.compile(r"headquarters|building|factory|plant|store|shop|product|campus|skyline|views?|port|terminal|"
                            r"tower|refiner|mine|airport|station|aerial|exterior|interior|offices?|centre|center|"
                            r"stadium|bridge|street|market|panorama|landmarks?|architecture", re.I)


class Commons:
    def __init__(self, allowed: Iterable[str], client: Optional[Client] = None):
        self.allowed = list(allowed) or DEFAULT_ALLOWED
        self.client = client or Client()
        self.rejected: List[Tuple[str, str]] = []
        self._cache: Dict[str, List[Candidate]] = {}
        self.qids: Dict[str, str] = {}
        self.search_busy = 0  # consecutive 'search too busy' answers; after 3 searches are skipped
        self.errors = 0  # lookups that failed outright (network down, API errors)

    # -- fetching ----------------------------------------------------------
    def _from_pages(self, pages: List[dict], tie: str = "search") -> List[Candidate]:
        out = []
        for page in pages:
            try:
                if page.get("missing") or not page.get("imageinfo"):
                    continue
                cand, why = evaluate(page, self.allowed)
            except Exception as exc:  # malformed metadata must never stop a run
                self.rejected.append((str(page.get("title", "?")), f"malformed: {type(exc).__name__}"))
                continue
            if cand is None:
                self.rejected.append((page.get("title", "?"), why))
            else:
                cand.tie = tie
                out.append(cand)
        return out

    def _pages(self, params: dict) -> List[dict]:
        data = self.client.api(COMMONS_API, params)
        pages = (data.get("query") or {}).get("pages") or []
        return pages if isinstance(pages, list) else list(pages.values())

    def search(self, query: str, limit: int = 12, tie: str = "search") -> List[Candidate]:
        if self.search_busy >= 3:
            return []
        params = {"action": "query", "generator": "search", "gsrnamespace": "6",
                  "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": str(limit)}
        params.update(IMAGEINFO)
        try:
            found = self._from_pages(self._pages(params), tie)
        except SearchBusy:
            self.search_busy += 1
            log.info("Commons search busy (%d)", self.search_busy)
            return []
        self.search_busy = 0
        return found

    def files(self, titles: List[str], tie: str = "article") -> List[Candidate]:
        out: List[Candidate] = []
        for i in range(0, len(titles), 20):
            params = {"action": "query", "titles": "|".join(titles[i:i + 20])}
            params.update(IMAGEINFO)
            out.extend(self._from_pages(self._pages(params), tie))
        return out

    def find_category(self, name: str, exact: bool) -> str:
        """Commons category for a name: exact title match for people, prefix match ("Omaha, Nebraska") otherwise."""
        if self.search_busy >= 3:
            return ""
        try:
            data = self.client.api(COMMONS_API, {"action": "query", "list": "search", "srnamespace": "14",
                                                  "srsearch": name, "srlimit": "6"})
        except SearchBusy:
            self.search_busy += 1
            return ""
        want = norm(name)
        for hit in (data.get("query") or {}).get("search") or []:
            title = hit.get("title", "")
            n = norm(title.replace("Category:", "", 1))
            if n == want or (not exact and (n.startswith(want + " ") and len(n.split()) <= len(want.split()) + 2)):
                return title
        return ""

    def category_files(self, category: str, limit: int = 40) -> List[Candidate]:
        params = {"action": "query", "generator": "categorymembers", "gcmtitle": category,
                  "gcmtype": "file", "gcmlimit": str(limit)}
        params.update(IMAGEINFO)
        return self._from_pages(self._pages(params), "category")

    def subcategories(self, category: str, limit: int = 40) -> List[str]:
        data = self.client.api(COMMONS_API, {"action": "query", "list": "categorymembers", "cmtitle": category,
                                              "cmtype": "subcat", "cmlimit": str(limit)})
        return [m["title"] for m in (data.get("query") or {}).get("categorymembers") or []]

    def wikipedia_images(self, wikipedia_title: str) -> Tuple[List[str], str, str]:
        """(file titles used in the article, lead image file title, Wikidata id)."""
        data = self.client.api(WIKIPEDIA_API, {
            "action": "query", "titles": wikipedia_title, "redirects": "1",
            "prop": "pageimages|images|pageprops", "piprop": "name", "imlimit": "40", "ppprop": "wikibase_item"})
        pages = (data.get("query") or {}).get("pages") or []
        if not pages or pages[0].get("missing"):
            return [], "", ""
        page = pages[0]
        lead = page.get("pageimage", "")
        files = [i["title"] for i in page.get("images", []) if i.get("title", "").lower().endswith(
            (".jpg", ".jpeg", ".png", ".webp"))]
        qid = (page.get("pageprops") or {}).get("wikibase_item", "")
        return files, ("File:" + lead.replace("_", " ") if lead else ""), qid

    def add_depicts(self, cands: List[Candidate]) -> None:
        """Fill ``depicts`` (Wikidata ids from structured data P180) for candidates that have a page id."""
        todo = [c for c in cands if c.pageid]
        for i in range(0, len(todo), 40):
            chunk = todo[i:i + 40]
            try:
                data = self.client.api(COMMONS_API, {"action": "wbgetentities",
                                                     "ids": "|".join("M%d" % c.pageid for c in chunk),
                                                     "props": "claims"})
            except Exception as exc:
                log.info("depicts lookup skipped: %s", exc)
                return
            ents = data.get("entities") or {}
            for c in chunk:
                claims = ((ents.get("M%d" % c.pageid) or {}).get("statements")
                          or (ents.get("M%d" % c.pageid) or {}).get("claims") or {})
                if not isinstance(claims, dict):
                    continue
                for st in claims.get("P180", []) or []:
                    try:
                        c.depicts.add(st["mainsnak"]["datavalue"]["value"]["id"])
                    except (KeyError, TypeError):
                        continue

    # -- high level ----------------------------------------------------------
    def for_entity(self, name: str, kind: str, wikipedia_title: str = "", extra_query: str = "",
                   qid: str = "", known: Iterable[str] = ()) -> List[Candidate]:
        """Relevant, licensed candidates for a named person/company/place/event, best first."""
        known = list(known)
        ck = f"{kind}|{name}|{wikipedia_title}|{extra_query}"
        if ck in self._cache:
            return self._cache[ck]
        cands: Dict[str, Candidate] = {}

        def add(items: List[Candidate], lead_title: str = "") -> None:
            for c in items:
                if lead_title and c.title.replace("_", " ") == lead_title:
                    c.lead = True
                    c.tie = "lead"
                old = cands.get(c.key)
                if old is None or c.lead or (c.tie == "category" and not old.lead):
                    cands[c.key] = c

        try:
            files, lead, found_qid = self.wikipedia_images(wikipedia_title or name)
            qid = qid or found_qid
            if qid:
                self.qids[name] = qid
            if lead and lead not in files:
                files.insert(0, lead)
            if files:
                order = {f.replace("_", " "): i for i, f in enumerate(files[:40])}
                got = self.files(files[:40])
                for c in got:  # position in the article: pictures near the top are the editors' picks
                    c.extra["idx"] = order.get(c.title.replace("_", " "), 40)
                add(got, lead)
        except Exception as exc:
            self.errors += 1
            log.warning("Wikipedia lookup failed for %s: %s", name, exc)
        try:
            if kind in ("person", "company", "place"):
                cat = self.find_category(name, exact=(kind == "person"))
                if cat:
                    members = self.category_files(cat)
                    add(members)
                    if kind != "person":
                        subs = [c for c in self.subcategories(cat) if USEFUL_SUBCATS.search(c)]
                        if len(members) < 6:
                            subs += [c for c in self.subcategories(cat) if c not in subs]
                        for sub in subs[:3]:
                            for c in self.category_files(sub, 25):
                                c.tie = "subcat"  # filed under the subject's category tree: related, less iconic
                                add([c])
            query = f'"{name}"' + (f" {extra_query}" if extra_query else "")
            add(self.search(query))
        except Exception as exc:  # network trouble must never stop the video
            self.errors += 1
            log.warning("Commons lookup failed for %s: %s", name, exc)
        pool = sorted(cands.values(), key=lambda c: (c.lead, c.tie == "category", name_matches(name, c)), reverse=True)[:60]
        if kind == "person":
            self.add_depicts(pool)
        good = []
        for c in pool:
            if kind == "person":
                level, why = person_tie(c, name, qid, known)
                if level == 0:
                    self.rejected.append((c.title, why))
                    continue
            else:
                m = name_matches(name, c)
                if c.lead or c.tie == "category":
                    level = 3  # article lead image / member of the subject's own Commons category
                elif c.tie == "search":
                    level = 3 if m == 3 else 0  # a search hit must carry the name in its file title
                elif c.tie == "article":
                    # companies/events: only files that name them in the title; places may match by description
                    level = 3 if m == 3 else (2 if (m == 2 and kind == "place") else 0)
                else:  # sub-category
                    level = 2 if m >= 2 else 0
                if level < 2:
                    continue
            c.score = level * 10.0 + (8 if c.lead else 0) + photo_score(c, historic_ok=kind in ("person", "event"))
            if "idx" in c.extra:
                c.score += max(0.0, 5.0 - 0.25 * c.extra["idx"])
            if c.tie == "subcat":
                c.score -= 3
            if kind == "person" and is_group_title(c.title):
                c.score -= 8
            good.append(c)
        good.sort(key=lambda c: -c.score)
        self._cache[ck] = good
        return good

    def for_query(self, query: str, min_relevance: float = 0.99, limit: int = 15) -> List[Candidate]:
        """Generic b-roll for an industry/concept phrase. Strict: the words of the query must appear in
        the file's title/description/categories, and the picture must be a modern-looking landscape photo."""
        ck = "q|" + query
        if ck in self._cache:
            return self._cache[ck]
        good: List[Candidate] = []
        try:
            for c in self.search(query, limit=limit):
                rel = query_relevance(query, c)
                in_title = " " + norm(c.title[5:]) + " "
                title_hit = any((" " + w + " ") in in_title or (" " + w.rstrip("s") + " ") in in_title
                                for w in tokens(query))
                if rel < min_relevance or not title_hit:
                    self.rejected.append((c.title, f"query relevance {rel:.2f}"))
                    continue
                if c.width / max(1, c.height) < 1.2:
                    continue
                c.score = rel * 10 + photo_score(c, historic_ok=False)
                good.append(c)
        except Exception as exc:
            self.errors += 1
            log.warning("Commons query failed for %r: %s", query, exc)
        good.sort(key=lambda c: -c.score)
        self._cache[ck] = good
        return good

    def download(self, cand: Candidate, dest: "Path") -> "Path":  # noqa: F821
        resp = self.client.request(cand.image_url, stream=True)
        written = 0
        with open(dest, "wb") as fh:
            for chunk in resp.iter_content(1 << 16):
                written += len(chunk)
                if written > MAX_DOWNLOAD:
                    raise RuntimeError("download too large")
                fh.write(chunk)
        return dest
