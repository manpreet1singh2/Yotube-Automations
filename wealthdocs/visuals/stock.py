"""Optional free stock providers: Pexels and Pixabay (only used when their free key is set).

Only for generic b-roll (industry / concept / place). Never for a named real person.
Keys are read with cfg.secret(); they are never logged or written anywhere.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .commons import Client

log = logging.getLogger("wealthdocs.visuals")

PEXELS_LICENSE = "Pexels License"
PEXELS_LICENSE_URL = "https://www.pexels.com/license/"
PIXABAY_LICENSE = "Pixabay Content License"
PIXABAY_LICENSE_URL = "https://pixabay.com/service/license-summary/"


@dataclass
class StockItem:
    provider: str
    id: str
    media: str  # image | video
    url: str
    width: int
    height: int
    duration: float
    author: str
    page_url: str
    license: str
    license_url: str
    description: str

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.media}:{self.id}"


class Pexels:
    name = "pexels"

    def __init__(self, key: str, client: Client):
        self._key = key
        self.client = client

    def _get(self, path: str, params: dict) -> dict:
        resp = self.client.request("https://api.pexels.com" + path, params=params,
                                   headers={"Authorization": self._key})
        return resp.json()

    def videos(self, query: str, min_seconds: float = 6.0, limit: int = 8) -> List[StockItem]:
        data = self._get("/v1/videos/search", {"query": query, "orientation": "landscape",
                                               "size": "medium", "per_page": limit})
        out = []
        for v in data.get("videos", []):
            files = [f for f in v.get("video_files", []) if f.get("file_type") == "video/mp4"
                     and 1000 <= int(f.get("width") or 0) <= 1920 and int(f.get("width") or 0) > int(f.get("height") or 0)]
            if not files or float(v.get("duration") or 0) < min_seconds:
                continue
            best = max(files, key=lambda f: int(f["width"]))
            out.append(StockItem("pexels", str(v["id"]), "video", best["link"], int(best["width"]), int(best["height"]),
                                 float(v.get("duration") or 0), (v.get("user") or {}).get("name", "Pexels contributor"),
                                 v.get("url", "https://www.pexels.com"), PEXELS_LICENSE, PEXELS_LICENSE_URL,
                                 query))
        return out

    def photos(self, query: str, limit: int = 8) -> List[StockItem]:
        data = self._get("/v1/search", {"query": query, "orientation": "landscape", "size": "large",
                                         "per_page": limit})
        out = []
        for p in data.get("photos", []):
            if int(p.get("width") or 0) < 1600:
                continue
            src = (p.get("src") or {}).get("large2x") or (p.get("src") or {}).get("large")
            if not src:
                continue
            out.append(StockItem("pexels", str(p["id"]), "image", src, int(p["width"]), int(p["height"]), 0.0,
                                 p.get("photographer", "Pexels contributor"), p.get("url", "https://www.pexels.com"),
                                 PEXELS_LICENSE, PEXELS_LICENSE_URL, p.get("alt") or query))
        return out


class Pixabay:
    name = "pixabay"

    def __init__(self, key: str, client: Client):
        self._key = key
        self.client = client

    def _get(self, path: str, params: dict) -> dict:
        p = dict(params)
        p["key"] = self._key
        return self.client.request("https://pixabay.com" + path, params=p).json()

    def videos(self, query: str, min_seconds: float = 6.0, limit: int = 8) -> List[StockItem]:
        data = self._get("/api/videos/", {"q": query, "safesearch": "true", "per_page": limit})
        out = []
        for h in data.get("hits", []):
            vids = h.get("videos") or {}
            pick: Optional[Dict[str, Any]] = None
            for size in ("large", "medium"):
                v = vids.get(size) or {}
                if v.get("url") and int(v.get("width") or 0) >= 1000:
                    pick = v
                    break
            if not pick or float(h.get("duration") or 0) < min_seconds:
                continue
            out.append(StockItem("pixabay", str(h["id"]), "video", pick["url"], int(pick["width"]), int(pick["height"]),
                                 float(h.get("duration") or 0), h.get("user", "Pixabay contributor"),
                                 h.get("pageURL", "https://pixabay.com"), PIXABAY_LICENSE, PIXABAY_LICENSE_URL,
                                 h.get("tags") or query))
        return out

    def photos(self, query: str, limit: int = 8) -> List[StockItem]:
        data = self._get("/api/", {"q": query, "image_type": "photo", "orientation": "horizontal",
                                    "min_width": 1280, "safesearch": "true", "per_page": limit})
        out = []
        for h in data.get("hits", []):
            url = h.get("largeImageURL")
            if not url:
                continue
            out.append(StockItem("pixabay", str(h["id"]), "image", url, int(h.get("imageWidth") or 1280),
                                 int(h.get("imageHeight") or 720), 0.0, h.get("user", "Pixabay contributor"),
                                 h.get("pageURL", "https://pixabay.com"), PIXABAY_LICENSE, PIXABAY_LICENSE_URL,
                                 h.get("tags") or query))
        return out
