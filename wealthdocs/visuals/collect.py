"""Collect visuals for every segment: Commons, optional stock, generated cards."""
from __future__ import annotations

import hashlib
import json
import logging
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..models import Script, Segment, VisualAsset
from . import cards, media
from .commons import Candidate, Client, Commons
from .stock import Pexels, Pixabay, StockItem

log = logging.getLogger("wealthdocs.visuals")

PERSON_KINDS = ("person", "company", "place", "event")
STOCK_KINDS = ("industry", "concept", "place")
MAX_USES = 3  # a licensed picture may recur at most this many times in one video


def segment_seconds(cfg, script: Script, seg: Segment) -> float:
    wpm = cfg.get(f"voice.words_per_minute.{script.language}", 150) or 150
    return len(seg.narration.split()) / float(wpm) * 60.0


def slots_needed(cfg, script: Script, seg: Segment) -> int:
    max_s = float(cfg.get("visuals.max_seconds_per_visual", 9) or 9)
    return max(1, int(math.ceil(segment_seconds(cfg, script, seg) / max_s - 1e-9)))


class _Run:
    """State of one gather() call."""

    def __init__(self, cfg, script: Script, workdir: Path):
        self.cfg = cfg
        self.script = script
        self.language = script.language
        self.dir = Path(workdir) / "visuals"
        self.cache = self.dir / "cache"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.assets: List[VisualAsset] = []
        self.uses: Dict[str, Tuple[int, int]] = {}  # key -> (count, last segment position)
        self.online = not cfg.mock
        providers = list(cfg.get("visuals.providers", ["commons", "pexels", "pixabay", "generated"]))
        self.client = Client() if self.online else None
        allowed = cfg.get("visuals.allowed_licenses", ["Public domain", "CC0", "CC BY"])
        self.commons = Commons(allowed, self.client) if self.online and "commons" in providers else None
        self.stock = []
        if self.online:
            for name, cls in (("pexels", Pexels), ("pixabay", Pixabay)):
                key = cfg.secret(name.upper() + "_API_KEY")
                if name in providers and key:
                    self.stock.append(cls(key, self.client))
        self.sources: Dict[str, Path] = {}  # key -> downloaded original

    # --- helpers -----------------------------------------------------------
    def _name(self, seg: Segment, n: int, suffix: str) -> Path:
        return self.dir / f"seg{seg.index:03d}_{n}{suffix}"

    def _download(self, url: str, key: str, ext: str, fetch) -> Optional[Path]:
        dest = self.cache / (hashlib.sha1(key.encode()).hexdigest()[:16] + ext)
        if dest.exists() and dest.stat().st_size > 0:
            return dest
        try:
            fetch(dest)
        except Exception as exc:
            log.warning("download failed (%s): %s", key.split(":")[0], exc)
            dest.unlink(missing_ok=True)
            return None
        return dest

    def _bump(self, key: str, pos: int) -> None:
        c, _ = self.uses.get(key, (0, -99))
        self.uses[key] = (c + 1, pos)

    # --- entity photos -----------------------------------------------------
    def entity_candidates(self, seg: Segment) -> List[Candidate]:
        if not self.commons or seg.visual_kind not in PERSON_KINDS:
            return []
        topic = self.script.topic
        names = [e for e in seg.entities if e and e.strip()]
        if not names and seg.visual_kind == "person" and topic.kind == "documentary" and topic.subject:
            names = [topic.subject]
        out: List[Candidate] = []
        for i, name in enumerate(names[:3]):
            if seg.visual_kind == "person":
                kind = "person" if i == 0 else "company"
            else:
                kind = "place" if seg.visual_kind == "place" else "company"
            wiki = topic.wikipedia_title if topic.wikipedia_title and name.lower() == topic.subject.lower() else ""
            extra = seg.visual_query if seg.visual_kind == "event" and seg.visual_query else ""
            out.extend(self.commons.for_entity(name, kind, wiki, extra))
        seen, uniq = set(), []
        for c in sorted(out, key=lambda c: -c.score):
            if c.key not in seen:
                seen.add(c.key)
                uniq.append(c)
        return uniq

    def pick_photos(self, cands: List[Candidate], n: int, pos: int) -> List[Candidate]:
        usable = [c for c in cands if self.uses.get(c.key, (0, -99))[0] < MAX_USES]
        usable.sort(key=lambda c: (self.uses.get(c.key, (0, -99))[0], self.uses.get(c.key, (0, -99))[1], -c.score))
        # Re-used pictures must not follow each other closely.
        fresh = [c for c in usable if self.uses.get(c.key, (0, -99))[0] == 0]
        old = [c for c in usable if c not in fresh and pos - self.uses[c.key][1] >= 3]
        return (fresh + old)[:n]

    def photo_asset(self, seg: Segment, cand: Candidate, n: int, variant: str) -> Optional[VisualAsset]:
        src = self.sources.get(cand.key)
        if src is None:
            ext = ".png" if cand.mime == "image/png" else ".jpg"
            src = self._download(cand.image_url, "commons:" + cand.key, ext,
                                 lambda dest: self.commons.download(cand, dest))
            if src is None:
                return None
            try:
                media.open_rgb(src)
            except Exception as exc:
                log.warning("broken image %s: %s", cand.title, exc)
                src.unlink()
                return None
            self.sources[cand.key] = src
        out = self._name(seg, n, "_commons.jpg" if variant == "full" else f"_commons_{variant}.jpg")
        try:
            media.compose(src, out, variant)
            if variant == "full":
                media.save_source(src, out.with_name(out.stem + "_src.jpg"))
        except Exception as exc:
            log.warning("cannot process %s: %s", cand.title, exc)
            return None
        return VisualAsset(segment=seg.index, path=str(out), media="image", width=media.W, height=media.H,
                           description=cand.description[:200], author=cand.author, license=cand.license,
                           license_url=cand.license_url, source_url=cand.page_url, provider="commons")

    # --- stock ---------------------------------------------------------------
    def stock_assets(self, seg: Segment, n: int, pos: int) -> List[VisualAsset]:
        if not self.stock or not seg.visual_query or seg.visual_kind not in STOCK_KINDS:
            return []
        items: List[StockItem] = []
        for prov in self.stock:
            try:
                items.extend(prov.videos(seg.visual_query))
                if len(items) < n:
                    items.extend(prov.photos(seg.visual_query))
            except Exception as exc:
                log.warning("%s search failed: %s", prov.name, exc)
        out: List[VisualAsset] = []
        for item in items:
            if len(out) >= n:
                break
            if self.uses.get(item.key, (0, 0))[0] >= 1:
                continue
            ext = ".mp4" if item.media == "video" else ".jpg"
            client = self.client
            path = self._download(item.url, item.key, ext, lambda dest, it=item: _save_stream(client, it.url, dest))
            if path is None:
                continue
            idx = len(out) + 1
            if item.media == "video":
                if not media.is_mp4(path):
                    path.unlink()
                    continue
                final = self._name(seg, 100 + idx, f"_{item.provider}.mp4")
                final.write_bytes(path.read_bytes())
                asset = VisualAsset(segment=seg.index, path=str(final), media="video", width=item.width,
                                    height=item.height, duration=item.duration, description=item.description[:200])
            else:
                try:
                    final = self._name(seg, 100 + idx, f"_{item.provider}.jpg")
                    media.compose(path, final)
                except Exception:
                    path.unlink()
                    continue
                asset = VisualAsset(segment=seg.index, path=str(final), media="image", width=media.W,
                                    height=media.H, description=item.description[:200])
            asset.author, asset.license, asset.license_url = item.author, item.license, item.license_url
            asset.source_url, asset.provider = item.page_url, item.provider
            self._bump(item.key, pos)
            out.append(asset)
        return out

    # --- cards ---------------------------------------------------------------
    def card_asset(self, seg: Segment, n: int, kind: str) -> VisualAsset:
        out = self._name(seg, n, f"_card_{kind}.png")
        text = cards.fallback_text(seg)
        desc = text
        if kind == "data":
            made = cards.data_card(self.cfg, seg, self.language, out)
            if made is None:
                kind = "text"
        if kind == "text":
            cards.text_card(self.cfg, text, self.language, out, seg.section, seg.claim_kind) \
                if seg.visual_kind != "title" else cards.title_card(self.cfg, text, "", self.language, out,
                                                                     seg.section, seg.claim_kind)
        elif kind.startswith("line"):
            lines = cards.key_lines(seg.narration)
            i = int(kind[4:] or 0)
            line = lines[i % len(lines)] if lines else text
            cards.text_card(self.cfg, line, self.language, out, seg.section, seg.claim_kind,
                            eyebrow=seg.on_screen.strip() or None)
            desc = line
        return VisualAsset(segment=seg.index, path=str(out), media="card", width=cards.W, height=cards.H,
                           description=desc[:200], provider="generated")


