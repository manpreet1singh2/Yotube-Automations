"""Wikimedia Commons provider (MediaWiki API, no key) and the licence filter."""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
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
    provider: str = "commons"  # commons | openverse
    media: str = "image"  # image | video
    duration: float = 0.0  # videos only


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


# --- video files -------------------------------------------------------------------

VIDEO_MIME = {"video/webm", "video/ogg", "application/ogg", "video/mp4"}
MIN_VIDEO_SECONDS = 4.0
MIN_VIDEO_HEIGHT = 720
CLIP_SECONDS = 12.0  # only the first seconds of a clip are ever used: fetch just that
MAX_CLIP_BYTES = 60_000_000
# Metadata that marks footage that is not b-roll: screen recordings, slideshows, talking heads, burned-in text.
BAD_VIDEO_RE = re.compile(
    r"\b(screen ?(?:cast|recording|capture)s?|slide ?shows?|slides?|lectures?|presentations?|talks?|webinars?|"
    r"tutorials?|how to|interviews?|press conferences?|speech(?:es)?|keynotes?|debates?|panel|podcast|"
    r"subtitles?|captions?|hardcoded|hard-coded|burned[- ]in|lyrics|karaoke|trailers?|advertisements?|commercials?|"
    r"logos?|intro|outro|title cards?|animations?|animated|simulations?|renders?|rendering|cgi|gifs?|"
    r"powerpoint|infographics?|explainers?|documentary film|news broadcast|livestream|stream|gameplay|"
    r"video games?|let's play|lets play|vlogs?|selfie|webcam|security camera|cctv|dashcam|"
    r"ceo|founder|chairman|president|minister|billionaire|politician|senator|governor|mayor|actor|actress|singer|"
    r"portrait|celebrity)\b", re.I)
PERSON_ROLE_RE = re.compile(r"\b(ceo|founder|chairman|president|minister|billionaire|politician|senator|governor|mayor|actor|"
                            r"actress|singer|portrait|celebrity|wearing|posing|poses|smiling)\b", re.I)
BAD_VIDEO_CATS_RE = re.compile(
    r"screencasts?|slideshows?|lectures?|videos? of people speaking|videos? with (?:hard-?coded )?subtitles|"
    r"animations?|animated|computer[- ]generated|simulation|logo|gameplay|video games|talking head|"
    r"presentations?|interviews?|press conferences?|webcam|vlogs?|trailers?", re.I)


def _pick_derivative(ii: Dict[str, Any], duration: float, max_bytes: int) -> Optional[Dict[str, Any]]:
    """Best transcoded derivative (or the source when it is small): >= 720p, <= 1080p, and the part we fetch
    must fit ``max_bytes``. Returns {src,width,height,bandwidth,key} or None."""
    best = None
    for d in ii.get("derivatives") or []:
        key = str(d.get("transcodekey") or "")
        typ = str(d.get("type") or "").lower()
        if key.endswith(".mpd") or "mpeg4.mov" in key or not (typ.startswith("video/webm") or typ.startswith("video/mp4")):
            continue
        w, h = int(d.get("width") or 0), int(d.get("height") or 0)
        # derivative "width" is the frame width; 16:9 -> 1280 for 720p, 1920 for 1080p
        if w < 1200 or w > 2000 or not d.get("src"):
            continue
        bw = int(d.get("bandwidth") or 0)
        if bw <= 0:
            bw = 6_000_000
        fetch = min(duration, CLIP_SECONDS + 2) * bw / 8.0
        if fetch > max_bytes:
            continue
        cand = {"src": d["src"], "width": w, "height": h or int(w * 9 / 16), "bandwidth": bw, "key": key}
        # prefer 1080p, then 720p; among equals, the smaller bitrate
        rank = (1 if w >= 1800 else 0, -bw)
        if best is None or rank > best[0]:
            best = (rank, cand)
    if best:
        return best[1]
    size = int(ii.get("size") or 0)
    mime = (ii.get("mime") or "").lower()
    w = int(ii.get("width") or 0)
    if ii.get("url") and 0 < size <= max_bytes and 1200 <= w <= 2000 and mime in ("video/webm", "video/mp4"):
        return {"src": ii["url"], "width": w, "height": int(ii.get("height") or 0),
                "bandwidth": int(size * 8 / max(duration, 1.0)), "key": "source"}
    return None


