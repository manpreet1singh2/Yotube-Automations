"""Helpers shared by the audio/video tests: tiny pictures, a test video and hand-built scripts."""
from __future__ import annotations

from pathlib import Path
from typing import List

from PIL import Image, ImageDraw, ImageFont

from wealthdocs.config import Config, ROOT
from wealthdocs.models import Script, Segment, Topic, VisualAsset

FONTS = ROOT / "assets" / "fonts"


def make_cfg(root: Path = ROOT, mock: bool = False, width: int = 640, height: int = 360, **video) -> Config:
    from wealthdocs import config as C
    cfg = C.load(mock=mock)
    cfg.root = Path(root)
    cfg.data["video"].update({"width": width, "height": height, "fps": 30, "burn_captions": True})
    cfg.data["video"].update(video)
    return cfg


def gradient_image(path: Path, size, text: str, hue: int = 0, font_file: str = "NotoSans-Bold.ttf") -> Path:
    w, h = size
    img = Image.new("RGB", size)
    d = ImageDraw.Draw(img)
    for y in range(h):
        f = y / float(h)
        d.line([(0, y), (w, y)], fill=(int(40 + 160 * f) % 256, (hue + int(90 * (1 - f))) % 256, int(150 - 80 * f)))
    for i in range(0, w, max(20, w // 16)):
        d.line([(i, 0), (i, h)], fill=(255, 255, 255), width=1)
    font = ImageFont.truetype(str(FONTS / font_file), max(18, h // 8))
    d.text((w // 20, h // 3), text, fill=(255, 255, 255), font=font)
    img.save(path)
    return path


def make_test_video(path: Path, ffmpeg: str, seconds: int = 3, size: str = "320x240") -> Path:
    import subprocess
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=%s:rate=25:duration=%d" % (size, seconds), "-pix_fmt", "yuv420p", "-y", str(path)],
                   check=True)
    return path


EN_TEXTS = [
    ("hook", "Money", "fact", "In 1999, he paid $1.2 billion for a company nobody wanted. Everyone laughed."),
    ("intro", "Who was he?", "fact", "Born in a small town, he started with five hundred dollars and a stubborn idea."),
    ("body", "The first deal", "fact", "His first deal doubled his money in a year. Then he did it again, and again."),
    ("body", "The first deal", "prediction", "Analysts now expect the stake to grow ten times by 2035, but nobody can promise that."),
    ("lessons", "Lessons", "lesson", "The lesson is simple. Buy value, stay patient, and never borrow what you cannot repay."),
    ("conclusion", "Conclusion", "opinion", "In my view, patience beat genius here, and that is the real story."),
]
HI_TEXTS = [
    ("hook", "पैसे की कहानी", "fact", "उसने 1999 में ₹500 करोड़ में एक ऐसी कंपनी खरीदी जिसे कोई नहीं चाहता था।"),
    ("intro", "वह कौन था?", "fact", "एक छोटे शहर में जन्मे, उसने सिर्फ़ पाँच सौ रुपये और एक ज़िद से शुरुआत की।"),
    ("body", "पहला सौदा", "fact", "पहले सौदे में उसका पैसा एक साल में दोगुना हो गया, फिर उसने यही बार-बार किया।"),
    ("body", "पहला सौदा", "prediction", "विश्लेषकों का अनुमान है कि 2035 तक यह हिस्सेदारी दस गुना हो सकती है, पर गारंटी कोई नहीं देता।"),
    ("lessons", "सीख", "lesson", "सीख सीधी है। मूल्य देखकर खरीदें, धैर्य रखें, और वह उधार कभी न लें जो चुका न सकें।"),
    ("conclusion", "निष्कर्ष", "opinion", "मेरी राय में यहाँ धैर्य ने प्रतिभा को हराया, और यही असली कहानी है।"),
]


def make_script(language: str = "en", n: int = 6) -> Script:
    rows = (HI_TEXTS if language == "hi" else EN_TEXTS)[:n]
    topic = Topic(kind="documentary", language=language, slug="test-%s" % language, title="Test", subject="Test")
    segs = [Segment(index=i, section=sec, narration=txt, on_screen=head, claim_kind=kind)
            for i, (sec, head, kind, txt) in enumerate(rows)]
    title = "The Man Who Bought What Nobody Wanted" if language == "en" else "वह आदमी जिसने वह खरीदा जो कोई नहीं चाहता था"
    return Script(topic=topic, language=language, title=title, description="d", segments=segs)


def make_assets(script: Script, folder: Path, ffmpeg: str = "") -> List[VisualAsset]:
    folder.mkdir(parents=True, exist_ok=True)
    hindi = script.language == "hi"
    font = "NotoSansDevanagari-Bold.ttf" if hindi else "NotoSans-Bold.ttf"
    assets: List[VisualAsset] = []
    for seg in script.segments:
        i = seg.index
        kind = i % 3
        if kind == 0:   # landscape
            p = gradient_image(folder / ("a%d.png" % i), (1600, 900), "Slide %d" % i if not hindi else "स्लाइड %d" % i, 10 * i, font)
            assets.append(VisualAsset(i, str(p), "image", 1600, 900, author="A. Person", license="CC BY 4.0", provider="commons"))
        elif kind == 1:  # portrait + a second image (crossfade)
            p = gradient_image(folder / ("a%d.png" % i), (600, 900), "Portrait", 40 + i, font)
            q = gradient_image(folder / ("b%d.png" % i), (1280, 720), "Second", 90 + i, font)
            assets.append(VisualAsset(i, str(p), "image", 600, 900, author="B. Photographer", license="Public domain", provider="commons"))
            assets.append(VisualAsset(i, str(q), "image", 1280, 720, provider="generated"))
        else:           # small image or video
            if ffmpeg:
                v = make_test_video(folder / ("v%d.mp4" % i), ffmpeg)
                assets.append(VisualAsset(i, str(v), "video", 320, 240, duration=3.0, provider="pexels", author="C. Filmer", license="Pexels License"))
            else:
                p = gradient_image(folder / ("a%d.png" % i), (400, 300), "Small", 120, font)
                assets.append(VisualAsset(i, str(p), "image", 400, 300))
    return assets
