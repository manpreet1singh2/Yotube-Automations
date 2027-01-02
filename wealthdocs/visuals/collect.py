"""Collect visuals for every segment: Commons, optional stock, generated cards.

Never raises for a network, media or disk problem: every segment ends up with at least one valid,
openable asset (a generated card in the worst case) and the whole call is bounded by a time budget.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from PIL import Image, ImageDraw, ImageFont

from ..models import Script, Segment, VisualAsset
from . import cards, cards_more, media, relevance
from .commons import BudgetExceeded, Candidate, Client, Commons
from .openverse import Openverse
from .stock import Pexels, Pixabay, StockItem

log = logging.getLogger("wealthdocs.visuals")

ENTITY_KINDS = ("person", "company", "place", "event")
QUERY_KINDS = ("industry", "concept", "place", "event", "company")
STOCK_KINDS = ("industry", "concept", "place")
BROLL_KINDS = ("industry", "concept", "place", "event", "company")  # never person / stat / title
MOTION_FIRST_KINDS = ("industry", "concept")  # generic subjects: a clip beats a photo; others lead with a tied photo
DATA_CARD_TYPES = ("stat", "bullets", "timeline", "lesson", "risk", "comparison", "chart")
DEFAULT_BUDGET = 720.0  # seconds for the whole gather() call


def segment_seconds(cfg, script: Script, seg: Segment) -> float:
    wpm = cfg.get(f"voice.words_per_minute.{script.language}", 150) or 150
    return len(seg.narration.split()) / float(wpm) * 60.0


def slots_needed(cfg, script: Script, seg: Segment) -> int:
    max_s = float(cfg.get("visuals.max_seconds_per_visual", 9) or 9)
    return max(1, int(math.ceil(segment_seconds(cfg, script, seg) / max_s - 1e-9)))


def has_data_card(seg: Segment) -> bool:
    c = seg.card
    return isinstance(c, dict) and c.get("type") in DATA_CARD_TYPES and bool(
        c.get("value") or c.get("items") or c.get("title") or c.get("left"))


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
        self.known: Set[str] = set()  # every distinct usable candidate seen so far
        self.bad: Set[str] = set()  # candidates that failed download or quality checks
        self.sources: Dict[str, Path] = {}
        self.info: Dict[str, dict] = {}  # asset path -> metadata used for relevance checks
        self.t0 = time.time()
        budget = cfg.get("visuals.time_budget_seconds", DEFAULT_BUDGET)
        self.budget = float(DEFAULT_BUDGET if budget is None else budget)
        self.deadline = self.t0 + self.budget
        self.online = not cfg.mock
        allowed = cfg.get("visuals.allowed_licenses", ["Public domain", "CC0", "CC BY"])
        providers = list(cfg.get("visuals.providers", ["commons", "pexels", "pixabay", "generated"]))
        api_cache = self.cache if cfg.get("visuals.api_cache", False) else None  # on-disk cache of API answers
        self.client: Optional[Client] = Client(deadline=self.deadline, cache_dir=api_cache, delay=0.5) if self.online else None
        vcfg = cfg.get("visuals.video", {}) or {}
        self.video_enabled = self.online and "commons_video" in providers and vcfg.get("enabled", True)
        self.clip_cap = int(float(vcfg.get("max_clip_mb", 60)) * 1_000_000)
        self.video_total_cap = int(float(vcfg.get("max_total_mb", 300)) * 1_000_000)
        self.max_clips = int(vcfg.get("max_clips", 12))
        self.clip_seconds = float(vcfg.get("clip_seconds", 12))
        self.video_bytes = 0
        self.video_count = 0
        self.known_video: Set[str] = set()
        self.ov = None
        ocfg = cfg.get("visuals.openverse", {}) or {}
        if self.online and "openverse" in providers and ocfg.get("enabled", True):
            try:
                self.ov = Openverse(allowed, Client(deadline=self.deadline, retries=0, delay=0.5, cache_dir=None),
                                    cfg.secret("OPENVERSE_CLIENT_ID") or "", cfg.secret("OPENVERSE_CLIENT_SECRET") or "",
                                    sources=ocfg.get("sources") or None, max_queries=int(ocfg.get("max_queries", 40)),
                                    anon_max_queries=int(ocfg.get("anonymous_max_queries", 8)),
                                    cache_dir=self.cache if api_cache else None,
                                    min_width=int(ocfg.get("min_width", 1600)))
            except Exception as exc:
                log.warning("Openverse disabled: %s", exc)
        self.commons = None
        if self.online and "commons" in providers:
            try:
                self.commons = Commons(allowed, self.client)
            except Exception as exc:
                log.warning("Commons disabled: %s", exc)
        self.stock: List = []
        self.stock_fail: Dict[str, int] = {}
        if self.online:
            stock_client = Client(deadline=self.deadline, retries=1)
            for name, cls in (("pexels", Pexels), ("pixabay", Pixabay)):
                key = cfg.secret(name.upper() + "_API_KEY")
                if name in providers and key:
                    self.stock.append(cls(key, stock_client))

    # --- state -------------------------------------------------------------
    def out_of_time(self) -> bool:
        return time.time() > self.deadline

    def time_left(self) -> float:
        return self.deadline - time.time()

    def extras_ok(self) -> bool:
        """Optional extra lookups (clips, Openverse) stop when a quarter of the budget is left, so the cards
        that guarantee completion always have time."""
        return self.time_left() > 0.25 * self.budget

    def commons_alive(self) -> bool:
        return bool(self.commons) and not self.out_of_time() and getattr(self.commons, "errors", 0) < 8

    def _name(self, seg: Segment, n: int, suffix: str) -> Path:
        return self.dir / f"seg{seg.index:03d}_{n}{suffix}"

    def _bump(self, key: str, pos: int) -> None:
        c, _ = self.uses.get(key, (0, -99))
        self.uses[key] = (c + 1, pos)

    def cap(self) -> int:
        """A picture may appear at most twice in a film (a tiny pool gets cards, never a third showing)."""
        return 2

    # --- downloads -----------------------------------------------------------
    def _download(self, key: str, ext: str, fetch) -> Optional[Path]:
        dest = self.cache / (hashlib.sha1(key.encode()).hexdigest()[:16] + ext)
        if dest.exists():
            if dest.stat().st_size > 0:
                return dest
            dest.unlink()
        try:
            fetch(dest)
        except BudgetExceeded:
            _rm(dest)
            return None
        except Exception as exc:
            log.warning("download failed (%s): %s", key.split(":")[0], exc)
            _rm(dest)
            return None
        return dest

    def _fetch_valid_image(self, key: str, ext: str, fetch, strict: bool, min_width: int = 0) -> Optional[Path]:
        """Download (or reuse the cache), then verify it is really a decodable picture. A corrupt cache
        file is deleted and fetched once more."""
        for attempt in range(2):
            path = self._download(key, ext, fetch)
            if path is None:
                return None
            try:
                if not media.sniff_image(path):
                    raise ValueError("not an image (HTML error page or truncated download)")
                im = media.open_rgb(path)
                problem = media.quality_problem(im) if strict else ""
                if not problem and min_width and im.width < min_width:
                    problem = "only %d px wide" % im.width
                if problem:
                    log.info("skip %s: %s", key, problem)
                    self.bad.add(key)
                    return None
                return path
            except Exception as exc:
                log.info("bad file for %s: %s", key, exc)
                _rm(path)
        self.bad.add(key)
        return None

    # --- Commons candidates --------------------------------------------------
    def candidates(self, seg: Segment) -> List[Candidate]:
        if not self.commons_alive():
            return []
        topic = self.script.topic
        out: List[Candidate] = []
        names = [e for e in seg.entities if e and e.strip()]
        if not names and seg.visual_kind == "person" and topic.kind == "documentary" and topic.subject:
            names = [topic.subject]
        known = list(names) + [topic.subject] if topic.subject else list(names)
        if seg.visual_kind in ENTITY_KINDS or names:
            for i, name in enumerate(names[:3]):
                if not self.commons_alive():
                    break
                if seg.visual_kind == "person":
                    kind = "person" if i == 0 else "company"
                elif seg.visual_kind == "place":
                    kind = "place"
                elif seg.visual_kind == "event":
                    kind = "event"
                else:
                    kind = "company"
                is_subject = bool(topic.subject) and name.lower() == topic.subject.lower()
                wiki = topic.wikipedia_title if topic.wikipedia_title and is_subject else ""
                qid = topic.wikidata_id if is_subject else ""
                extra = seg.visual_query if seg.visual_kind == "event" and seg.visual_query else ""
                try:
                    out.extend(self.commons.for_entity(name, kind, wiki, extra, qid=qid, known=known))
                except TypeError:  # test doubles with the old signature
                    out.extend(self.commons.for_entity(name, kind, wiki, extra))
        if seg.visual_kind in QUERY_KINDS and seg.visual_query.strip() and self.commons_alive() \
                and hasattr(self.commons, "for_query"):
            informative = [w for w in seg.visual_query.split() if len(w) > 2]
            if len(informative) >= 2 or seg.visual_kind == "industry":
                out.extend(self.commons.for_query(seg.visual_query))
        seen, uniq = set(), []
        for c in sorted(out, key=lambda c: -c.score):
            ok, _why, _risk = relevance.matches(seg, self.script, relevance.info_for(c))
            if not ok:
                self.bad.add(c.key)
                continue
            if c.key not in seen and c.key not in self.bad:
                seen.add(c.key)
                uniq.append(c)
                self.known.add(c.key)
        return uniq

    def pick_photos(self, cands: List[Candidate], n: int, pos: int) -> List[Candidate]:
        cap = self.cap()
        usable = [c for c in cands if self.uses.get(c.key, (0, -99))[0] < cap]
        fresh = [c for c in usable if c.key not in self.uses]
        old = [c for c in usable if c.key in self.uses and pos - self.uses[c.key][1] >= 3]
        old.sort(key=lambda c: (self.uses[c.key][0], self.uses[c.key][1], -c.score))
        return (fresh + old)[:max(0, n)]

    def photo_asset(self, seg: Segment, cand: Candidate, n: int, variant: str) -> Optional[VisualAsset]:
        src = self.sources.get(cand.key)
        if src is None or not src.exists():
            ext = ".png" if cand.mime == "image/png" else ".jpg"
            strict = seg.visual_kind != "person"
            prov = self.ov if cand.provider == "openverse" else self.commons
            src = self._fetch_valid_image(cand.provider + ":" + cand.key, ext,
                                          lambda dest: prov.download(cand, dest), strict,
                                          min_width=self.ov.min_width if cand.provider == "openverse" and self.ov else 0)
            if src is None:
                self.bad.add(cand.key)
                return None
            self.sources[cand.key] = src
        tag = cand.provider or "commons"
        out = self._name(seg, n, f"_{tag}.jpg" if variant == "full" else f"_{tag}_{variant}.jpg")
        try:
            media.compose(src, out, variant)
            if variant == "full":
                media.save_source(src, out.with_name(out.stem + "_src.jpg"))
        except Exception as exc:
            log.warning("cannot process %s: %s", cand.title, exc)
            return None
        self.info[str(out)] = relevance.info_for(cand)
        return VisualAsset(segment=seg.index, path=str(out), media="image", width=media.W, height=media.H,
                           description=cand.description[:200], author=cand.author, license=cand.license,
                           license_url=cand.license_url, source_url=cand.page_url, provider=cand.provider or "commons")

    # --- Openverse photos -----------------------------------------------------------
    def ov_candidates(self, seg: Segment) -> List[Candidate]:
        """Openverse b-roll for generic subjects only (never a named person). Strict query match."""
        if self.ov is None or not self.ov.alive or seg.visual_kind not in BROLL_KINDS or not self.extras_ok():
            return []
        q = seg.visual_query.strip()
        informative = [w for w in q.split() if len(w) > 2]
        if len(informative) < 2 and seg.visual_kind != "industry":
            return []
        try:
            cands = self.ov.for_query(q)
        except BudgetExceeded:
            return []
        except Exception as exc:
            log.info("Openverse lookup failed: %s", exc)
            return []
        out = []
        for c in cands:
            ok, _why, _risk = relevance.matches(seg, self.script, relevance.info_for(c), "openverse")
            if ok and c.key not in self.bad:
                out.append(c)
                self.known.add(c.key)
        return out

    # --- Commons video ----------------------------------------------------------------
    def video_candidates(self, seg: Segment) -> List[Candidate]:
        if not (self.video_enabled and self.commons_alive() and hasattr(self.commons, "for_video")) \
                or seg.visual_kind not in BROLL_KINDS or not self.extras_ok():
            return []
        if self.video_count >= self.max_clips or self.video_bytes >= self.video_total_cap:
            return []
        q = seg.visual_query.strip()
        informative = [w for w in q.split() if len(w) > 2]
        if len(informative) < 2 and seg.visual_kind != "industry":
            return []
        try:
            cands = self.commons.for_video(q, max_bytes=self.clip_cap)
        except BudgetExceeded:
            return []
        except Exception as exc:
            log.info("video lookup failed: %s", exc)
            return []
        out = []
        for c in cands:
            ok, _why, _risk = relevance.matches(seg, self.script, relevance.info_for(c))
            if ok and c.key not in self.bad:
                out.append(c)
                self.known_video.add(c.key)
        return out

    def pick_clips(self, cands: List[Candidate], n: int, pos: int) -> List[Candidate]:
        cap = 1 if len(self.known_video) >= 4 else 2  # a clip may be shown twice only when few exist
        usable = [c for c in cands if self.uses.get(c.key, (0, -99))[0] < cap]
        fresh = [c for c in usable if c.key not in self.uses]
        old = [c for c in usable if c.key in self.uses and pos - self.uses[c.key][1] >= 5]
        return (fresh + old)[:max(0, n)]

    def clip_asset(self, seg: Segment, cand: Candidate, n: int) -> Optional[VisualAsset]:
        """Download the first seconds of a Commons video derivative, cut it into a clean muted clip and check
        that it decodes. Returns None (and remembers the failure) for anything unusable."""
        if self.video_count >= self.max_clips or self.video_bytes >= self.video_total_cap or self.out_of_time():
            return None
        ext = ".mp4" if str(cand.extra.get("derivative", "")).endswith(".mp4") else ".webm"
        raw = self._download("video:" + cand.key, ext,
                             lambda dest: self.commons.download_video(cand, dest, self.clip_cap))
        if raw is None:
            self.bad.add(cand.key)
            return None
        try:
            size = raw.stat().st_size
            if size > self.clip_cap or not media.is_video(raw):
                raise ValueError("not a playable video (HTML page, truncated or oversize file)")
            if self.video_bytes + size > self.video_total_cap:
                return None
            final = self._name(seg, n, "_commons" + ext)
            info = _cut_clip(raw, final, self.clip_seconds, complete=cand.duration <= self.clip_seconds + 3)
            if info is None:
                raise ValueError("clip does not decode")
        except Exception as exc:
            log.info("skip clip %s: %s", cand.title, exc)
            _rm(raw)
            self.bad.add(cand.key)
            return None
        self.video_bytes += size
        self.video_count += 1
        self.info[str(final)] = relevance.info_for(cand)
        return VisualAsset(segment=seg.index, path=str(final), media="video", width=info["width"], height=info["height"],
                           duration=info["duration"], description=cand.description[:200], author=cand.author,
                           license=cand.license, license_url=cand.license_url, source_url=cand.page_url,
                           provider="commons")

    # --- stock -----------------------------------------------------------------
    def stock_assets(self, seg: Segment, n: int, pos: int) -> List[VisualAsset]:
        if n <= 0 or not self.stock or not seg.visual_query or seg.visual_kind not in STOCK_KINDS:
            return []
        items: List[StockItem] = []
        for prov in list(self.stock):
            if self.out_of_time():
                break
            try:
                items.extend(prov.videos(seg.visual_query))
                if len(items) < n:
                    items.extend(prov.photos(seg.visual_query))
                self.stock_fail[prov.name] = 0
            except Exception as exc:
                text = str(exc)
                self.stock_fail[prov.name] = self.stock_fail.get(prov.name, 0) + 1
                quota = "429" in text or "403" in text or "401" in text
                log.warning("%s search failed: %s", prov.name, text[:120])
                if quota or self.stock_fail[prov.name] >= 3:
                    log.warning("%s disabled for this run", prov.name)
                    self.stock.remove(prov)
        out: List[VisualAsset] = []
        for item in items:
            if len(out) >= n or self.out_of_time():
                break
            if item.key in self.uses or item.key in self.bad:
                continue
            asset = self._stock_one(seg, item, len(out) + 1)
            if asset:
                self._bump(item.key, pos)
                out.append(asset)
            else:
                self.bad.add(item.key)
        return out

    def _stock_one(self, seg: Segment, item: StockItem, idx: int) -> Optional[VisualAsset]:
        client = self.client
        if item.media == "video":
            path = self._download(item.key, ".mp4", lambda dest: _save_stream(client, item.url, dest))
            if path is None:
                return None
            if not media.is_mp4(path):
                _rm(path)
                return None
            final = self._name(seg, 100 + idx, f"_{item.provider}.mp4")
            try:
                final.write_bytes(path.read_bytes())
            except OSError:
                return None
            asset = VisualAsset(segment=seg.index, path=str(final), media="video", width=item.width,
                                height=item.height, duration=item.duration, description=item.description[:200])
        else:
            path = self._fetch_valid_image(item.key, ".jpg", lambda dest: _save_stream(client, item.url, dest), True)
            if path is None:
                return None
            final = self._name(seg, 100 + idx, f"_{item.provider}.jpg")
            try:
                media.compose(path, final)
            except Exception:
                _rm(path)
                return None
            asset = VisualAsset(segment=seg.index, path=str(final), media="image", width=media.W,
                                height=media.H, description=item.description[:200])
        asset.author, asset.license, asset.license_url = item.author, item.license, item.license_url
        asset.source_url, asset.provider = item.page_url, item.provider
        return asset

    # --- cards -------------------------------------------------------------------
    def card_asset(self, seg: Segment, n: int, kind: str, ordinal: int = 0) -> VisualAsset:
        """A generated card. If drawing fails for any reason a plain fallback image is written instead."""
        out = self._name(seg, n, f"_card_{kind}.png")
        desc = cards.fallback_text(seg)
        try:
            made = None
            if kind == "data":
                made = cards.data_card(self.cfg, seg, self.language, out)
            elif kind == "auto":
                made = cards_more.auto_card(self.cfg, seg, self.language, out, ordinal)
            if made is None and kind in ("data", "auto"):
                kind = "icon"
            if kind == "icon":
                if seg.visual_kind == "title":
                    cards.title_card(self.cfg, desc, "", self.language, out, seg.section, seg.claim_kind)
                else:
                    cards_more.icon_text_card(self.cfg, desc, seg.visual_kind, self.language, out, seg.section,
                                              seg.claim_kind)
            elif kind.startswith("line"):
                lines = cards.key_lines(seg.narration)
                line = lines[int(kind[4:] or 0) % len(lines)] if lines else desc
                cards.text_card(self.cfg, line, self.language, out, seg.section, seg.claim_kind,
                                eyebrow=seg.on_screen.strip() or None)
                desc = line
            elif kind == "text":
                cards.text_card(self.cfg, desc, self.language, out, seg.section, seg.claim_kind)
        except Exception as exc:
            log.warning("card drawing failed (%s): %s", kind, exc)
            _plain_card(out, desc)
        if not out.exists():
            _plain_card(out, desc)
        return VisualAsset(segment=seg.index, path=str(out), media="card", width=cards.W, height=cards.H,
                           description=desc[:200], provider="generated")


def _rm(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _plain_card(out: Path, text: str) -> None:
    """Last-resort card that needs nothing but Pillow's built-in font."""
    out.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (cards.W, cards.H), (10, 14, 26))
    try:
        d = ImageDraw.Draw(im)
        d.text((160, 480), (text or "")[:90], fill=(248, 250, 252), font=ImageFont.load_default())
    except Exception:
        pass
    im.save(out, "PNG")


