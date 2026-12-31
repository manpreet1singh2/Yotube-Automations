"""Readable text from an article page using only the standard library. No paywall bypassing."""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import List, Optional
from urllib.parse import urlparse

# Publishers whose articles are paywalled or login-gated: we use the RSS summary only.
PAYWALLED = (
    "nytimes.com", "wsj.com", "ft.com", "bloomberg.com", "economist.com", "barrons.com",
    "businessinsider.com", "hbr.org", "newyorker.com", "washingtonpost.com", "thetimes.co.uk",
    "seekingalpha.com", "forbes.com", "fortune.com", "marketwatch.com", "scmp.com",
    "economictimes.indiatimes.com", "business-standard.com", "thehindu.com", "thehindubusinessline.com",
    "wired.com", "technologyreview.com", "news.google.com",
)
_SKIP = {"script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "figure",
         "button", "iframe", "template"}
_BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "blockquote"}


def is_paywalled(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in PAYWALLED)


class _Extractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.in_article = 0
        self.article_paras: List[str] = []
        self.all_paras: List[str] = []
        self._buf: Optional[List[str]] = None
        self._tag = ""

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif tag in ("article", "main"):
            self.in_article += 1
        elif tag in _BLOCK and not self.skip:
            self._buf, self._tag = [], tag

    def handle_endtag(self, tag):
        if tag in _SKIP and self.skip:
            self.skip -= 1
        elif tag in ("article", "main") and self.in_article:
            self.in_article -= 1
        elif tag in _BLOCK and self._buf is not None:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            minimum = 40 if self._tag in ("p", "li", "blockquote") else 3
            if len(text) >= minimum:
                (self.article_paras if self.in_article else self.all_paras).append(
                    ("## " + text) if self._tag.startswith("h") else text)
            self._buf = None

    def handle_data(self, data):
        if self._buf is not None and not self.skip:
            self._buf.append(data)


def readable_text(page: str, limit: int = 12000) -> str:
    """Paragraph text of the main article. '' when the page looks gated or has no real article."""
    if re.search(r'"isAccessibleForFree"\s*:\s*"?false', page, re.I):
        return ""
    parser = _Extractor()
    try:
        parser.feed(page)
    except Exception:
        return ""
    from .evidence import clean_paragraphs
    paras = clean_paragraphs(parser.article_paras or parser.all_paras)
    body = [p for p in paras if not p.startswith("## ")]
    if sum(len(p) for p in body) < 600:  # too short: probably a stub, a cookie wall or a paywall
        return ""
    out, total = [], 0
    for p in paras:
        if total + len(p) > limit:
            break
        out.append(p)
        total += len(p) + 2
    return html.unescape("\n\n".join(out))


_DATE_PATTERNS = (
    re.compile(r'property=["\']article:published_time["\'][^>]*content=["\']([^"\']+)', re.I),
    re.compile(r'content=["\']([^"\']+)["\'][^>]*property=["\']article:published_time', re.I),
    re.compile(r'"datePublished"\s*:\s*"([^"]+)"'),
)


def published_date(page: str) -> str:
    """ISO date (YYYY-MM-DD) the publisher states for the article, or ''."""
    for rx in _DATE_PATTERNS:
        m = rx.search(page[:200000])
        if m and re.match(r"\d{4}-\d\d-\d\d", m.group(1)):
            return m.group(1)[:10]
    return ""
