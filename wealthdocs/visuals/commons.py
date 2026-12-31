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


BAD_TITLE_WORDS = (
    "logo", "wordmark", "emblem", "seal of", "coat of arms", "icon", "signature", "autograph", "stamp",
    "banknote", "coin ", "map of", " map ", "flag of", "diagram", "chart", "screenshot", "poster",
    "book cover", "cover of", "gravestone", "grave of", "cartoon", "caricature", "sketch", "comic",
)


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
    score: float = 0.0
    lead: bool = False
    key: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)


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
    low_title = " " + title.lower() + " "
    for bad in BAD_TITLE_WORDS:
        if bad in low_title:
            return None, f"title looks like '{bad.strip()}'"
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

class Client:
    """Small polite client: one request at a time, spacing, backoff on 429/5xx."""

    def __init__(self, session: Optional[requests.Session] = None, delay: float = 0.4, retries: int = 4):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.delay = delay
        self.retries = retries
        self._last = 0.0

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
            self._wait()
            try:
                resp = self.session.get(url, params=params, timeout=30, stream=stream, headers=headers)
            except requests.RequestException as exc:
                last = type(exc).__name__
            else:
                if resp.status_code == 429 or resp.status_code >= 500:
                    try:
                        wait = max(wait, min(float(resp.headers.get("Retry-After", 0)), 30))
                    except ValueError:
                        pass
                    last = f"HTTP {resp.status_code}"
                elif resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code} from {url.split('?')[0]}")
                else:
                    return resp
            if attempt < self.retries:
                time.sleep(wait)
                wait = min(wait * 2, 30)
        raise RuntimeError(f"request failed ({last}): {url.split('?')[0]}")

    def api(self, url: str, params: dict) -> dict:
        p = dict(params)
        p.update({"format": "json", "formatversion": "2", "maxlag": "5"})
        return self.request(url, p).json()


IMAGEINFO = {
    "prop": "imageinfo",
    "iiprop": "url|size|mime|extmetadata",
    "iiurlwidth": str(THUMB_WIDTH),
    "iiextmetadatafilter": "LicenseShortName|LicenseUrl|UsageTerms|Artist|Credit|ImageDescription|ObjectName|"
                           "Restrictions|NonFree|Categories",
}


class Commons:
    def __init__(self, allowed: Iterable[str], client: Optional[Client] = None):
        self.allowed = list(allowed) or DEFAULT_ALLOWED
        self.client = client or Client()
        self.rejected: List[Tuple[str, str]] = []
        self._cache: Dict[str, List[Candidate]] = {}

    # -- fetching ----------------------------------------------------------
    def _from_pages(self, pages: List[dict]) -> List[Candidate]:
        out = []
        for page in pages:
            if page.get("missing") or not page.get("imageinfo"):
                continue
            cand, why = evaluate(page, self.allowed)
            if cand is None:
                self.rejected.append((page.get("title", "?"), why))
            else:
                out.append(cand)
        return out

    def search(self, query: str, limit: int = 12) -> List[Candidate]:
        params = {"action": "query", "generator": "search", "gsrnamespace": "6",
                  "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": str(limit)}
        params.update(IMAGEINFO)
        data = self.client.api(COMMONS_API, params)
        return self._from_pages((data.get("query") or {}).get("pages") or [])

    def files(self, titles: List[str]) -> List[Candidate]:
        out: List[Candidate] = []
        for i in range(0, len(titles), 20):
            params = {"action": "query", "titles": "|".join(titles[i:i + 20])}
            params.update(IMAGEINFO)
            data = self.client.api(COMMONS_API, params)
            out.extend(self._from_pages((data.get("query") or {}).get("pages") or []))
        return out

    def wikipedia_images(self, wikipedia_title: str) -> Tuple[List[str], str]:
        """(file titles used in the article, lead image file title)."""
        data = self.client.api(WIKIPEDIA_API, {
            "action": "query", "titles": wikipedia_title, "redirects": "1",
            "prop": "pageimages|images", "piprop": "name", "imlimit": "40"})
        pages = (data.get("query") or {}).get("pages") or []
        if not pages or pages[0].get("missing"):
            return [], ""
        page = pages[0]
        lead = page.get("pageimage", "")
        files = [i["title"] for i in page.get("images", []) if i.get("title", "").lower().endswith(
            (".jpg", ".jpeg", ".png", ".webp"))]
        return files, ("File:" + lead.replace("_", " ") if lead else "")

    # -- high level ----------------------------------------------------------
    def for_entity(self, name: str, kind: str, wikipedia_title: str = "", extra_query: str = "") -> List[Candidate]:
        """Relevant, licensed candidates for a named person/company/place, best first."""
        ck = f"{kind}|{name}|{wikipedia_title}|{extra_query}"
        if ck in self._cache:
            return self._cache[ck]
        cands: Dict[str, Candidate] = {}

        def add(items: List[Candidate], lead_title: str = "") -> None:
            for c in items:
                if lead_title and c.title.replace("_", " ") == lead_title:
                    c.lead = True
                if c.key not in cands or c.lead:
                    cands[c.key] = c

        try:
            if kind in ("person", "company", "place"):
                files, lead = self.wikipedia_images(wikipedia_title or name)
                if lead and lead not in files:
                    files.insert(0, lead)
                if files:
                    add(self.files(files[:40]), lead)
            query = f'"{name}"' + (f" {extra_query}" if extra_query else "")
            add(self.search(query))
        except Exception as exc:  # network trouble must never stop the video
            log.warning("Commons lookup failed for %s: %s", name, exc)
        good = []
        for c in cands.values():
            # The lead image of the subject's own article is the identity photo; every other
            # file must name the subject (all name tokens in title, description or categories).
            if c.lead or name_matches(name, c) >= 2:
                c.score = score(c, name, kind)
                good.append(c)
        good.sort(key=lambda c: -c.score)
        self._cache[ck] = good
        return good

    def download(self, cand: Candidate, dest: "Path") -> "Path":  # noqa: F821
        resp = self.client.request(cand.image_url, stream=True)
        with open(dest, "wb") as fh:
            for chunk in resp.iter_content(1 << 16):
                fh.write(chunk)
        return dest
