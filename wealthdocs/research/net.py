"""Polite HTTP: timeouts, retries with backoff, robots.txt for article pages."""
from __future__ import annotations

import logging
import time
import urllib.robotparser
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests

USER_AGENT = "wealthdocs/1.0 (YouTube documentary bot)"
log = logging.getLogger("wealthdocs.research")

_robots_cache: Dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}
_session: Optional[requests.Session] = None


def session() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en"})
    return _session


def _delay(resp: requests.Response, default: float) -> float:
    """Honour Retry-After (seconds) when the server sends it, capped so a run never stalls."""
    try:
        return min(30.0, max(0.0, float(resp.headers.get("Retry-After", ""))))
    except ValueError:
        return min(30.0, default)


def get(url: str, params: Optional[Dict[str, Any]] = None, timeout: float = 15, retries: int = 4,
        backoff: float = 2.0) -> requests.Response:
    """GET with retries on network errors, 429 and 5xx. Raises the last error."""
    last: Optional[Exception] = None
    for attempt in range(max(1, retries)):
        try:
            resp = session().get(url, params=params, timeout=timeout)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt + 1 < retries:
                last = requests.HTTPError("HTTP %s" % resp.status_code)
                time.sleep(_delay(resp, backoff * (2 ** attempt)))
                continue
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            last = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status is not None and status < 500 and status != 429:
                break  # 4xx: retrying will not help
            if attempt + 1 < retries:
                time.sleep(backoff * (2 ** attempt))
    assert last is not None
    raise last


def get_json(url: str, params: Optional[Dict[str, Any]] = None, **kw) -> Any:
    return get(url, params=params, **kw).json()


def robots_allowed(url: str) -> bool:
    """True if robots.txt permits our user agent. Unreachable robots.txt = allowed (standard practice)."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    host = "%s://%s" % (parts.scheme, parts.netloc)
    if host not in _robots_cache:
        parser = urllib.robotparser.RobotFileParser()
        try:
            resp = session().get(host + "/robots.txt", timeout=8)
            if resp.status_code in (401, 403):
                parser.disallow_all = True
            elif resp.status_code >= 400:
                parser.allow_all = True
            else:
                parser.parse(resp.text.splitlines())
            _robots_cache[host] = parser
        except requests.RequestException:
            _robots_cache[host] = None
    parser = _robots_cache[host]
    return True if parser is None else parser.can_fetch(USER_AGENT, url)
