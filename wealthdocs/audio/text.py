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


# --------------------------------------------------------------------------- English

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
    (r"\bU\.K\.", "U K"), (r"\bRs\.?\s?(?=\d)", "rupees "), (r"\bGen\.", "General"), (r"\bGov\.", "Governor"),
    (r"\bSen\.", "Senator"), (r"\bMt\.", "Mount"), (r"\bapprox\.", "approximately"), (r"\bNo\.\s?(?=\d)", "number "),
    (r"\bFY(\d{2})\b", r"fiscal year twenty \1"),
]
_ORD_RE = re.compile(r"\b(\d{1,3})(st|nd|rd|th)\b")
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"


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
    t = t.replace("\u2014", ", ").replace("\u2013", " to " if re.search(r"\d\u2013\d", t) else ", ")
    t = re.sub(r"(?<=\d)\s?-\s?(?=\d{4}\b)", " to ", t)  # 2010-2015
    for pat, rep in _ABBR_EN:
        t = re.sub(pat, rep, t)
    sym = "".join(re.escape(s) for s in _CUR_EN)
    scale = r"(?:\s?(?:thousand|million|billion|trillion|lakh|lakhs|crore|crores|bn|mn|tn|[kKmMbBtT])\b)?"
    t = re.sub(r"([%s])\s?(%s)(%s)" % (sym, _NUM, scale),
               lambda m: _en_money(m.group(1), m.group(2), (m.group(3) or "").strip()), t)
    # "1.2 billion" without a currency, and "5x"
    t = re.sub(r"\b(%s)\s(thousand|million|billion|trillion|lakh|crore)\b" % _NUM,
               lambda m: "%s %s" % (_en_number(m.group(1)), m.group(2)), t)
    t = re.sub(r"\b(\d+)x\b", lambda m: "%s times" % _en_int(int(m.group(1))), t)
    t = re.sub(r"(%s)\s?%%" % _NUM, lambda m: "%s percent" % _en_number(m.group(1)), t)
    t = re.sub(r"\b(1[0-9]|20)(\d0)s\b", lambda m: _en_decade(m.group(1) + m.group(2)), t)
    t = _ORD_RE.sub(lambda m: _ordinal_en(int(m.group(1))), t)
    t = re.sub(r"\b(1[1-9]\d\d|20\d\d)\b(?![,.]\d)", lambda m: _en_year(int(m.group(1))), t)
    t = re.sub(r"\b(%s)\b" % _NUM, lambda m: _en_number(m.group(1)), t)
    t = t.replace("&", " and ").replace("+", " plus ").replace("/", " per " if re.search(r"\w/\w", t) else " ")
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def _en_decade(s: str) -> str:
    yr = _en_year(int(s))  # e.g. "nineteen ninety"
    if yr.endswith("y"):
        return yr[:-1] + "ies"
    return yr + "s"


def _ordinal_en(n: int) -> str:
    from num2words import num2words
    return num2words(n, lang="en", to="ordinal").replace(" and ", " ").replace(",", "")


# --------------------------------------------------------------------------- Hindi

_HI_UNITS = (
    "शून्य एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस "
    "इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस "
    "इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस चालीस "
    "इकतालीस बयालीस तैंतालीस चौंतालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास पचास "
    "इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ "
    "इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर "
    "इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उनासी अस्सी "
    "इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे "
    "इक्यानवे बानवे तिरानवे चौरानवे पंचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे"
).split()
assert len(_HI_UNITS) == 100
_HI_BIG = [(10 ** 11, "खरब"), (10 ** 9, "अरब"), (10 ** 7, "करोड़"), (10 ** 5, "लाख"), (10 ** 3, "हज़ार")]
_HI_SCALE = {"thousand": 10 ** 3, "हज़ार": 10 ** 3, "हजार": 10 ** 3, "lakh": 10 ** 5, "लाख": 10 ** 5,
             "crore": 10 ** 7, "करोड़": 10 ** 7, "करोड": 10 ** 7, "अरब": 10 ** 9, "खरब": 10 ** 11}
_HI_WORD_SCALE = {"million": "मिलियन", "billion": "बिलियन", "trillion": "ट्रिलियन"}
_HI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def hindi_int(n: int) -> str:
    if n < 100:
        return _HI_UNITS[n]
    if n < 1000:
        h, r = divmod(n, 100)
        return _HI_UNITS[h] + " सौ" + (" " + _HI_UNITS[r] if r else "")
    for size, word in _HI_BIG:
        if n >= size:
            q, r = divmod(n, size)
            return hindi_int(q) + " " + word + (" " + hindi_int(r) if r else "")
    return str(n)


