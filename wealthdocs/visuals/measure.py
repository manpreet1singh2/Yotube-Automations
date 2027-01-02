"""Developer tool: measure how much of a film's screen time is real media, and make contact sheets to look at.

    python -m wealthdocs.visuals.measure huang|ambani|datacenters|renewables [--offline]

Runs ``gather`` with no stock keys on a realistic 45-segment script (shape of ``writing/fixtures_en.py``), caches
every API answer on disk under ``work/samples/visuals/<name>/visuals/cache`` (re-runs cost no requests), prints a
JSON summary and writes ``sheet_*.jpg`` contact sheets next to it. Not used by the pipeline.
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

from PIL import Image, ImageDraw, ImageFont

from ..config import load
from ..models import Script, Segment, Topic
from . import collect

FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "visuals"
SAMPLES = Path(__file__).resolve().parents[2] / "work" / "samples" / "visuals"


def _filler(i: int, subject: str) -> str:
    from ..writing import fixtures_en as fx
    rows = fx.DOCUMENTARY + fx.DOC_BONUS
    return rows[(i * 7) % len(rows)][4].replace("{s}", subject)


def build_script(name: str) -> Script:
    subjects = json.loads((FIX / "measure_subjects.json").read_text(encoding="utf-8"))
    if name == "huang":
        data = json.loads((FIX / "script_huang.json").read_text(encoding="utf-8"))
        script = Script.from_dict(data)
        ents = {"Nvidia": ["Nvidia"]}
        for r in subjects["huang_extra"]:
            i = len(script.segments)
            script.segments.append(Segment(i, r[0], _filler(i, "Jensen Huang"), r[2], "fact", visual_kind=r[1],
                                           visual_query=r[2], entities=r[3] or ents["Nvidia"], card=r[4]))
        return script
    sub = subjects[name]
    topic = Topic(sub["kind"], "en", "%s-%s" % (sub["kind"], name), sub["subject"], sub["subject"],
                  wikipedia_title=sub.get("wikipedia", ""), wikidata_id=sub.get("wikidata", ""))
    segs = []
    for i, r in enumerate(sub["rows"]):
        segs.append(Segment(i, r[0], _filler(i, sub["subject"]), r[2], "fact", visual_kind=r[1], visual_query=r[2],
                            entities=list(r[3]), card=r[4]))
    return Script(topic, "en", sub["subject"], "", segments=segs)


def _frame(path: str, out: Path) -> bool:
    try:
        from ..video import tools
        tools.run(["-y", "-ss", "1", "-i", path, "-frames:v", "1", "-vf", "scale=480:-2", str(out)], timeout=60)
        return out.exists()
    except Exception:
        return False


def summarize(cfg, script: Script, assets, seconds: float) -> Dict[str, Any]:
    by_seg: Dict[int, list] = {}
    for a in assets:
        by_seg.setdefault(a.segment, []).append(a)
    secs = {"photo": 0.0, "video": 0.0, "card": 0.0}
    for seg in script.segments:
        mine = by_seg.get(seg.index, [])
        dur = collect.segment_seconds(cfg, script, seg)
        for a in mine:
            kind = "card" if a.media == "card" or a.provider == "generated" else ("video" if a.media == "video" else "photo")
            secs[kind] += dur / max(1, len(mine))
    total = sum(secs.values()) or 1.0
    uses = Counter(a.source_url for a in assets if a.provider != "generated" and a.source_url)
    providers = Counter(a.provider for a in assets if a.provider != "generated")
    return {"segments": len(script.segments), "film_seconds": round(total), "seconds_to_gather": round(seconds),
            "share": {k: round(v / total, 3) for k, v in secs.items()},
            "distinct_assets": len(uses), "providers": dict(providers),
            "worst_repeats": [[u, n] for u, n in uses.most_common(5) if n > 1]}


def contact_sheets(script: Script, assets, outdir: Path, per_sheet: int = 24) -> List[Path]:
    font = ImageFont.load_default()
    tiles = []
    seg_by = {s.index: s for s in script.segments}
    seen = set()
    for a in assets:
        if a.provider == "generated" or a.media == "card":
            continue
        key = (a.segment, a.source_url)
        if key in seen:
            continue
        seen.add(key)
        src = Path(a.path)
        if a.media == "video":
            fr = outdir / ("frame_%d_%s.jpg" % (a.segment, src.stem))
            if not _frame(a.path, fr):
                continue
            src = fr
        try:
            im = Image.open(src).convert("RGB")
            im.thumbnail((480, 270))
        except Exception:
            continue
        seg = seg_by[a.segment]
        tile = Image.new("RGB", (480, 340), (20, 20, 24))
        tile.paste(im, (0, 0))
        d = ImageDraw.Draw(tile)
        d.text((4, 274), "#%d %s/%s %s" % (a.segment, a.provider, a.media, seg.visual_kind), fill=(255, 220, 90), font=font)
        d.text((4, 288), ("q: " + seg.visual_query)[:78], fill=(255, 255, 255), font=font)
        d.text((4, 302), ("d: " + a.description)[:78], fill=(170, 200, 255), font=font)
        d.text((4, 316), ("by " + a.author + " | " + a.license)[:78], fill=(170, 170, 170), font=font)
        tiles.append(tile)
    paths = []
    for s in range(0, len(tiles), per_sheet):
        chunk = tiles[s:s + per_sheet]
        cols = 4
        rows = (len(chunk) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * 480, rows * 340), (0, 0, 0))
        for i, t in enumerate(chunk):
            sheet.paste(t, ((i % cols) * 480, (i // cols) * 340))
        p = outdir / ("sheet_%d.jpg" % (s // per_sheet + 1))
        sheet.save(p, quality=80)
        paths.append(p)
    return paths


def main(argv: List[str]) -> int:
    import logging
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    name = argv[0] if argv else "huang"
    for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY"):
        os.environ.pop(k, None)
    cfg = load(mock=False)
    cfg.data.setdefault("visuals", {})["api_cache"] = True
    script = build_script(name)
    outdir = SAMPLES / name
    outdir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    assets = collect.gather(cfg, script, outdir)
    took = time.time() - t0
    rep = summarize(cfg, script, assets, took)
    rep["sheets"] = [str(p) for p in contact_sheets(script, assets, outdir)]
    (outdir / "report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