def evaluate_video(info: Dict[str, Any], allowed: Iterable[str], max_bytes: int = MAX_CLIP_BYTES) -> Tuple[Optional[Candidate], str]:
    """Turn one videoinfo page into a Candidate (media="video"), or (None, reason). Pure: easy to test."""
    title = info.get("title", "")
    ii = (info.get("videoinfo") or info.get("imageinfo") or [{}])[0]
    meta = ii.get("extmetadata") or {}

    def val(key: str) -> str:
        return strip_html((meta.get(key) or {}).get("value", ""))

    short, terms = val("LicenseShortName"), val("UsageTerms")
    if not license_ok(short, allowed, terms):
        return None, f"licence '{short or 'unknown'}' not allowed"
    if val("NonFree").lower() in ("true", "1", "yes"):
        return None, "non-free flag"
    if "trademark" in val("Restrictions").lower():
        return None, "trademarked (restrictions)"
    mime = (ii.get("mime") or "").lower()
    if mime not in VIDEO_MIME:
        return None, f"mime {mime}"
    try:
        duration = float(ii.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration < MIN_VIDEO_SECONDS:
        return None, f"too short ({duration:.1f}s)"
    width, height = int(ii.get("width") or 0), int(ii.get("height") or 0)
    if height < MIN_VIDEO_HEIGHT or width < height * 1.2:
        return None, f"not landscape 720p ({width}x{height})"
    name = title[5:] if title.startswith("File:") else title
    desc = val("ImageDescription") or val("ObjectName") or name
    cats = val("Categories")
    m = BAD_VIDEO_RE.search(name + " " + desc)
    if m:
        return None, f"looks like '{m.group(0).lower()}'"
    if BAD_VIDEO_CATS_RE.search(cats):
        return None, "category marks it as not b-roll"
    pick = _pick_derivative(ii, duration, max_bytes)
    if not pick:
        return None, "no 720p/1080p derivative small enough"
    author = val("Artist") or val("Credit") or ""
    if len(author) > 160:
        author = author[:157].rstrip() + "..."
    cand = Candidate(
        title=title, page_url=ii.get("descriptionurl") or "https://commons.wikimedia.org/wiki/" + title.replace(" ", "_"),
        image_url=pick["src"], width=pick["width"], height=pick["height"], mime=mime, author=author or "Unknown author",
        license=short, license_url=val("LicenseUrl"), description=desc, categories=cats,
        year=_year(val("DateTimeOriginal") or val("DateTime")), pageid=int(info.get("pageid") or 0),
        media="video", duration=duration)
    cand.key = "video:" + title
    cand.extra.update({"bandwidth": pick["bandwidth"], "derivative": pick["key"], "source_size": int(ii.get("size") or 0)})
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
                 deadline: Optional[float] = None, cache_dir: Optional[Any] = None):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.delay = delay
        self.retries = retries
        self._last = 0.0
        self.deadline = deadline  # time.time() value after which every request fails fast
        self.cache_dir = Path(cache_dir) if cache_dir else None  # on-disk cache of successful API answers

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

    def _cache_file(self, url: str, params: dict) -> Optional[Path]:
        if not self.cache_dir:
            return None
        key = url + "?" + json.dumps(params, sort_keys=True, ensure_ascii=False)
        return self.cache_dir / ("api_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".json")

    def _cache_get(self, url: str, params: dict) -> Optional[dict]:
        f = self._cache_file(url, params)
        try:
            if f is not None and f.exists():
                data = json.loads(f.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            pass
        return None

    def _cache_put(self, url: str, params: dict, data: dict) -> None:
        f = self._cache_file(url, params)
        try:
            if f is not None:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def api(self, url: str, params: dict) -> dict:
        """MediaWiki API call. API-level errors arrive as HTTP 200 with an ``error`` object (notably
        ``maxlag`` when the servers are busy): retry those after a pause instead of treating them as
        "no results"."""
        p = dict(params)
        p.update({"format": "json", "formatversion": "2", "maxlag": "10"})
        cached = self._cache_get(url, p)
        if cached is not None:
            return cached
        for attempt in range(4):
            data = self.request(url, p).json()
            err = data.get("error") if isinstance(data, dict) else None
            if not err:
                data = data if isinstance(data, dict) else {}
                self._cache_put(url, p, data)
                return data
            code = str(err.get("code", "error")) if isinstance(err, dict) else "error"
            busy_search = code == "cirrussearch-too-busy-error" and attempt < 2
            if (code in ("maxlag", "ratelimited", "readonly") and attempt < 3) or busy_search:
                if self.deadline is not None and time.time() > self.deadline:
                    raise BudgetExceeded("time budget exhausted")
                time.sleep(2.0 * (attempt + 1) if busy_search else min(5.0 * (attempt + 1), 15.0))
                continue
            if code.startswith("cirrussearch"):
                raise SearchBusy(code)
            raise RuntimeError(f"API error {code}")
        raise RuntimeError("API error")


VIDEOINFO = {
    "prop": "videoinfo",
    "viprop": "url|size|mime|extmetadata|derivatives",
    "viextmetadatafilter": "LicenseShortName|LicenseUrl|UsageTerms|Artist|Credit|ImageDescription|ObjectName|"
                           "Restrictions|NonFree|Categories|DateTimeOriginal|DateTime",
}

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
        self.search_busy = 0  # consecutive 'search too busy' answers; after 3 searches pause for a while
        self.busy_until = 0.0
        self.errors = 0  # lookups that failed outright (network down, API errors)

    # -- fetching ----------------------------------------------------------
    def _busy(self) -> bool:
        """Searches pause for 25 s after three 'too busy' answers in a row, then try again (it is a
        momentary pool limit on Wikimedia's side, not an outage)."""
        if self.search_busy >= 3:
            self.search_busy = 0
            self.busy_until = time.time() + 25.0
        return time.time() < self.busy_until

    def _from_pages(self, pages: List[dict], tie: str = "search") -> List[Candidate]:
        out = []
        for page in pages:
            if not isinstance(page, dict):
                continue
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
        if self._busy():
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
        if self._busy():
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


    def search_video(self, query: str, limit: int = 12, max_bytes: int = MAX_CLIP_BYTES) -> List[Candidate]:
        if self._busy():
            return []
        params = {"action": "query", "generator": "search", "gsrnamespace": "6",
                  "gsrsearch": f"{query} filetype:video", "gsrlimit": str(limit)}
        params.update(VIDEOINFO)
        out: List[Candidate] = []
        try:
            pages = self._pages(params)
        except SearchBusy:
            self.search_busy += 1
            return []
        self.search_busy = 0
        for page in pages:
            if not isinstance(page, dict):
                continue
            try:
                if page.get("missing") or not (page.get("videoinfo") or page.get("imageinfo")):
                    continue
                cand, why = evaluate_video(page, self.allowed, max_bytes)
            except Exception as exc:  # malformed metadata must never stop a run
                self.rejected.append((str(page.get("title", "?")), f"malformed: {type(exc).__name__}"))
                continue
            if cand is None:
                self.rejected.append((page.get("title", "?"), why))
            else:
                cand.tie = "search"
                out.append(cand)
        return out

    def for_video(self, query: str, known: Iterable[str] = (), max_bytes: int = MAX_CLIP_BYTES) -> List[Candidate]:
        """Moving b-roll for an industry/concept/place phrase. Strict like ``for_query``: every informative word
        of the (possibly shortened) query must be in title/description/categories, and the title must carry one;
        files naming a person who is not in the query are refused (b-roll must be generic)."""
        ck = "v|" + query
        if ck in self._cache:
            return self._cache[ck]
        words = [w for w in query.split() if len(tokens(w)) > 0]
        variants = [query]
        if len(words) >= 3:
            variants.append(" ".join(words[1:]))
        good: List[Candidate] = []
        seen = set()
        try:
            for q in variants:
                for c in self.search_video(q, max_bytes=max_bytes):
                    if c.key in seen:
                        continue
                    rel = query_relevance(q, c)
                    in_title = " " + norm(c.title[5:]) + " "
                    title_hit = any((" " + w + " ") in in_title or (" " + w.rstrip("s") + " ") in in_title
                                    for w in tokens(q))
                    if rel < 0.99 or not title_hit:
                        self.rejected.append((c.title, f"video relevance {rel:.2f}"))
                        continue
                    seen.add(c.key)
                    c.score = rel * 10 + (3 if c.height >= 1000 else 1) + min(c.duration, 20) / 10.0
                    good.append(c)
                if good:
                    break
        except Exception as exc:
            self.errors += 1
            log.warning("Commons video lookup failed for %r: %s", query, exc)
        good.sort(key=lambda c: -c.score)
        self._cache[ck] = good
        return good

    def download_video(self, cand: Candidate, dest: "Path", max_bytes: int = MAX_CLIP_BYTES) -> "Path":  # noqa: F821
        """Fetch the first seconds of a derivative (HTTP Range) or the whole file when it is short. The
        result may be cut mid-stream: ``collect`` remuxes it into a clean clip."""
        bw = int(cand.extra.get("bandwidth") or 6_000_000)
        want = int((CLIP_SECONDS + 2) * bw / 8.0 * 1.25) + 400_000
        partial = cand.duration > CLIP_SECONDS + 3
        limit = min(want, max_bytes) if partial else max_bytes
        headers = {"Range": f"bytes=0-{limit - 1}"} if partial else None
        resp = self.client.request(cand.image_url, stream=True, headers=headers)
        total = int(resp.headers.get("Content-Length") or 0)
        if not partial and total > max_bytes:
            raise RuntimeError("video too large")
        written = 0
        with open(dest, "wb") as fh:
            for chunk in resp.iter_content(1 << 16):
                written += len(chunk)
                if written > limit:
                    fh.write(chunk[: len(chunk) - (written - limit)])
                    break
                fh.write(chunk)
        cand.extra["complete"] = not partial
        return dest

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
