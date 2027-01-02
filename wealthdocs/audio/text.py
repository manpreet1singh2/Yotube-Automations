"""Text preparation for speech: sentence splitting and number/currency/abbreviation normalisation.

Captions use the ORIGINAL sentences; the speech engine receives the normalised spoken form.
"""
from __future__ import annotations

import re
from typing import List

# --------------------------------------------------------------------------- sentences

_ABBREV = ("Mr", "Mrs", "Ms", "Dr", "Prof", "Sr", "Jr", "St", "Inc", "Corp", "Ltd", "Co", "vs", "etc",
           "No", "Rs", "Fig", "Vol", "Mt", "Gen", "Gov", "Sen", "Rep", "Lt", "Col", "Capt", "approx", "Bros", "Jan", "Feb",
           "Mar", "Apr", "Aug", "Sept", "Oct", "Nov", "Dec")
_DOT = "\u0001"
_SENT_END = re.compile(r"(?<=[.!?\u0964])[\"'\u201d\u2019)\]]*\s+")


def _protect(text: str) -> str:
    text = re.sub(r"(?<=\d)\.(?=\d)", _DOT, text)  # decimals
    text = re.sub(r"\b(e)\.(g)\.", lambda m: "e%sg%s" % (_DOT, _DOT), text)
    text = re.sub(r"\b(i)\.(e)\.", lambda m: "i%se%s" % (_DOT, _DOT), text)
    for a in _ABBREV:
        text = re.sub(r"\b%s\." % a, a + _DOT, text)
    # single capital initials and dotted acronyms: "J. P. Morgan", "U.S.", "e.g."
    text = re.sub(r"\b([A-Z])\.(?=\s?[A-Z]\b|\s[A-Z][a-z])", lambda m: m.group(1) + _DOT, text)
    text = re.sub(r"\b((?:[A-Za-z]\.){1,5}[A-Za-z])\.(?=\s+[a-z0-9,;])", lambda m: m.group(1).replace(".", _DOT) + _DOT, text)
    text = re.sub(r"\b([A-Za-z])\.(?=[A-Za-z]\.)", lambda m: m.group(1) + _DOT, text)
    return text


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200d\u20e3\U000E0000-\U000E007F]")
_CTRL = re.compile("[\x00-\x08\x0b-\x1f\x7f]")


def clean_text(text: str) -> str:
    text = _EMOJI.sub("", text)
    text = _CTRL.sub(" ", text)
    text = re.sub(r"[*_`#]+", "", text)
    text = text.replace("\u200b", "").replace("\u200d", "")
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(text: str) -> List[str]:
    """Split narration into sentences (Latin and Devanagari danda), keeping abbreviations and decimals whole."""
    text = clean_text(text)
    if not text:
        return []
    parts = _SENT_END.split(_protect(text))
    return [p.replace(_DOT, ".").strip() for p in parts if p.strip()]


# --------------------------------------------------------------------------- shared

# Bump whenever the spoken form of any text can change: it is part of the TTS cache key, so stale audio
# (cached on GitHub or on disk) is never reused after a normaliser change.
NORMALIZER_VERSION = "n3"

_NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_YEAR = r"1[1-9]\d\d|20\d\d|21\d\d"
_MONTHS = ("January|February|March|April|May|June|July|August|September|October|November|December|"
           "Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec")
# a four-digit number followed by one of these is a quantity ("2000 people"), not a year
_COUNT_NOUN = (r"(?=\s(?:people|persons|employees|workers|customers|users|shares|units|stores|dollars|rupees|euros|"
               r"pounds|barrels|tons|tonnes|points|members|jobs|cars|years|days|hours|miles|km|kg|"
               r"\u0932\u094b\u0917|\u0915\u0930\u094d\u092e\u091a\u093e\u0930\u0940|\u0930\u0941\u092a\u092f\u0947|\u0921\u0949\u0932\u0930))")
_LETTER_EN = {"A": "A", "B": "B", "C": "C", "D": "D", "E": "E", "F": "F", "G": "G", "H": "H", "I": "I", "J": "J",
              "K": "K", "L": "L", "M": "M", "N": "N", "O": "O", "P": "P", "Q": "Q", "R": "R", "S": "S", "T": "T",
              "U": "U", "V": "V", "W": "W", "X": "X", "Y": "Y", "Z": "Z"}
