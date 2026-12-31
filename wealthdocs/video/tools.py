"""Locate and run ffmpeg/ffprobe; probe media (ffprobe if present, else parse `ffmpeg -i`)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional


class FFmpegError(RuntimeError):
    pass


@lru_cache(maxsize=None)
def ffmpeg_bin() -> str:
    env = os.environ.get("FFMPEG_BIN", "").strip()
    if env and Path(env).exists():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # noqa: BLE001
        raise FFmpegError("ffmpeg not found: install it (apt install ffmpeg) or set FFMPEG_BIN") from exc


@lru_cache(maxsize=None)
def ffprobe_bin() -> Optional[str]:
    env = os.environ.get("FFPROBE_BIN", "").strip()
    if env and Path(env).exists():
        return env
    found = shutil.which("ffprobe")
    if found:
        return found
    sibling = Path(ffmpeg_bin()).parent / "ffprobe"
    return str(sibling) if sibling.exists() else None


def run(args: List[str], cwd: Optional[Path] = None, timeout: int = 900, check: bool = True) -> subprocess.CompletedProcess:
    """Run ffmpeg with a hard timeout (a hung process is killed and reported as FFmpegError)."""
    cmd = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error" if check else "info"] + args
    try:
        proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                              errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError("ffmpeg timed out after %ss: %s" % (timeout, " ".join(args)[:300])) from exc
    if check and proc.returncode != 0:
        raise FFmpegError("ffmpeg failed (%d): %s\n%s" % (proc.returncode, " ".join(args)[:400], proc.stderr[-1500:]))
    return proc


def has_filter(name: str) -> bool:
    out = subprocess.run([ffmpeg_bin(), "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return re.search(r"\s%s\s" % re.escape(name), out) is not None


def has_libass() -> bool:
    return has_filter("subtitles") and has_filter("ass")


def _parse_ts(s: str) -> float:
    h, m, sec = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(sec)


def probe(path) -> Dict[str, Any]:
    """{"duration": float, "video": {codec,width,height,pix_fmt,fps,profile}|None, "audio": {codec,sample_rate,channels}|None}"""
    path = str(path)
    fp = ffprobe_bin()
    if fp:
        proc = subprocess.run([fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                              capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            raise FFmpegError("ffprobe failed: " + proc.stderr[-500:])
        data = json.loads(proc.stdout)
        info: Dict[str, Any] = {"duration": float(data.get("format", {}).get("duration") or 0), "video": None, "audio": None}
        for st in data.get("streams", []):
            if st["codec_type"] == "video" and info["video"] is None:
                num, den = (st.get("avg_frame_rate") or "0/1").split("/")
                rot = 0.0
                try:
                    rot = float((st.get("tags") or {}).get("rotate") or 0)
                except ValueError:
                    pass
                for sd in st.get("side_data_list") or []:
                    if "rotation" in sd:
                        rot = float(sd["rotation"])
                info["video"] = {"codec": st["codec_name"], "width": st["width"], "height": st["height"],
                                 "rotation": rot, "duration": float(st.get("duration") or 0),
                                 "pix_fmt": st.get("pix_fmt", ""), "profile": st.get("profile", ""),
                                 "fps": float(num) / float(den) if float(den) else 0.0}
            elif st["codec_type"] == "audio" and info["audio"] is None:
                info["audio"] = {"codec": st["codec_name"], "sample_rate": int(st.get("sample_rate") or 0),
                                 "duration": float(st.get("duration") or 0),
                                 "channels": int(st.get("channels") or 0)}
        return info
    proc = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", path], capture_output=True, text=True, timeout=120)
    err = proc.stderr
    info = {"duration": 0.0, "video": None, "audio": None}
    m = re.search(r"Duration:\s*(\d+:\d+:[\d.]+)", err)
    if m:
        info["duration"] = _parse_ts(m.group(1))
    vline = re.search(r"Stream #\d+:\d+[^\n]*?: Video: ([^\n]*)", err)
    if vline:
        line = vline.group(1)
        codec = re.match(r"(\w+)", line)
        dims = re.search(r"\b(\d{2,5})x(\d{2,5})\b", line)
        fps = re.search(r"([\d.]+) fps", line)
        pix = re.search(r"\b(yuvj?\d{3}p\w*|gray\w*|rgb\w+|bgr\w+|pal8|nv12|nv21)", line)
        prof = re.match(r"\w+ \(([^)]*)\)", line)
        if codec and dims:
            info["video"] = {"codec": codec.group(1), "profile": prof.group(1) if prof else "",
                             "pix_fmt": pix.group(1) if pix else "", "width": int(dims.group(1)),
                             "height": int(dims.group(2)), "fps": float(fps.group(1)) if fps else 0.0}
    m = re.search(r"Stream #\d+:\d+.*?: Audio: (\w+)[^,]*, (\d+) Hz, (\w+)", err)
    if m:
        ch = {"mono": 1, "stereo": 2}.get(m.group(3), 2)
        info["audio"] = {"codec": m.group(1), "sample_rate": int(m.group(2)), "channels": ch}
    if info["video"]:
        m = re.search(r"rotat\w* (?:of )?(-?[\d.]+)", err)
        info["video"]["rotation"] = float(m.group(1)) if m else 0.0
    if not info["video"] and not info["audio"]:
        raise FFmpegError("cannot read media: " + path)
    return info


def decodes(path, seconds: float = 1.0) -> bool:
    """True if the first `seconds` of the file decode without errors (cheap sanity check for stock clips)."""
    try:
        proc = run(["-v", "error", "-t", "%.2f" % seconds, "-i", str(path), "-an", "-f", "null", "-"],
                   check=False, timeout=60)
    except FFmpegError:
        return False
    return proc.returncode == 0 and "error" not in proc.stderr.lower().replace("-loglevel", "")


def version() -> str:
    out = subprocess.run([ffmpeg_bin(), "-version"], capture_output=True, text=True).stdout
    m = re.search(r"ffmpeg version (\S+)", out)
    return m.group(1) if m else "unknown"


def detect_silence(path, noise_db: float = -45.0, min_seconds: float = 2.5) -> List[Dict[str, float]]:
    proc = run(["-i", str(path), "-vn", "-af", "silencedetect=noise=%ddB:d=%s" % (noise_db, min_seconds),
                "-f", "null", "-"], check=False)
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", proc.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: (-?[\d.]+)", proc.stderr)]
    out = []
    for i, s in enumerate(starts):
        out.append({"start": max(0.0, s), "end": ends[i] if i < len(ends) else float("inf")})
    return out


def detect_black(path, min_seconds: float = 2.0) -> List[Dict[str, float]]:
    proc = run(["-i", str(path), "-an", "-vf", "blackdetect=d=%s:pix_th=0.06:pic_th=0.98" % min_seconds,
                "-f", "null", "-"], check=False)
    return [{"start": float(a), "end": float(b)} for a, b in
            re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", proc.stderr)]


def measure_loudness(path, audio_only_input: bool = True) -> Dict[str, float]:
    """Integrated loudness (LUFS) and true peak via loudnorm analysis."""
    proc = run(["-i", str(path), "-vn", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
               check=False)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", proc.stderr, re.S)
    if not m:
        raise FFmpegError("loudness measurement failed")
    d = json.loads(m.group(0))
    return {"i": float(d["input_i"]), "tp": float(d["input_tp"]), "lra": float(d["input_lra"]),
            "thresh": float(d["input_thresh"]), "offset": float(d["target_offset"])}
