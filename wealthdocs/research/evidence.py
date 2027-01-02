"""Evidence hygiene: relevance to the subject, allegations, language, junk and near-duplicate text."""
from __future__ import annotations

import re
from typing import Iterable, List

ALLEGATION_RX = re.compile(
    r"\b(alleg\w*|accus\w*|fraud\w*|probe[sd]?|investigat\w+|arrest\w*|lawsuits?|sued|sues|scandal\w*|raid(?:ed|s)?|"
    r"indict\w*|charged|charges|money laundering|insider trading|embezzl\w*|bribe\w*|corruption|"
    r"affair|misconduct|harass\w*|sebi (?:order|notice)|show[- ]cause|default(?:ed|er)?|bankrupt\w*|"
    r"cheating|ponzi|tax evasion|whistleblower)\b", re.I)

ALLEGATION_NOTE = ("NOTE: this report concerns allegations, legal action or an investigation. It is reported by "
                   "%s%s and is not an established fact; treat it as unproven.")

# Names shared with many other people: a headline must also carry wealth/business context.
AMBIGUOUS_NAMES = {"michael jordan", "tim cook", "steve cohen", "john paulson", "david tepper", "jim walton",
                   "dan gilbert", "charles koch", "daniel gilbert", "bill gates", "tom cruise"}
BUSINESS_CONTEXT = re.compile(
    r"billionaire|business|company|ceo|founder|chairman|net worth|investor|invest\w*|fortune|shares?|stock|"
    r"brand|empire|tycoon|startup|firm|bank|fund|deal|acquisition|wealth|rich", re.I)

_JUNK_LINE = re.compile(
    r"cookies?|subscribe|sign up|sign in|log in|newsletter|all rights reserved|privacy policy|terms of (?:use|service)|"
    r"advertisement|click here|follow us|download the app|read more|also read|related articles?|"
    r"share this|copyright|javascript|enable js|accept all|paywall|already a subscriber|create (?:a free )?account|"
    r"unlock this article|continue reading|trending now|most popular|recommended for you|"
    r"whatsapp|telegram channel|join our", re.I)
_COMMON_EN = {"the", "and", "of", "to", "in", "is", "that", "for", "with", "as", "was", "on", "by", "it"}


def is_allegation(*texts: str) -> bool:
    return bool(ALLEGATION_RX.search(" ".join(t for t in texts if t)))


def mentions(text: str, variants: Iterable[str]) -> bool:
    variants = [v for v in variants if v]
    if not variants:
        return False
    rx = re.compile(r"(?<![A-Za-z])(?:%s)(?![A-Za-z])" % "|".join(re.escape(v) for v in variants), re.I)
    return bool(rx.search(text))


def is_english(text: str, minimum: float = 0.85) -> bool:
    """Mostly Latin letters and recognisably English. Rejects Hindi, Chinese, etc. publisher text."""
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 20:
        return True  # too short to judge; titles are checked by the caller
    latin = sum(1 for c in letters if "a" <= c.lower() <= "z" or c in "éèêëáàâäíìîïóòôöúùûüñçÉ")
    if latin / float(len(letters)) < minimum:
        return False
    words = re.findall(r"[a-z]+", text.lower())
    if len(words) >= 60:  # Latin-script but not English (Spanish, German, Hinglish...)
        return sum(1 for w in words if w in _COMMON_EN) / float(len(words)) >= 0.10
    return True


def clean_paragraphs(paragraphs: List[str]) -> List[str]:
    """Drop navigation, cookie, subscription and share-button lines from article text."""
    out = []
    for p in paragraphs:
        if p.startswith("## "):
            out.append(p)
        elif len(p) < 200 and _JUNK_LINE.search(p):
            continue
        elif p.count("|") >= 3 or p.count("»") >= 2:
            continue
        else:
            out.append(p)
    return out


def shingles(text: str, size: int = 8) -> frozenset:
    words = re.findall(r"[a-z0-9]+", text.lower())
    if len(words) <= size:
        return frozenset([" ".join(words)]) if words else frozenset()
    return frozenset(" ".join(words[i:i + size]) for i in range(0, len(words) - size + 1, 2))


def near_duplicate_text(a: str, b: str, threshold: float = 0.5) -> bool:
    sa, sb = shingles(a), shingles(b)
    if not sa or not sb:
        return False
    return len(sa & sb) / float(min(len(sa), len(sb))) >= threshold


def is_primary_subject(title: str, person_variants: Iterable[str], company_names: Iterable[str]) -> bool:
    """True when the headline is about the person, or about a company they founded/run as its grammatical
    subject (named in the first three words). Headlines that merely mention them, list them among several
    names, or are about a third party (a supplier, a smuggler, a rival) do not qualify."""
    words = title.split()
    person = [v for v in person_variants if v]
    if mentions(title, person):
        first = " ".join(words[:3])
        if title.count(",") >= 2 and not mentions(first, person):  # "A, B, C and D to testify ..."
            return False
        return True
    head = " ".join(words[:3])
    return any(mentions(head, [c]) for c in company_names if c and len(c) >= 3)