def _cut_clip(raw: Path, final: Path, seconds: float, complete: bool) -> Optional[Dict[str, float]]:
    """Remux the first ``seconds`` of ``raw`` into ``final`` (stream copy, audio dropped). Works on files cut off
    mid-stream. Returns {width,height,duration} when the result decodes, else None. Without ffmpeg only a
    complete file can be kept as it is."""
    try:
        from ..video import tools
    except Exception:
        tools = None
    if tools is not None:
        try:
            tools.run(["-y", "-i", str(raw), "-t", "%.2f" % seconds, "-an", "-c:v", "copy", str(final)],
                      timeout=120, check=False)
            info = tools.probe(str(final))
            v = info.get("video")
            if v and v["width"] >= 1200 and info["duration"] >= 3.5 and tools.decodes(final, 1.0):
                return {"width": int(v["width"]), "height": int(v["height"]), "duration": float(info["duration"])}
        except Exception as exc:
            log.info("clip remux failed: %s", exc)
        _rm(final)
        return None
    if complete and media.is_video(raw):
        final.write_bytes(raw.read_bytes())
        return {"width": 1280, "height": 720, "duration": seconds}
    return None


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


def asset_ok(a: VisualAsset) -> bool:
    """True when the file exists and really opens (image/card) or looks like an MP4 (video)."""
    try:
        p = Path(a.path)
        if a.media == "video":
            return media.is_video(p)
        with Image.open(p) as im:
            im.verify()
        with Image.open(p) as im:
            return im.size[0] > 0 and im.size[1] > 0
    except Exception:
        return False


