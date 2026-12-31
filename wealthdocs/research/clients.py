"""Data access behind one interface so cfg.mock never touches the network.

RemoteClient talks to the public APIs. FixtureClient serves trimmed real captures from
tests/fixtures/research/. Tests may pass their own object with the same methods.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import Config
from . import net

WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WORLDBANK_API = "https://api.worldbank.org/v2/country/{countries}/indicator/{indicator}"


def fixtures_dir(cfg: Config) -> Path:
    return cfg.root / "tests" / "fixtures" / "research"


def safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")


class RemoteClient:
    mock = False

    def feed_bytes(self, url: str) -> bytes:
        return net.get(url, timeout=15, retries=2).content

    def wikipedia(self, params: Dict[str, Any]) -> Dict[str, Any]:
        base = {"format": "json", "formatversion": 2}
        base.update(params)
        return net.get_json(WIKIPEDIA_API, base, timeout=20)

    def wikidata(self, params: Dict[str, Any]) -> Dict[str, Any]:
        base = {"format": "json"}
        base.update(params)
        return net.get_json(WIKIDATA_API, base, timeout=20)

    def worldbank(self, countries: str, indicator: str) -> Any:
        url = WORLDBANK_API.format(countries=countries, indicator=indicator)
        return net.get_json(url, {"format": "json", "mrv": 6, "per_page": 60}, timeout=20)

    def page_html(self, url: str, max_bytes: int = 1500000) -> Optional[str]:
        """Fetch an article page if robots.txt allows it. None when not allowed or not HTML."""
        if not net.robots_allowed(url):
            return None
        resp = net.get(url, timeout=15, retries=2)
        if "html" not in resp.headers.get("Content-Type", "").lower():
            return None
        return resp.content[:max_bytes].decode(resp.encoding or "utf-8", errors="replace")


class FixtureClient:
    mock = True

    def __init__(self, directory: Path):
        self.dir = Path(directory)

    def _load(self, name: str) -> Optional[Any]:
        path = self.dir / name
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def feed_bytes(self, url: str) -> bytes:
        raise RuntimeError("no network in mock mode")

    def wikipedia(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if "list" in params:  # search
            return {"query": {"search": []}}
        pages: List[Dict[str, Any]] = []
        for title in str(params.get("titles", "")).split("|"):
            data = self._load("wikipedia_%s.json" % safe_name(title))
            if data:
                pages.extend(data["query"]["pages"])
            else:
                pages.append({"title": title, "missing": True})
        return {"query": {"pages": pages}}

    def wikidata(self, params: Dict[str, Any]) -> Dict[str, Any]:
        store = (self._load("wikidata_entities.json") or {}).get("entities", {})
        out = {}
        for qid in str(params.get("ids", "")).split("|"):
            out[qid] = store.get(qid, {"id": qid, "missing": ""})
        return {"entities": out}

    def worldbank(self, countries: str, indicator: str) -> Any:
        raise RuntimeError("no network in mock mode")

    def page_html(self, url: str, max_bytes: int = 0) -> Optional[str]:
        return None


def get_client(cfg: Config):
    return FixtureClient(fixtures_dir(cfg)) if cfg.mock else RemoteClient()