_LETTER_HI = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                      "\u090f \u092c\u0940 \u0938\u0940 \u0921\u0940 \u0908 \u090f\u092b\u093c \u091c\u0940 \u090f\u091a \u0906\u0908 \u091c\u0947 "
                      "\u0915\u0947 \u090f\u0932 \u090f\u092e \u090f\u0928 \u0913 \u092a\u0940 \u0915\u094d\u092f\u0942 \u0906\u0930 \u090f\u0938 "
                      "\u091f\u0940 \u092f\u0942 \u0935\u0940 \u0921\u092c\u094d\u0932\u094d\u092f\u0942 \u090f\u0915\u094d\u0938 \u0935\u093e\u0908 "
                      "\u091c\u093c\u0947\u0921".split(" ")))
_ACRONYMS_EN = set("CEO CFO COO CTO CIO IPO GDP AI ETF SIP EMI SEC FDA EU UK US USA VC ROI EPS IRA IRS FBI NBA NFL BBC "
                   "CNBC UN IMF RBI SEBI NSE BSE IT HR PR KYC GST UPI AMC LLC LLP DNA MBA PhD PE EV EVs API ATM".split())
_UNITS_EN = {"kg": "kilograms", "km": "kilometres", "cm": "centimetres", "mb": "megabytes", "gb": "gigabytes",
             "tb": "terabytes", "kb": "kilobytes", "mph": "miles per hour", "lbs": "pounds", "lb": "pounds",
             "mw": "megawatts", "gw": "gigawatts", "kw": "kilowatts", "ghz": "gigahertz", "mhz": "megahertz"}
_BRANDS_HI = {
    "iphone": "\u0906\u0908\u092b\u093c\u094b\u0928", "apple": "\u0910\u092a\u0932", "google": "\u0917\u0942\u0917\u0932",
    "amazon": "\u0905\u092e\u0947\u091c\u093c\u0928", "microsoft": "\u092e\u093e\u0907\u0915\u094d\u0930\u094b\u0938\u0949\u092b\u093c\u094d\u091f",
    "tesla": "\u091f\u0947\u0938\u094d\u0932\u093e", "facebook": "\u092b\u093c\u0947\u0938\u092c\u0941\u0915",
    "meta": "\u092e\u0947\u091f\u093e", "netflix": "\u0928\u0947\u091f\u092b\u093c\u094d\u0932\u093f\u0915\u094d\u0938",
    "walmart": "\u0935\u0949\u0932\u092e\u093e\u0930\u094d\u091f", "nvidia": "\u090f\u0928\u0935\u0940\u0921\u093f\u092f\u093e",
    "openai": "\u0913\u092a\u0928\u090f\u0906\u0908", "youtube": "\u092f\u0942\u091f\u094d\u092f\u0942\u092c",
    "instagram": "\u0907\u0902\u0938\u094d\u091f\u093e\u0917\u094d\u0930\u093e\u092e", "whatsapp": "\u0935\u094d\u0939\u093e\u091f\u094d\u0938\u0910\u092a",
    "twitter": "\u091f\u094d\u0935\u093f\u091f\u0930", "uber": "\u0909\u092c\u0930", "bitcoin": "\u092c\u093f\u091f\u0915\u0949\u0907\u0928",
    "nasdaq": "\u0928\u0948\u0938\u094d\u0921\u0948\u0915", "nyse": "\u090f\u0928\u0935\u093e\u0908\u090f\u0938\u0908",
    "web": "\u0935\u0947\u092c", "covid": "\u0915\u094b\u0935\u093f\u0921", "wikipedia": "\u0935\u093f\u0915\u093f\u092a\u0940\u0921\u093f\u092f\u093e",
    "linkedin": "\u0932\u093f\u0902\u0915\u094d\u0921\u0907\u0928", "spacex": "\u0938\u094d\u092a\u0947\u0938\u090f\u0915\u094d\u0938",
    "paypal": "\u092a\u0947\u092a\u093e\u0932", "samsung": "\u0938\u0948\u092e\u0938\u0902\u0917", "toyota": "\u091f\u094b\u092f\u094b\u091f\u093e",
    "ford": "\u092b\u093c\u094b\u0930\u094d\u0921", "intel": "\u0907\u0902\u091f\u0947\u0932", "oracle": "\u0911\u0930\u0947\u0915\u0932",
    "adobe": "\u090f\u0921\u094b\u092c\u0940", "berkshire": "\u092c\u0930\u094d\u0915\u0936\u093e\u092f\u0930",
    "hathaway": "\u0939\u0948\u0925\u0935\u0947", "sensex": "\u0938\u0947\u0902\u0938\u0947\u0915\u094d\u0938", "nifty": "\u0928\u093f\u092b\u094d\u091f\u0940",
}


def _en_int(n: int) -> str:
    from num2words import num2words
    return num2words(n, lang="en").replace(" and ", " ").replace(",", "")


