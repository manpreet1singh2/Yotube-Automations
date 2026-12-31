"""Word lists and thresholds shared by the writer and the deterministic review."""
from __future__ import annotations

import re

PROMISE_EN = [
    r"get[- ]rich[- ]quick", r"guaranteed (?:returns?|profits?|income|success|wealth)", r"you will (?:definitely |surely )?(?:become|be|get) (?:rich|wealthy|a millionaire)",
    r"will make you (?:rich|wealthy|a millionaire)", r"become a millionaire (?:in|within|overnight)", r"risk[- ]free", r"100 ?(?:%|percent) (?:safe|sure|guaranteed)",
    r"can'?t lose", r"cannot lose", r"sure[- ]shot", r"overnight (?:success|riches|millionaire)", r"double your money", r"easy money", r"financial freedom in \w+ (?:days|weeks|months)",
]
PROMISE_HI = [
    r"जल्दी अमीर", r"रातों ?रात", r"पक्का अमीर", r"गारंटीड", r"अमीर बन जाएंगे", r"अमीर बन जाओगे", r"करोड़पति बन जाएंगे", r"करोड़पति बन जाओगे",
    r"बिना (?:किसी )?जोखिम", r"जोखिम[- ]मुक्त", r"पैसा दोगुना", r"पैसे दोगुने", r"आसान पैसा", r"सौ प्रतिशत (?:सुरक्षित|पक्का)", r"नुकसान का सवाल ही नहीं",
]
# "guarantee" is only a problem when not negated ("there is no guarantee" is the right thing to say).
GUARANTEE_EN = re.compile(r"guarantee[ds]?", re.I)
NEGATION_EN = re.compile(r"\b(no|not|nothing|never|neither|without|isn't|aren't|can't|cannot|doesn't|don't|n't)\b", re.I)
GUARANTEE_HI = re.compile(r"गारंटी")
NEGATION_HI = re.compile(r"नहीं|न ही|बिना")

HEDGE_EN = ("could", "may", "might", "possibly", "possible", "likely", "unlikely", "expect", "expected", "expects", "analysts", "forecast",
            "projected", "projection", "estimate", "estimates", "suggest", "suggests", "probably", "potential", "perhaps", "if ", "predict", "predicts",
            "can ", "would", "should")
HEDGE_HI = ("सकता", "सकती", "सकते", "संभावना", "संभव", "उम्मीद", "अनुमान", "शायद", "माना जा रहा", "मुमकिन", "पूर्वानुमान", "आशंका", "अगर", "यदि", "संभवतः", "कह रहे हैं", "मान रहे हैं")

FILLER_EN = ("in this video we will", "in this video, we will", "in this video i will", "welcome back to", "don't forget to like", "smash the like", "hit the subscribe", "like and subscribe")
FILLER_HI = ("इस वीडियो में हम", "लाइक और सब्सक्राइब", "चैनल को सब्सक्राइब", "वीडियो को लाइक")

DISCLAIMER_EN = ("not financial advice", "not personal financial advice", "not investment advice", "not personalised", "not personalized", "not a recommendation")
DISCLAIMER_HI = ("वित्तीय सलाह नहीं", "निवेश की सलाह नहीं", "निवेश सलाह नहीं", "व्यक्तिगत सलाह नहीं", "सलाह नहीं है")

DEVANAGARI = re.compile(r"[\u0900-\u097F]")
LATIN = re.compile(r"[A-Za-z]")
SENT_SPLIT = re.compile(r"(?<=[.!?\u0964])\s+")


def sentences(text: str):
    return [s.strip() for s in SENT_SPLIT.split(text.strip()) if s.strip()]


def words(text: str):
    return re.findall(r"[\w\u0900-\u097F']+", text.lower())
