"""Number, year, currency and acronym handling in speech (the normaliser is the only thing that speaks digits)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from media_fixtures import make_cfg  # noqa: E402
from wealthdocs import audio  # noqa: E402
from wealthdocs.audio import engines, text as T  # noqa: E402

# Hindi 0-99 written independently of the implementation (standard forms).
HI_0_99 = {
    0: "शून्य", 1: "एक", 2: "दो", 3: "तीन", 4: "चार", 5: "पाँच", 6: "छह", 7: "सात", 8: "आठ", 9: "नौ",
    10: "दस", 11: "ग्यारह", 12: "बारह", 13: "तेरह", 14: "चौदह", 15: "पंद्रह", 16: "सोलह", 17: "सत्रह",
    18: "अठारह", 19: "उन्नीस", 20: "बीस", 21: "इक्कीस", 22: "बाईस", 23: "तेईस", 24: "चौबीस", 25: "पच्चीस",
    26: "छब्बीस", 27: "सत्ताईस", 28: "अट्ठाईस", 29: "उनतीस", 30: "तीस", 31: "इकतीस", 32: "बत्तीस",
    33: "तैंतीस", 34: "चौंतीस", 35: "पैंतीस", 36: "छत्तीस", 37: "सैंतीस", 38: "अड़तीस", 39: "उनतालीस",
    40: "चालीस", 41: "इकतालीस", 42: "बयालीस", 43: "तैंतालीस", 44: "चौवालीस", 45: "पैंतालीस",
    46: "छियालीस", 47: "सैंतालीस", 48: "अड़तालीस", 49: "उनचास", 50: "पचास", 51: "इक्यावन", 52: "बावन",
    53: "तिरपन", 54: "चौवन", 55: "पचपन", 56: "छप्पन", 57: "सत्तावन", 58: "अट्ठावन", 59: "उनसठ", 60: "साठ",
    61: "इकसठ", 62: "बासठ", 63: "तिरसठ", 64: "चौंसठ", 65: "पैंसठ", 66: "छियासठ", 67: "सड़सठ", 68: "अड़सठ",
    69: "उनहत्तर", 70: "सत्तर", 71: "इकहत्तर", 72: "बहत्तर", 73: "तिहत्तर", 74: "चौहत्तर", 75: "पचहत्तर",
    76: "छिहत्तर", 77: "सतहत्तर", 78: "अठहत्तर", 79: "उन्यासी", 80: "अस्सी", 81: "इक्यासी", 82: "बयासी",
    83: "तिरासी", 84: "चौरासी", 85: "पचासी", 86: "छियासी", 87: "सत्तासी", 88: "अट्ठासी", 89: "नवासी",
    90: "नब्बे", 91: "इक्यानवे", 92: "बानवे", 93: "तिरानवे", 94: "चौरानवे", 95: "पंचानवे", 96: "छियानवे",
    97: "सत्तानवे", 98: "अट्ठानवे", 99: "निन्यानवे",
}


@pytest.mark.parametrize("n", range(100))
def test_hindi_0_to_99_word_by_word(n):
    assert T.hindi_int(n) == HI_0_99[n]


EN_CASES = [
    # years sound like years
    ("In 1993 he left.", "nineteen ninety-three"), ("In 2000 he left.", "In two thousand he"),
    ("In 2008 he left.", "two thousand eight"), ("In 2023 he left.", "twenty twenty-three"),
    ("By 2026 it grew.", "twenty twenty-six"), ("In 1905 and 1900.", "nineteen oh-five and nineteen hundred"),
    ("by 2100", "twenty-one hundred"),
    # ranges, decades, dates, times
    ("during 2023-24", "twenty twenty-three to twenty-four"), ("from 1990-95", "nineteen ninety to ninety-five"),
    ("from 2005-08", "two thousand five to oh eight"), ("from 1998-2004", "nineteen ninety-eight to two thousand four"),
    ("in the 1990s", "the nineteen nineties"), ("the 2000s", "the two thousands"), ("the 1980's", "nineteen eighties"),
    ("born April 5, 1993", "April fifth, nineteen ninety-three"), ("on 5 April 1993", "the fifth of April nineteen ninety-three"),
    ("at 9:30 am", "nine thirty a m"), ("at 3 p.m.", "three p m"),
    # money
    ("$1.2 billion", "one point two billion dollars"), ("US$200", "two hundred dollars"), ("$200", "two hundred dollars"),
    ("₹500 crore", "five hundred crore rupees"), ("Rs 500", "five hundred rupees"), ("Rs. 1,000", "one thousand rupees"),
    ("€50", "fifty euros"), ("£3.5 million", "three point five million pounds"), ("$2.5M", "two point five million dollars"),
    ("$5-10 million", "five to ten million dollars"), ("$1,250.50", "one thousand two hundred fifty dollars and fifty cents"),
    # grouping
    ("1,000,000", "one million"), ("1,00,000", "one hundred thousand"), ("12,345.67", "twelve thousand three hundred forty-five point six seven"),
    # percentages, negatives, ordinals, multipliers
    ("7.5%", "seven point five percent"), ("-3%", "minus three percent"), ("a loss of -5", "minus five"),
    ("1st, 21st, 22nd", "first, twenty-first, twenty-second"), ("2x", "two times"), ("1.5x", "one point five times"),
    ("3-5 years", "three to five years"), ("a 20-year plan", "twenty-year plan"),
    # traps
    ("5G", "five G"), ("COVID-19", "COVID nineteen"), ("S&P 500", "S and P five hundred"), ("24x7", "twenty-four by seven"),
    ("Q3 results", "Q three results"), ("FY24", "fiscal year twenty twenty-four"), ("Web 3.0", "Web three point zero"),
    ("iPhone 15", "iPhone fifteen"), ("Windows 11", "Windows eleven"), ("3D", "three D"), ("401(k)", "four oh one K"),
    ("2000 people", "two thousand people"), ("1500 employees", "one thousand five hundred employees"),
    ("the CEO and the IPO", "C E O and the I P O"),
]


@pytest.mark.parametrize("src,expected", EN_CASES)
def test_english_numbers(src, expected):
    assert expected in T.normalize(src, "en")


@pytest.mark.parametrize("src", [c[0] for c in EN_CASES])
def test_english_leaves_no_digits_or_money_symbols(src):
    out = T.normalize(src, "en")
    assert not any(ch.isdigit() for ch in out) and not any(ch in out for ch in "$€£₹%")


HI_CASES = [
    ("1993 में", "उन्नीस सौ तिरानवे"), ("2000 में", "दो हज़ार में"), ("2008 में", "दो हज़ार आठ"),
    ("2023 में", "दो हज़ार तेईस"), ("2026 में", "दो हज़ार छब्बीस"), ("1905 में", "उन्नीस सौ पाँच"),
    ("2100 तक", "इक्कीस सौ"),
    ("2023-24 में", "दो हज़ार तेईस से चौबीस"), ("1990-95 के बीच", "उन्नीस सौ नब्बे से पंचानवे"),
    ("1990 के दशक में", "उन्नीस सौ नब्बे के दशक"), ("2000 के दशक", "दो हज़ार के दशक"),
    ("5 अप्रैल 1993 को", "पाँच अप्रैल उन्नीस सौ तिरानवे"),
    ("$1.2 बिलियन", "एक दशमलव दो बिलियन डॉलर"), ("US$200", "दो सौ डॉलर"), ("₹500 करोड़", "पाँच सौ करोड़ रुपये"),
    ("₹1.5 लाख करोड़", "एक दशमलव पाँच लाख करोड़ रुपये"), ("44 अरब डॉलर", "चौवालीस अरब डॉलर"),
    ("Rs 500", "पाँच सौ रुपये"), ("€50", "पचास यूरो"), ("£3.5 मिलियन", "तीन दशमलव पाँच मिलियन पाउंड"),
    ("₹5-10 करोड़", "पाँच से दस करोड़ रुपये"), ("500 रुपये", "पाँच सौ रुपये"),
    ("1,00,000", "एक लाख"), ("1,000,000", "दस लाख"), ("12,345.67", "बारह हज़ार तीन सौ पैंतालीस दशमलव छह सात"),
    ("7.5%", "सात दशमलव पाँच प्रतिशत"), ("-3%", "माइनस तीन प्रतिशत"), ("21वीं सदी", "इक्कीसवीं सदी"),
    ("5वीं", "पाँचवीं"), ("6वीं", "छठी"), ("10वें", "दसवें"), ("१२५० लोग", "एक हज़ार दो सौ पचास लोग"),
    ("5G", "पाँच जी"), ("COVID-19", "कोविड उन्नीस"), ("S&P 500", "एस ऐंड पी पाँच सौ"), ("24x7", "चौबीस बाय सात"),
    ("Q3", "क्यू तीन"), ("FY24", "वित्त वर्ष दो हज़ार चौबीस"), ("iPhone 15", "आईफ़ोन पंद्रह"),
    ("2000 लोग", "दो हज़ार लोग"), ("10 लाख", "दस लाख"),
]


@pytest.mark.parametrize("src,expected", HI_CASES)
def test_hindi_numbers(src, expected):
    assert expected in T.normalize(src, "hi")


@pytest.mark.parametrize("src", [c[0] for c in HI_CASES])
def test_hindi_leaves_no_ascii_digits(src):
    assert not any(ch.isdigit() for ch in T.normalize(src, "hi"))


# ------------------------------------------------------------------ captions keep the written text

def test_speech_uses_words_but_captions_keep_digits(monkeypatch, tmp_path):
    spoken = []

    def fake_safe(self, s):
        spoken.append(s)
        import numpy as np
        return (0.1 * np.sin(np.arange(48000) / 9.0)).astype("float32")

    monkeypatch.setattr(engines.PiperEngine, "_speak_safe", fake_safe)
    monkeypatch.setattr(engines.PiperEngine, "__init__", lambda self, cfg, language, allow_download=True: None)
    eng = engines.PiperEngine.__new__(engines.PiperEngine)
    clip = eng.synthesize(["In 2023 he earned $1.2 billion, up 15%."], "en")[0]
    assert spoken == ["In twenty twenty-three he earned one point two billion dollars, up fifteen percent."]
    assert clip.sentences[0]["text"] == "In 2023 he earned $1.2 billion, up 15%."


def test_srt_cues_keep_digits():
    from wealthdocs.models import AudioClip
    from wealthdocs.video import captions as C, timeline as TL
    from media_fixtures import make_script
    script = make_script("en", n=1)
    script.segments[0].narration = "In 2023 he earned $1.2 billion."
    clip = AudioClip(0, "x.wav", 5.0, "piper", [{"text": "In 2023 he earned $1.2 billion.", "start": 0.1, "end": 4.5}])
    plan = TL.make_plan(make_cfg(), script, [clip])
    assert "In 2023 he earned $1.2 billion." in C.srt_text(C.build_cues(script, [clip], plan)).replace("\n", " ")


# ------------------------------------------------------------------ cache invalidation

def test_cache_key_changes_with_normalizer_version(monkeypatch):
    cfg = make_cfg()
    old = audio.cache_key(cfg, "piper", "en", "In 2023 he won.")
    monkeypatch.setattr(T, "NORMALIZER_VERSION", "n-next")
    assert audio.cache_key(cfg, "piper", "en", "In 2023 he won.") != old