def _en_number(token: str) -> str:
    token = token.replace(",", "")
    if "." in token:
        whole, frac = token.split(".", 1)
        digits = " ".join(_en_int(int(d)) if d != "0" else "zero" for d in frac)
        return "%s point %s" % (_en_int(int(whole or "0")), digits)
    return _en_int(int(token))


def _en_year(n: int) -> str:
    from num2words import num2words
    return num2words(n, lang="en", to="year").replace(",", "").replace(" and ", " ")


def _ordinal_en(n: int) -> str:
    from num2words import num2words
    return num2words(n, lang="en", to="ordinal").replace(" and ", " ").replace(",", "")


def _en_decade(s: str) -> str:
    yr = _en_year(int(s))
    return yr[:-1] + "ies" if yr.endswith("y") else yr + "s"


def _en_yy(yy: str) -> str:
    n = int(yy)
    return ("oh " + _en_int(n)) if n < 10 else _en_int(n)


_CUR_EN = {"$": ("dollar", "dollars", "cent", "cents"), "\u20ac": ("euro", "euros", "cent", "cents"),
           "\u00a3": ("pound", "pounds", "penny", "pence"), "\u20b9": ("rupee", "rupees", "paisa", "paise"),
           "\u00a5": ("yen", "yen", "sen", "sen")}
_SCALE_EN = {"k": "thousand", "thousand": "thousand", "m": "million", "mn": "million", "million": "million",
             "b": "billion", "bn": "billion", "billion": "billion", "t": "trillion", "tn": "trillion",
             "trillion": "trillion", "lakh": "lakh", "lakhs": "lakh", "crore": "crore", "crores": "crore"}
_ABBR_EN = [
    (r"\bMr\.", "Mister"), (r"\bMrs\.", "Missus"), (r"\bMs\.", "Miz"), (r"\bDr\.", "Doctor"),
    (r"\bProf\.", "Professor"), (r"\bSt\.", "Saint"), (r"\bJr\.", "Junior"), (r"\bSr\.", "Senior"),
    (r"\bInc\.", "Incorporated"), (r"\bCorp\.", "Corporation"), (r"\bLtd\.", "Limited"),
    (r"\bCo\.", "Company"), (r"\bBros\.", "Brothers"), (r"\bvs\.?(?=\s)", "versus"), (r"\betc\.", "et cetera"),
    (r"\be\.g\.", "for example"), (r"\bi\.e\.", "that is"), (r"\bU\.S\.A\.?", "U S A"), (r"\bU\.S\.", "U S"),
    (r"\bU\.K\.", "U K"), (r"\bGen\.", "General"), (r"\bGov\.", "Governor"),
    (r"\bSen\.", "Senator"), (r"\bMt\.", "Mount"), (r"\bapprox\.", "approximately"), (r"\bNo\.\s?(?=\d)", "number "),
]
_SCALES = r"(?:thousand|million|billion|trillion|lakh|lakhs|crore|crores|bn|mn|tn|[kKmMbBtT])\b"


def _en_money(sym: str, num: str, scale: str) -> str:
    one, many, cent1, cent_n = _CUR_EN[sym]
    scale_word = _SCALE_EN.get(scale.lower(), "") if scale else ""
    clean = num.replace(",", "")
    if scale_word:
        return "%s %s %s" % (_en_number(clean), scale_word, many)
    if "." in clean:
        whole, frac = clean.split(".", 1)
        frac = (frac + "00")[:2]
        w, f = int(whole or "0"), int(frac)
        out = "%s %s" % (_en_int(w), one if w == 1 else many)
        if f:
            out += " and %s %s" % (_en_int(f), cent1 if f == 1 else cent_n)
        return out
    n = int(clean)
    return "%s %s" % (_en_int(n), one if n == 1 else many)


