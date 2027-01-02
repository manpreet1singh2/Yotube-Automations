"""Openverse (api.openverse.org) provider: openly licensed photos for generic b-roll.

What the API allows (checked 2027-01-02, see docs/MEDIA_LICENSES.md):
  * anonymous use works without registration but is capped at 10 searches per day (header
    ``x-ratelimit-limit-anon_search``) and 20 results per page: enough for a handful of queries, not a film;
  * a free registered application (client id + secret, e-mail verified) gets "higher limits" through an OAuth2
    client-credentials token. Optional secrets: OPENVERSE_CLIENT_ID and OPENVERSE_CLIENT_SECRET.
Only generic b-roll (industry / concept / place / event / company): never for a named real person.
A 429 or any auth error disables the provider for the rest of the run, silently.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from . import commons
from .commons import Candidate, Client

log = logging.getLogger("wealthdocs.visuals")

API = "https://api.openverse.org/v1"
MIN_WIDTH = 1600
MAX_DOWNLOAD = 40_000_000

# Sources whose licence data is dependable and whose files are large enough (decided from the documentation and
# from live samples, reasoning in docs/MEDIA_LICENSES.md). Wikimedia and its mirrors are excluded (Commons is
# already a provider), Flickr is excluded because Openverse serves Flickr pictures at 1024 px, below our minimum.
DEFAULT_SOURCES = [
    "wordpress",  # WordPress Photo Directory: CC0, moderated, 2048 px
    "justtakeitfree", "nappy",  # CC0 stock sites
    "nypl", "smithsonian_american_history_museum", "smithsonian_air_and_space_museum",
    "smithsonian_postal_museum", "smithsonian_national_museum_of_natural_history",  # public domain / CC0 holdings
]
SOURCE_NAMES = {"wordpress": "WordPress Photo Directory", "justtakeitfree": "Just Take It Free", "nappy": "Nappy",
                "nypl": "New York Public Library", "smithsonian": "Smithsonian Institution"}

LICENSE_CODES = {"Public domain": "pdm", "CC0": "cc0", "CC BY": "by", "CC BY-SA": "by-sa"}
FAMILY = {"by": "CC BY", "cc0": "CC0", "pdm": "Public domain", "by-sa": "CC BY-SA"}

WATERMARK_RE = re.compile(r"\b(watermark(ed)?|preview|comp|shutterstock|getty( images)?|alamy|istock|istockphoto|"
                          r"depositphotos|dreamstime|123rf|adobe stock|fotolia|bigstock|stock photo|sample)\b", re.I)
NOT_BROLL_RE = re.compile(r"\b(logo|infographic|text|quote|typography|lettering|sign|poster|certificate|newspaper|"
                          r"document|screenshot|meme|cartoon|vector|clipart|icon|nsfw|nude|naked|erotic)\b", re.I)


def _label(code: str, version: str) -> str:
    fam = FAMILY.get(code, code)
    if code == "cc0":
        return "CC0 " + (version or "1.0")
    if code == "pdm":
        return "Public Domain Mark " + (version or "1.0")
    return (fam + " " + version).strip()


def _size_from_url(url: str) -> Optional[int]:
    """WordPress Photo Directory file names carry their real size (...-2048x1152.jpeg)."""
    m = re.search(r"-(\d{3,5})x(\d{3,5})\.(?:jpe?g|png|webp)$", url or "", re.I)
    return int(m.group(1)) if m else None


def evaluate(result: Dict[str, Any], allowed: Iterable[str], min_width: int = MIN_WIDTH) -> "tuple":
    """One API result -> (Candidate, "") or (None, reason). Pure: easy to test."""
    if not isinstance(result, dict):
        return None, "malformed"
    code = str(result.get("license") or "").lower()
    label = _label(code, str(result.get("license_version") or ""))
    if code not in FAMILY or not commons.license_ok(label, allowed):
        return None, f"licence '{label or 'unknown'}' not allowed"
    if result.get("mature") or result.get("unstable__sensitivity"):
        return None, "flagged sensitive"
    if str(result.get("category") or "") in ("illustration", "digitized_artwork"):
        return None, "not a photograph"
    url = str(result.get("url") or "")
    landing = str(result.get("foreign_landing_url") or "")
    if not url.startswith("https://") or not landing.startswith("http"):
        return None, "no usable url"
    if re.search(r"\.(svg|gif|tiff?)(\?|$)", url, re.I):
        return None, "not a jpeg/png"
    try:
        width, height = int(result.get("width") or 0), int(result.get("height") or 0)
    except (TypeError, ValueError):
        return None, "bad size"
    served = _size_from_url(url)
    if served:
        width = min(width, served) if width else served
    if width < min_width:
        return None, f"too small ({width}px)"
    if height < 700 or width / float(max(height, 1)) < 1.15:
        return None, "not landscape"
    title = str(result.get("title") or "").strip()
    tags = [str(t.get("name", "")) for t in (result.get("tags") or []) if isinstance(t, dict)
            and t.get("accuracy") is None and t.get("name")]  # machine-generated tags (with accuracy) are unreliable
    blob = title + " " + " ".join(tags)
    if not title:
        return None, "no title"
    if commons.BAD_TITLE_RE.search(title) or NOT_BROLL_RE.search(blob):
        return None, "looks like a logo, document or drawing"
    if WATERMARK_RE.search(blob):
        return None, "watermark / stock preview"
    creator = str(result.get("creator") or "").strip()
    if code == "by" and not creator:
        return None, "CC BY without a creator"
    src = str(result.get("source") or "")
    src_name = SOURCE_NAMES.get(src) or SOURCE_NAMES.get("smithsonian" if src.startswith("smithsonian") else "", src)
    cand = Candidate(
        title="File:" + title, page_url=landing, image_url=url, width=width, height=height,
        mime="image/png" if url.lower().split("?")[0].endswith(".png") else "image/jpeg",
        author=creator or "Unknown author (%s)" % src_name, license=label,
        license_url=str(result.get("license_url") or ""), description=title + ". " + " ".join(tags),
        categories=" ".join(tags), provider="openverse")
    cand.key = "ov:" + str(result.get("id") or hashlib.sha1(url.encode()).hexdigest()[:16])
    cand.extra["source"] = src
    cand.extra["attribution"] = str(result.get("attribution") or "")
    return cand, ""


class Openverse:
    name = "openverse"

    def __init__(self, allowed: Iterable[str], client: Client, client_id: str = "", client_secret: str = "",
                 sources: Optional[List[str]] = None, max_queries: int = 40, anon_max_queries: int = 8,
                 cache_dir: Optional[Path] = None, min_width: int = MIN_WIDTH):
        self.allowed = list(allowed) or commons.DEFAULT_ALLOWED
        self.client = client
        self._id, self._secret = client_id or "", client_secret or ""
        self.sources = list(sources) if sources else list(DEFAULT_SOURCES)
        self.registered = bool(self._id and self._secret)
        self.max_queries = max_queries if self.registered else min(max_queries, anon_max_queries)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.min_width = min_width
        self.queries = 0  # live (non-cached) requests this run
        self.errors = 0
        self.disabled = False
        self.rejected: List[Any] = []
        self._token = ""
        self._token_until = 0.0
        self._cache: Dict[str, List[Candidate]] = {}

    @property
    def alive(self) -> bool:
        return not self.disabled and self.errors < 3

    def _disable(self, why: str) -> None:
        self.disabled = True
        log.info("Openverse disabled for this run (%s)", why)

    def _bearer(self) -> Dict[str, str]:
        if not self.registered:
            return {}
        if not self._token or time.time() > self._token_until:
            try:
                resp = self.client.session.post(API + "/auth_tokens/token/", timeout=(10, 25), data={
                    "grant_type": "client_credentials", "client_id": self._id, "client_secret": self._secret})
                data = resp.json() if resp.status_code == 200 else {}
                self._token = str(data.get("access_token") or "")
                self._token_until = time.time() + max(60.0, float(data.get("expires_in") or 3600) - 120.0)
            except Exception:
                self._token = ""
            if not self._token:  # bad credentials: fall back to anonymous limits
                self.registered = False
                self.max_queries = min(self.max_queries, 8)
                return {}
        return {"Authorization": "Bearer " + self._token}

    def _params(self, query: str) -> Dict[str, str]:
        codes = [LICENSE_CODES[a] for a in self.allowed if a in LICENSE_CODES]
        return {"q": query[:190], "license": ",".join(codes or ["cc0", "pdm"]), "source": ",".join(self.sources),
                "page_size": "20", "mature": "false"}  # size/orientation/category are checked client-side:
        # the server-side filters drop results whose metadata is incomplete (5 live queries returned nothing)

    def _cache_file(self, params: Dict[str, str]) -> Optional[Path]:
        if not self.cache_dir:
            return None
        key = json.dumps(params, sort_keys=True)
        return self.cache_dir / ("ov_" + hashlib.sha1(key.encode()).hexdigest()[:20] + ".json")

    def _fetch(self, params: Dict[str, str]) -> Optional[dict]:
        f = self._cache_file(params)
        if f is not None and f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        if self.queries >= self.max_queries:
            return None
        self.queries += 1
        headers = self._bearer()
        try:
            resp = self.client.request(API + "/images/", params=params, headers=headers)
        except Exception as exc:
            text = str(exc)
            if any(c in text for c in ("429", "401", "403")) or "budget" in text.lower():
                self._disable(text[:60])
            else:
                self.errors += 1
            return None
        left = resp.headers.get("x-ratelimit-available-anon_search") if not self.registered else None
        try:
            if left is not None and int(left) <= 0:
                self._disable("anonymous daily search limit reached")
        except ValueError:
            pass
        try:
            data = resp.json()
        except Exception:
            self.errors += 1
            return None
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            self.errors += 1
            return None
        if f is not None:
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        return data

    def for_query(self, query: str, min_relevance: float = 0.99) -> List[Candidate]:
        """Generic b-roll for a phrase: every informative query word must be in the title or the contributor's own
        tags, and the title must carry one. Best first."""
        if not self.alive or not query.strip():
            return []
        if query in self._cache:
            return self._cache[query]
        data = self._fetch(self._params(query))
        good: List[Candidate] = []
        for r in (data or {}).get("results", []):
            try:
                cand, why = evaluate(r, self.allowed, self.min_width)
            except Exception as exc:  # malformed metadata must never stop a run
                self.rejected.append(("?", "malformed: " + type(exc).__name__))
                continue
            if cand is None:
                self.rejected.append((str((r or {}).get("title") if isinstance(r, dict) else "?"), why))
                continue
            rel = commons.query_relevance(query, cand)
            in_title = " " + commons.norm(cand.title[5:]) + " "
            title_hit = any((" " + w + " ") in in_title or (" " + w.rstrip("s") + " ") in in_title
                            for w in commons.tokens(query))
            if rel < min_relevance or not title_hit:
                self.rejected.append((cand.title, f"query relevance {rel:.2f}"))
                continue
            aspect = cand.width / float(max(cand.height, 1))
            cand.score = rel * 10 + commons.photo_score(cand, historic_ok=False) + (1 if 1.4 <= aspect <= 1.9 else 0)
            good.append(cand)
        good.sort(key=lambda c: -c.score)
        self._cache[query] = good
        return good

    def download(self, cand: Candidate, dest: Path) -> Path:
        resp = self.client.request(cand.image_url, stream=True, headers={"Accept": "image/*"})
        written = 0
        with open(dest, "wb") as fh:
            for chunk in resp.iter_content(1 << 16):
                written += len(chunk)
                if written > MAX_DOWNLOAD:
                    raise RuntimeError("download too large")
                fh.write(chunk)
        return dest