def _hi_year(n: int) -> str:
    if 1100 <= n <= 1999 or 2100 <= n <= 2999:
        h, r = divmod(n, 100)
        return _HI_UNITS[h] + " सौ" + (" " + _HI_UNITS[r] if r else "")
    return hindi_int(n)


def _hi_number(token: str) -> str:
    token = token.replace(",", "")
    if "." in token:
        whole, frac = token.split(".", 1)
        return "%s दशमलव %s" % (hindi_int(int(whole or "0")), " ".join(_HI_UNITS[int(d)] for d in frac))
    return hindi_int(int(token))


_HI_CUR = {"$": "डॉलर", "\u20b9": "रुपये", "\u20ac": "यूरो", "\u00a3": "पाउंड", "\u00a5": "येन"}
_HI_DEV_WORD_SCALE = ["मिलियन", "बिलियन", "ट्रिलियन"]
_HI_ONE = "|".join(sorted(list(_HI_SCALE) + list(_HI_WORD_SCALE) + _HI_DEV_WORD_SCALE + ["bn", "mn", "tn"],
                          key=len, reverse=True))
_HI_SCALE_WORDS = "(?:%s)(?:\\s(?:%s))*" % (_HI_ONE, _HI_ONE)
_HI_ABBR = [(r"\bRs\.?\s?(?=\d)", "₹"), (r"\bडॉ\.", "डॉक्टर"), (r"\bश्री\.", "श्री"), (r"\bU\.S\.", "यू एस"),
            (r"\bvs\.?(?=\s)", "बनाम"), (r"\bCEO\b", "सी ई ओ"), (r"\bIPO\b", "आई पी ओ"), (r"\bAI\b", "ए आई"),
            (r"\bGDP\b", "जी डी पी"), (r"\bUSA\b", "यू एस ए"), (r"\bUK\b", "यू के")]


def normalize_hi(text: str) -> str:
    t = clean_text(text).translate(_HI_DIGITS)
    t = t.replace("\u2014", ", ").replace("\u2013", " से " if re.search(r"\d\u2013\d", t) else ", ")
    t = re.sub(r"(?<=\d)\s?-\s?(?=\d{4}\b)", " से ", t)
    for pat, rep in _HI_ABBR:
        t = re.sub(pat, rep, t)
    sym = "".join(re.escape(s) for s in _HI_CUR)

    def money(m):
        cur, num, scale = m.group(1), m.group(2), (m.group(3) or "").strip()
        words = _hi_number(num)
        if scale:
            for w in scale.split():
                w = {"bn": "billion", "mn": "million", "tn": "trillion"}.get(w.lower(), w.lower())
                words += " " + _HI_WORD_SCALE.get(w, w)
        return "%s %s" % (words, _HI_CUR[cur])

    t = re.sub(r"([%s])\s?(%s)(?:\s?(%s))?" % (sym, _NUM, _HI_SCALE_WORDS), money, t)
    t = re.sub(r"(%s)\s?(%s)\s?(₹|रुपये|रुपए|डॉलर)" % (_NUM, _HI_SCALE_WORDS),
               lambda m: "%s %s %s" % (_hi_number(m.group(1)), m.group(2), m.group(3)), t)
    t = re.sub(r"(%s)\s?%%" % _NUM, lambda m: "%s प्रतिशत" % _hi_number(m.group(1)), t)
    t = re.sub(r"(%s)\s?(?=(?:%s)\b)" % (_NUM, _HI_SCALE_WORDS), lambda m: _hi_number(m.group(1)) + " ", t)
    t = re.sub(r"\b(1[1-9]\d\d|2[0-9]\d\d)\b(?![,.]\d)",
               lambda m: _hi_year(int(m.group(1))) if int(m.group(1)) != 2000 else "दो हज़ार", t)
    t = re.sub(r"\b(%s)\b" % _NUM, lambda m: _hi_number(m.group(1)), t)
    t = t.replace("&", " और ").replace("+", " प्लस ")
    t = t.replace("₹", " रुपये ")
    t = re.sub(r"\s+([,.;:!?\u0964])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def normalize(text: str, language: str) -> str:
    """Spoken form of `text` for the given language ("en" or "hi")."""
    return normalize_hi(text) if language == "hi" else normalize_en(text)