def normalize_en(text: str) -> str:
    t = clean_text(text)
    t = t.replace("\u2014", ", ").replace("\u2019", "'")
    t = re.sub(r"(?<=\d)\s?[\u2013\u2212]\s?(?=\d)", "-", t).replace("\u2013", ", ")
    for pat, rep in _ABBR_EN:
        t = re.sub(pat, rep, t)
    # currency prefixes and names: US$200, A$5, Rs. 500, INR 500, USD 200
    t = re.sub(r"\b(?:US|A|C|NZ|HK|S)\$", "$", t)
    t = re.sub(r"\b(?:Rs\.?|INR)\s?(?=\d)", "\u20b9", t)
    t = re.sub(r"\bUSD\s?(?=\d)", "$", t)
    t = re.sub(r"\bEUR\s?(?=\d)", "\u20ac", t)
    t = re.sub(r"\bGBP\s?(?=\d)", "\u00a3", t)
    t = re.sub(r"\bFY\s?'?(\d{2})\b", lambda m: "fiscal year " + _en_year(2000 + int(m.group(1))), t)
    # negatives
    t = re.sub(r"(?:(?<=\s)|(?<=^)|(?<=\())[-\u2212](?=[\d$\u20b9\u20ac\u00a3])", "minus ", t)
    # times and dates
    t = re.sub(r"\b(\d{1,2}):(\d{2})\s?([ap])\.?m\.?", lambda m: "%s%s %s m" % (
        _en_int(int(m.group(1))), "" if m.group(2) == "00" else (" oh " + _en_int(int(m.group(2))) if m.group(2)[0] == "0"
                                                               else " " + _en_int(int(m.group(2)))), m.group(3)), t, flags=re.I)
    t = re.sub(r"\b(\d{1,2})\s?([ap])\.m\.?", lambda m: "%s %s m" % (_en_int(int(m.group(1))), m.group(2)), t, flags=re.I)
    t = re.sub(r"\b(%s)\.?\s(\d{1,2})(?:st|nd|rd|th)?\b(?!\s?(?:%%|percent|million|billion|thousand))" % _MONTHS,
               lambda m: "%s %s" % (m.group(1), _ordinal_en(int(m.group(2)))) if 1 <= int(m.group(2)) <= 31 else m.group(0), t)
    t = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)?\s(%s)\b" % _MONTHS,
               lambda m: "the %s of %s" % (_ordinal_en(int(m.group(1))), m.group(2)) if 1 <= int(m.group(1)) <= 31 else m.group(0), t)
    # year ranges, then currency ranges
    t = re.sub(r"\b(%s)\s?-\s?(\d{2})\b(?!\d)" % _YEAR, lambda m: "%s to %s" % (_en_year(int(m.group(1))), _en_yy(m.group(2))), t)
    t = re.sub(r"\b(%s)\s?-\s?(%s)\b" % (_YEAR, _YEAR), lambda m: "%s to %s" % (_en_year(int(m.group(1))), _en_year(int(m.group(2)))), t)
    sym = "".join(re.escape(x) for x in _CUR_EN)
    t = re.sub(r"(?<=\d)\s?-\s?(?=[%s]\d)" % sym, " to ", t)
    t = re.sub(r"([%s])\s?(%s)\s?(?:-|to)\s?[%s]?\s?(%s)\s?(%s)" % (sym, _NUM, sym, _NUM, _SCALES),
               lambda m: "%s to %s" % (_en_number(m.group(2)), _en_money(m.group(1), m.group(3), m.group(4).strip())), t)
    t = re.sub(r"([%s])\s?(%s)(\s?%s)?" % (sym, _NUM, _SCALES),
               lambda m: _en_money(m.group(1), m.group(2), (m.group(3) or "").strip()), t)
    t = re.sub(r"\b(%s)\s(thousand|million|billion|trillion|lakh|crore)\b" % _NUM,
               lambda m: "%s %s" % (_en_number(m.group(1)), m.group(2)), t)
    # number ranges and compounds
    t = re.sub(r"(?<=\d)\s?-\s?(?=\d)", " to ", t)
    t = re.sub(r"\b(\d+)x(\d+)\b", lambda m: "%s by %s" % (_en_int(int(m.group(1))), _en_int(int(m.group(2)))), t)
    t = re.sub(r"\b(%s)x\b" % _NUM, lambda m: "%s times" % _en_number(m.group(1)), t)
    t = re.sub(r"(%s)\s?%%" % _NUM, lambda m: "%s percent" % _en_number(m.group(1)), t)
    t = re.sub(r"\b401\(k\)", "four oh one K", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)(%s)\b" % "|".join(_UNITS_EN), lambda m: "%s %s" % (_en_number(m.group(1)), _UNITS_EN[m.group(2).lower()]), t, flags=re.I)
    t = re.sub(r"\b(\d+)([A-Z])\b", lambda m: "%s %s" % (_en_int(int(m.group(1))), m.group(2)), t)       # 5G, 3D
    t = re.sub(r"\b([A-Z]{1,2})(\d{1,3})\b", lambda m: "%s %s" % (m.group(1), _en_int(int(m.group(2)))), t)  # Q3, G7
    t = re.sub(r"(?<=[A-Za-z])-(?=\d)", " ", t)                                                           # COVID-19
    t = re.sub(r"(?<=\d)-(?=[A-Z]\b)", " ", t)                                                            # 10-K
    t = re.sub(r"\b(\d{4})(?:'s|s)\b", lambda m: _en_decade(m.group(1)) if int(m.group(1)) % 10 == 0 and 1100 <= int(m.group(1)) <= 2090 else m.group(0), t)
    t = re.sub(r"\b(\d{1,3})(st|nd|rd|th)\b", lambda m: _ordinal_en(int(m.group(1))), t)
    t = re.sub(r"\b(%s)\b%s(?![,.]\d)" % (_YEAR, _COUNT_NOUN.replace("(?=", "(?!")), lambda m: _en_year(int(m.group(1))), t)
    t = re.sub(r"\b(%s)\b" % _NUM, lambda m: _en_number(m.group(1)), t)
    t = re.sub(r"\b(%s)\b" % "|".join(sorted(_ACRONYMS_EN, key=len, reverse=True)),
               lambda m: " ".join(m.group(1)) if m.group(1) != "PhD" else "P H D", t)
    t = t.replace("&", " and ").replace("+", " plus ")
    t = re.sub(r"(?<=\w)/(?=\w)", " per " if False else " ", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------------------------- Hindi

_HI_UNITS = (
    "\u0936\u0942\u0928\u094d\u092f \u090f\u0915 \u0926\u094b \u0924\u0940\u0928 \u091a\u093e\u0930 \u092a\u093e\u0901\u091a \u091b\u0939 \u0938\u093e\u0924 \u0906\u0920 \u0928\u094c \u0926\u0938 "
    "\u0917\u094d\u092f\u093e\u0930\u0939 \u092c\u093e\u0930\u0939 \u0924\u0947\u0930\u0939 \u091a\u094c\u0926\u0939 \u092a\u0902\u0926\u094d\u0930\u0939 \u0938\u094b\u0932\u0939 \u0938\u0924\u094d\u0930\u0939 \u0905\u0920\u093e\u0930\u0939 \u0909\u0928\u094d\u0928\u0940\u0938 \u092c\u0940\u0938 "
    "\u0907\u0915\u094d\u0915\u0940\u0938 \u092c\u093e\u0908\u0938 \u0924\u0947\u0908\u0938 \u091a\u094c\u092c\u0940\u0938 \u092a\u091a\u094d\u091a\u0940\u0938 \u091b\u092c\u094d\u092c\u0940\u0938 \u0938\u0924\u094d\u0924\u093e\u0908\u0938 \u0905\u091f\u094d\u0920\u093e\u0908\u0938 \u0909\u0928\u0924\u0940\u0938 \u0924\u0940\u0938 "
    "\u0907\u0915\u0924\u0940\u0938 \u092c\u0924\u094d\u0924\u0940\u0938 \u0924\u0948\u0902\u0924\u0940\u0938 \u091a\u094c\u0902\u0924\u0940\u0938 \u092a\u0948\u0902\u0924\u0940\u0938 \u091b\u0924\u094d\u0924\u0940\u0938 \u0938\u0948\u0902\u0924\u0940\u0938 \u0905\u0921\u093c\u0924\u0940\u0938 \u0909\u0928\u0924\u093e\u0932\u0940\u0938 \u091a\u093e\u0932\u0940\u0938 "
    "\u0907\u0915\u0924\u093e\u0932\u0940\u0938 \u092c\u092f\u093e\u0932\u0940\u0938 \u0924\u0948\u0902\u0924\u093e\u0932\u0940\u0938 \u091a\u094c\u0935\u093e\u0932\u0940\u0938 \u092a\u0948\u0902\u0924\u093e\u0932\u0940\u0938 \u091b\u093f\u092f\u093e\u0932\u0940\u0938 \u0938\u0948\u0902\u0924\u093e\u0932\u0940\u0938 \u0905\u0921\u093c\u0924\u093e\u0932\u0940\u0938 \u0909\u0928\u091a\u093e\u0938 \u092a\u091a\u093e\u0938 "
    "\u0907\u0915\u094d\u092f\u093e\u0935\u0928 \u092c\u093e\u0935\u0928 \u0924\u093f\u0930\u092a\u0928 \u091a\u094c\u0935\u0928 \u092a\u091a\u092a\u0928 \u091b\u092a\u094d\u092a\u0928 \u0938\u0924\u094d\u0924\u093e\u0935\u0928 \u0905\u091f\u094d\u0920\u093e\u0935\u0928 \u0909\u0928\u0938\u0920 \u0938\u093e\u0920 "
    "\u0907\u0915\u0938\u0920 \u092c\u093e\u0938\u0920 \u0924\u093f\u0930\u0938\u0920 \u091a\u094c\u0902\u0938\u0920 \u092a\u0948\u0902\u0938\u0920 \u091b\u093f\u092f\u093e\u0938\u0920 \u0938\u0921\u093c\u0938\u0920 \u0905\u0921\u093c\u0938\u0920 \u0909\u0928\u0939\u0924\u094d\u0924\u0930 \u0938\u0924\u094d\u0924\u0930 "
    "\u0907\u0915\u0939\u0924\u094d\u0924\u0930 \u092c\u0939\u0924\u094d\u0924\u0930 \u0924\u093f\u0939\u0924\u094d\u0924\u0930 \u091a\u094c\u0939\u0924\u094d\u0924\u0930 \u092a\u091a\u0939\u0924\u094d\u0924\u0930 \u091b\u093f\u0939\u0924\u094d\u0924\u0930 \u0938\u0924\u0939\u0924\u094d\u0924\u0930 \u0905\u0920\u0939\u0924\u094d\u0924\u0930 \u0909\u0928\u094d\u092f\u093e\u0938\u0940 \u0905\u0938\u094d\u0938\u0940 "
    "\u0907\u0915\u094d\u092f\u093e\u0938\u0940 \u092c\u092f\u093e\u0938\u0940 \u0924\u093f\u0930\u093e\u0938\u0940 \u091a\u094c\u0930\u093e\u0938\u0940 \u092a\u091a\u093e\u0938\u0940 \u091b\u093f\u092f\u093e\u0938\u0940 \u0938\u0924\u094d\u0924\u093e\u0938\u0940 \u0905\u091f\u094d\u0920\u093e\u0938\u0940 \u0928\u0935\u093e\u0938\u0940 \u0928\u092c\u094d\u092c\u0947 "
    "\u0907\u0915\u094d\u092f\u093e\u0928\u0935\u0947 \u092c\u093e\u0928\u0935\u0947 \u0924\u093f\u0930\u093e\u0928\u0935\u0947 \u091a\u094c\u0930\u093e\u0928\u0935\u0947 \u092a\u0902\u091a\u093e\u0928\u0935\u0947 \u091b\u093f\u092f\u093e\u0928\u0935\u0947 \u0938\u0924\u094d\u0924\u093e\u0928\u0935\u0947 \u0905\u091f\u094d\u0920\u093e\u0928\u0935\u0947 \u0928\u093f\u0928\u094d\u092f\u093e\u0928\u0935\u0947"
).split()
assert len(_HI_UNITS) == 100
_HI_BIG = [(10 ** 11, "\u0916\u0930\u092c"), (10 ** 9, "\u0905\u0930\u092c"), (10 ** 7, "\u0915\u0930\u094b\u0921\u093c"),
           (10 ** 5, "\u0932\u093e\u0916"), (10 ** 3, "\u0939\u091c\u093c\u093e\u0930")]
_HI_SCALE = {"thousand": 10 ** 3, "\u0939\u091c\u093c\u093e\u0930": 10 ** 3, "\u0939\u091c\u093e\u0930": 10 ** 3, "lakh": 10 ** 5,
             "\u0932\u093e\u0916": 10 ** 5, "crore": 10 ** 7, "\u0915\u0930\u094b\u0921\u093c": 10 ** 7, "\u0915\u0930\u094b\u0921": 10 ** 7,
             "\u0905\u0930\u092c": 10 ** 9, "\u0916\u0930\u092c": 10 ** 11}
_HI_WORD_SCALE = {"million": "\u092e\u093f\u0932\u093f\u092f\u0928", "billion": "\u092c\u093f\u0932\u093f\u092f\u0928", "trillion": "\u091f\u094d\u0930\u093f\u0932\u093f\u092f\u0928"}
_HI_DEV_WORD_SCALE = ["\u092e\u093f\u0932\u093f\u092f\u0928", "\u092c\u093f\u0932\u093f\u092f\u0928", "\u091f\u094d\u0930\u093f\u0932\u093f\u092f\u0928"]
_HI_DIGITS = str.maketrans("\u0966\u0967\u0968\u0969\u096a\u096b\u096c\u096d\u096e\u096f", "0123456789")
_HI_CUR = {"$": "\u0921\u0949\u0932\u0930", "\u20b9": "\u0930\u0941\u092a\u092f\u0947", "\u20ac": "\u092f\u0942\u0930\u094b", "\u00a3": "\u092a\u093e\u0909\u0902\u0921", "\u00a5": "\u092f\u0947\u0928"}
_HI_ONE = "|".join(sorted(list(_HI_SCALE) + list(_HI_WORD_SCALE) + _HI_DEV_WORD_SCALE + ["bn", "mn", "tn"], key=len, reverse=True))
_HI_SCALE_WORDS = "(?:%s)(?:\\s(?:%s))*" % (_HI_ONE, _HI_ONE)
_HI_ABBR = [(r"\bडॉ\.", "डॉक्टर"), (r"\bvs\.?(?=\s)", "बनाम"), (r"\bU\.S\.", "यू एस"), (r"\bU\.K\.", "यू के")]
_HI_ORD_IRREG = {1: "\u092a\u0939\u0932", 2: "\u0926\u0942\u0938\u0930", 3: "\u0924\u0940\u0938\u0930", 4: "\u091a\u094c\u0925", 6: "\u091b\u0920"}


def hindi_int(n: int) -> str:
    if n < 100:
        return _HI_UNITS[n]
    if n < 1000:
        h, r = divmod(n, 100)
        return _HI_UNITS[h] + " \u0938\u094c" + (" " + _HI_UNITS[r] if r else "")
    for size, word in _HI_BIG:
        if n >= size:
            q, r = divmod(n, size)
            return hindi_int(q) + " " + word + (" " + hindi_int(r) if r else "")
    return str(n)


def _hi_year(n: int) -> str:
    if 1100 <= n <= 1999 or 2100 <= n <= 2999:
        h, r = divmod(n, 100)
        return _HI_UNITS[h] + " \u0938\u094c" + (" " + _HI_UNITS[r] if r else "")
    return hindi_int(n)


def _hi_number(token: str) -> str:
    token = token.replace(",", "")
    if "." in token:
        whole, frac = token.split(".", 1)
        return "%s \u0926\u0936\u092e\u0932\u0935 %s" % (hindi_int(int(whole or "0")), " ".join(_HI_UNITS[int(d)] for d in frac))
    return hindi_int(int(token))


def _hi_ordinal(n: int, suffix: str) -> str:
    end = "\u0940" if suffix in ("\u0935\u0940\u0902", "\u0935\u0940") else ("\u0947" if suffix == "\u0935\u0947\u0902" else "\u093e")
    if n in _HI_ORD_IRREG:
        return _HI_ORD_IRREG[n] + end
    suf = {"\u0935\u0940\u0902": "\u0935\u0940\u0902", "\u0935\u0940": "\u0935\u0940", "\u0935\u0947\u0902": "\u0935\u0947\u0902"}.get(suffix, "\u0935\u093e\u0901")
    return hindi_int(n) + suf


def _hi_letters(word: str) -> str:
    return " ".join(_LETTER_HI.get(c, c) for c in word)


class _M:
    """Minimal match-like object so `money` can format a (currency, number, scale) triple."""

    def __init__(self, *groups):
        self._g = (None,) + groups

    def group(self, i):
        return self._g[i]


def normalize_hi(text: str) -> str:
    t = clean_text(text).translate(_HI_DIGITS)
    t = t.replace("\u2014", ", ").replace("\u2019", "'")
    t = re.sub(r"(?<=\d)\s?[\u2013\u2212]\s?(?=\d)", "-", t).replace("\u2013", ", ")
    for pat, rep in _HI_ABBR:
        t = re.sub(pat, rep, t)
    t = re.sub(r"\b(?:US|A|C|NZ|HK|S)\$", "$", t)
    t = re.sub(r"\b(?:Rs\.?|INR)\s?(?=\d)", "\u20b9", t)
    t = re.sub(r"\bUSD\s?(?=\d)", "$", t)
    t = re.sub(r"\bFY\s?'?(\d{2})\b", lambda m: "\u0935\u093f\u0924\u094d\u0924 \u0935\u0930\u094d\u0937 " + _hi_year(2000 + int(m.group(1))), t)
    t = re.sub(r"(?:(?<=\s)|(?<=^)|(?<=\())[-\u2212](?=[\d$\u20b9\u20ac\u00a3])", "\u092e\u093e\u0907\u0928\u0938 ", t)
    # year ranges, number ranges
    t = re.sub(r"\b(%s)\s?-\s?(\d{2})\b(?!\d)" % _YEAR, lambda m: "%s \u0938\u0947 %s" % (_hi_year(int(m.group(1))), hindi_int(int(m.group(2)))), t)
    t = re.sub(r"\b(%s)\s?-\s?(%s)\b" % (_YEAR, _YEAR), lambda m: "%s \u0938\u0947 %s" % (_hi_year(int(m.group(1))), _hi_year(int(m.group(2)))), t)
    sym = "".join(re.escape(x) for x in _HI_CUR)
    t = re.sub(r"(?<=\d)\s?-\s?(?=[%s]\d)" % sym, " \u0938\u0947 ", t)

    def money(m):
        cur, num, scale = m.group(1), m.group(2), (m.group(3) or "").strip()
        words = _hi_number(num)
        for w in scale.split():
            w = {"bn": "billion", "mn": "million", "tn": "trillion"}.get(w.lower(), w.lower())
            words += " " + _HI_WORD_SCALE.get(w, w)
        return "%s %s" % (words, _HI_CUR[cur])

    t = re.sub(r"([%s])\s?(%s)\s?(?:-|\u0938\u0947|to)\s?[%s]?\s?(%s)\s?(%s)" % (sym, _NUM, sym, _NUM, _HI_SCALE_WORDS),
               lambda m: "%s \u0938\u0947 %s" % (_hi_number(m.group(2)), money(_M(m.group(1), m.group(3), m.group(4)))), t)
    t = re.sub(r"([%s])\s?(%s)(?:\s?(%s))?" % (sym, _NUM, _HI_SCALE_WORDS), money, t)
    t = re.sub(r"(%s)\s?(%s)\s?(\u20b9|\u0930\u0941\u092a\u092f\u0947|\u0930\u0941\u092a\u090f|\u0921\u0949\u0932\u0930)" % (_NUM, _HI_SCALE_WORDS),
               lambda m: "%s %s %s" % (_hi_number(m.group(1)), m.group(2), m.group(3)), t)
    t = re.sub(r"(?<=\d)\s?-\s?(?=\d)", " \u0938\u0947 ", t)
    t = re.sub(r"\b(\d+)x(\d+)\b", lambda m: "%s \u092c\u093e\u092f %s" % (hindi_int(int(m.group(1))), hindi_int(int(m.group(2)))), t)
    t = re.sub(r"\b(%s)x\b" % _NUM, lambda m: "%s \u0917\u0941\u0928\u093e" % _hi_number(m.group(1)), t)
    t = re.sub(r"(%s)\s?%%" % _NUM, lambda m: "%s \u092a\u094d\u0930\u0924\u093f\u0936\u0924" % _hi_number(m.group(1)), t)
    t = re.sub(r"(%s)\s?(?=(?:%s)(?!\w))" % (_NUM, _HI_SCALE_WORDS), lambda m: _hi_number(m.group(1)) + " ", t)
    t = re.sub(r"\b(\d{1,3})(\u0935\u0940\u0902|\u0935\u093e\u0901|\u0935\u093e\u0902|\u0935\u0947\u0902|\u0935\u093e|\u0935\u0940)", lambda m: _hi_ordinal(int(m.group(1)), m.group(2).replace("\u0935\u093e\u0902", "\u0935\u093e\u0901")), t)
    t = re.sub(r"\b(\d{4})(?:'s|s)\b", lambda m: _hi_year(int(m.group(1))) + " \u0915\u0947 \u0926\u0936\u0915" if int(m.group(1)) % 10 == 0 and 1100 <= int(m.group(1)) <= 2090 else m.group(0), t)
    t = re.sub(r"\b(\d+)([A-Z])\b", lambda m: "%s %s" % (hindi_int(int(m.group(1))), _hi_letters(m.group(2))), t)
    t = re.sub(r"\b([A-Z]{1,2})(\d{1,3})\b", lambda m: "%s %s" % (_hi_letters(m.group(1)), hindi_int(int(m.group(2)))), t)
    t = re.sub(r"(?<=[A-Za-z])-(?=\d)", " ", t)
    t = re.sub(r"(?<=\d)-(?=[A-Z]\b)", " ", t)
    t = re.sub(r"\b(%s)\b%s(?![,.]\d)" % (_YEAR, _COUNT_NOUN.replace("(?=", "(?!")),
               lambda m: _hi_year(int(m.group(1))) if int(m.group(1)) != 2000 else "\u0926\u094b \u0939\u091c\u093c\u093e\u0930", t)
    t = re.sub(r"\b(%s)\b" % _NUM, lambda m: _hi_number(m.group(1)), t)
    # Latin words: known brands, then ALL-CAPS acronyms letter by letter
    t = re.sub(r"\b[A-Za-z]{2,}\b", lambda m: _BRANDS_HI.get(m.group(0).lower()) or (
        _hi_letters(m.group(0)) if m.group(0).isupper() and len(m.group(0)) <= 5 else m.group(0)), t)
    t = re.sub(r"(?<![A-Za-z])[A-Z](?![A-Za-z])", lambda m: _LETTER_HI[m.group(0)], t)
    t = t.replace("&", " \u0910\u0902\u0921 ").replace("+", " \u092a\u094d\u0932\u0938 ")
    t = t.replace("\u20b9", " \u0930\u0941\u092a\u092f\u0947 ")
    t = re.sub(r"\s+([,.;:!?\u0964])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def normalize(text: str, language: str) -> str:
    """Spoken form of `text` for the given language ("en" or "hi")."""
    return normalize_hi(text) if language == "hi" else normalize_en(text)