def _save_stream(client: Client, url: str, dest: Path) -> None:
    resp = client.request(url, stream=True)
    size = int(resp.headers.get("Content-Length") or 0)
    if size > 60_000_000:
        raise RuntimeError("file too large")
    written = 0
    with open(dest, "wb") as fh:
        for chunk in resp.iter_content(1 << 16):
            written += len(chunk)
            if written > 60_000_000:
                raise RuntimeError("file too large")
            fh.write(chunk)


def has_data_card(seg: Segment) -> bool:
    c = seg.card
    return isinstance(c, dict) and c.get("type") in ("stat", "bullets", "timeline") and bool(
        c.get("value") or c.get("items"))


def gather(cfg, script: Script, workdir) -> List[VisualAsset]:
    run = _Run(cfg, script, Path(workdir))
    for pos, seg in enumerate(script.segments):
        slots = slots_needed(cfg, script, seg)
        chosen: List[VisualAsset] = []
        # 1. licensed pictures of the named subject
        photos: List[Candidate] = []
        try:
            cands = run.entity_candidates(seg)
            reserve = 1 if (has_data_card(seg) and slots >= 2) else 0
            photos = run.pick_photos(cands, max(0, slots - reserve), pos)
        except Exception as exc:
            log.warning("segment %s: Commons failed: %s", seg.index, exc)
        for cand in photos:
            asset = run.photo_asset(seg, cand, len(chosen) + 1, "full")
            if asset:
                chosen.append(asset)
                run._bump(cand.key, pos)
        # 2. stock b-roll for generic topics
        if len(chosen) < slots:
            chosen.extend(run.stock_assets(seg, slots - len(chosen) - (1 if has_data_card(seg) and slots >= 2 else 0), pos))
        # 3. generated cards fill the rest, never a mismatched picture
        if has_data_card(seg) and len(chosen) < slots:
            chosen.insert(0, run.card_asset(seg, len(chosen) + 1, "data"))
        if not chosen:
            chosen.append(run.card_asset(seg, 1, "data" if has_data_card(seg) else "text"))
        lines = cards.key_lines(seg.narration)
        shown = [c for c in photos if run.sources.get(c.key)]
        li = 0
        while len(chosen) < slots:
            n = len(chosen) + 1
            # alternate: a different crop of a real photo, then a key-line card
            if shown and len(chosen) % 2 == 1:
                variant = media.VARIANTS[1 + (len(chosen) // 2) % 2]
                asset = run.photo_asset(seg, shown[(len(chosen) // 2) % len(shown)], n, variant)
                if asset:
                    chosen.append(asset)
                    continue
            chosen.append(run.card_asset(seg, n, f"line{li}" if lines else "text"))
            li += 1
        run.assets.extend(chosen)
    _write_credits(Path(workdir), run.assets)
    return run.assets


def _write_credits(workdir: Path, assets: List[VisualAsset]) -> None:
    seen, credits = set(), []
    for a in assets:
        if a.provider == "generated" or not (a.source_url or a.author):
            continue
        key = (a.source_url, a.author)
        if key in seen:
            continue
        seen.add(key)
        credits.append({"segment": a.segment, "provider": a.provider, "author": a.author, "license": a.license,
                        "license_url": a.license_url, "source_url": a.source_url, "description": a.description})
    (workdir / "credits.json").write_text(json.dumps(credits, ensure_ascii=False, indent=2), encoding="utf-8")