def _interleave(first: list, second: list) -> list:
    out = []
    for i in range(max(len(first), len(second))):
        if i < len(first):
            out.append(first[i])
        if i < len(second):
            out.append(second[i])
    return out


def _segment(run: _Run, seg: Segment, pos: int, slots: int, ordinal: int) -> List[VisualAsset]:
    chosen: List[VisualAsset] = []
    wants_data = has_data_card(seg)
    reserve = 1 if wants_data else 0
    free = slots - reserve
    photos: List[Candidate] = []
    clips: List[Candidate] = []
    # 1. candidates: licensed pictures tied to the subject (Commons), moving b-roll, Openverse photos
    if not run.out_of_time():
        try:
            photos = run.pick_photos(run.candidates(seg), free, pos)
        except BudgetExceeded:
            photos = []
        except Exception as exc:
            log.warning("segment %s: Commons failed: %s", seg.index, exc)
    if free > 0 and not run.out_of_time():
        try:
            clips = run.pick_clips(run.video_candidates(seg), 2 if free >= 4 else 1, pos)
        except Exception as exc:
            log.warning("segment %s: video failed: %s", seg.index, exc)
        if len(photos) + len(clips) < free:
            try:
                photos = photos + run.pick_photos(run.ov_candidates(seg), free - len(photos) - len(clips), pos)
            except Exception as exc:
                log.warning("segment %s: Openverse failed: %s", seg.index, exc)
    # 2. order: generic subjects lead with motion; named places/events/companies lead with the tied photo
    plan = _interleave(clips, photos) if seg.visual_kind in MOTION_FIRST_KINDS else _interleave(photos[:1], _interleave(clips, photos[1:]))
    shown: List[Candidate] = []
    for cand in plan:
        if len(chosen) >= free or run.out_of_time():
            break
        if cand.media == "video":
            asset = run.clip_asset(seg, cand, len(chosen) + 1)
        else:
            asset = run.photo_asset(seg, cand, len(chosen) + 1, "full")
            if asset:
                shown.append(cand)
        if asset:
            chosen.append(asset)
            run._bump(cand.key, pos)
    # 3. optional free stock b-roll (keys required)
    if len(chosen) < free:
        try:
            chosen.extend(run.stock_assets(seg, free - len(chosen), pos))
        except Exception as exc:
            log.warning("segment %s: stock failed: %s", seg.index, exc)
    # 4. script-supplied data card goes first
    if wants_data:
        chosen.insert(0, run.card_asset(seg, len(chosen) + 1, "data"))
    # 5. fill the rest: designed card, crops of real photos, key lines last
    used_auto = used_icon = False
    li = 0
    while len(chosen) < slots or not chosen:
        n = len(chosen) + 1
        if not used_auto and (seg.section in ("lessons", "risks") or cards_more.extract_fact(seg.narration)) \
                and not wants_data:
            used_auto = True
            chosen.append(run.card_asset(seg, n, "auto", ordinal))
        elif not used_auto and not used_icon and not shown:
            used_icon = True
            chosen.append(run.card_asset(seg, n, "icon"))
        elif shown and len(chosen) % 2 == 1:
            variant = media.VARIANTS[1 + (len(chosen) // 2) % 2]
            src_c = shown[(len(chosen) // 2) % len(shown)]
            asset = run.photo_asset(seg, src_c, n, variant)
            if asset:
                run._bump(src_c.key, pos)
            chosen.append(asset or run.card_asset(seg, n, "icon"))
        elif not used_icon:
            used_icon = True
            chosen.append(run.card_asset(seg, n, "icon"))
        else:
            kind = f"line{li}" if cards.key_lines(seg.narration) else "text"
            li += 1
            chosen.append(run.card_asset(seg, n, kind))
    return chosen


def gather(cfg, script: Script, workdir) -> List[VisualAsset]:
    workdir = Path(workdir)
    try:
        run = _Run(cfg, script, workdir)
    except Exception as exc:  # even setup problems must not stop the video
        log.error("visuals setup failed, using cards only: %s", exc)
        run = None
    result: List[VisualAsset] = []
    ordinal = 0
    for pos, seg in enumerate(script.segments):
        if seg.section == "lessons":
            ordinal += 1
        slots = slots_needed(cfg, script, seg)
        got: List[VisualAsset] = []
        try:
            if run is None:
                raise RuntimeError("no run state")
            got = _segment(run, seg, pos, slots, ordinal)
            got = [a for a in got if asset_ok(a) and relevance.matches(
                seg, script, run.info.get(a.path), a.provider)[0]]
        except Exception as exc:
            log.warning("segment %s: falling back to cards (%s)", seg.index, exc)
            got = []
        if len(got) < slots or not got:
            got = _cards_only(cfg, script, seg, slots, ordinal, got)
        result.extend(got)
    try:
        if run is not None:
            (run.dir / relevance.SIDECAR).write_text(json.dumps(run.info, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        log.warning("could not write relevance.json: %s", exc)
    try:
        _write_credits(workdir, result)
    except Exception as exc:
        log.warning("could not write credits.json: %s", exc)
    return result


def _cards_only(cfg, script: Script, seg: Segment, slots: int, ordinal: int,
                have: List[VisualAsset]) -> List[VisualAsset]:
    """Top up a segment to ``slots`` assets using only local cards (used after any failure)."""
    out = list(have)
    helper = _CardMaker(cfg, script, Path(have[0].path).parent if have else _fallback_dir(cfg, script))
    kinds = ["data" if has_data_card(seg) else "auto", "icon"] + ["line%d" % i for i in range(max(0, slots))]
    for kind in kinds:
        if len(out) >= slots and out:
            break
        a = helper.card_asset(seg, len(out) + 1 + 50, kind, ordinal)
        if asset_ok(a):
            out.append(a)
    while not out or len(out) < slots:
        a = helper.card_asset(seg, len(out) + 1 + 60, "text", ordinal)
        out.append(a)
    return out


def _fallback_dir(cfg, script: Script) -> Path:
    d = Path(cfg.root) / "work" / "visuals_fallback"
    d.mkdir(parents=True, exist_ok=True)
    return d


class _CardMaker(_Run):
    """Card-only subset of _Run (no network, no caches)."""

    def __init__(self, cfg, script: Script, directory: Path):
        self.cfg = cfg
        self.script = script
        self.language = script.language
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)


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
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "credits.json").write_text(json.dumps(credits, ensure_ascii=False, indent=2), encoding="utf-8")
