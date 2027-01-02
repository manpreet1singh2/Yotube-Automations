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


# ---- evergreen scripts: spare videos may be published up to three weeks after they are written ------------------
EVERGREEN_MARK = "[evergreen]"  # kept in Topic.reason, which survives Script.to_dict()/from_dict() and is never published
_DEV_L, _DEV_R = r"(?<![\u0900-\u097F])", r"(?![\u0900-\u097F])"
RELATIVE_TIME_EN = re.compile(
    r"\b(?:recently|lately|of late|currently|presently|at the moment|right now|as of now|nowadays|these days|yesterday|tomorrow|"
    r"(?:this|last|next|past|coming|previous|upcoming) (?:week|month|quarter|year|weekend|fortnight|few (?:days|weeks|months)|couple of (?:days|weeks|months))|"
    r"(?:just|newly) (?:announced|launched|released|reported|unveiled)|latest|newest|ongoing|in recent (?:days|weeks|months|years)|over the past (?:few )?(?:days|weeks|months)|"
    r"so far this (?:year|month)|a (?:few|couple of) (?:days|weeks|months) ago)\b", re.I)
RELATIVE_TIME_HI = re.compile(
    _DEV_L + r"(?:हाल ही में|हाल में|हाल के|इस हफ्ते|इस हफ़्ते|इस सप्ताह|इस महीने|इस साल|इस वर्ष|इस तिमाही|पिछले हफ्ते|पिछले हफ़्ते|पिछले सप्ताह|पिछले महीने|पिछले साल|पिछले वर्ष|"
    r"अगले हफ्ते|अगले हफ़्ते|अगले सप्ताह|अगले महीने|अगले साल|अगले वर्ष|फिलहाल|फ़िलहाल|आजकल|वर्तमान में|इन दिनों|कल|ताज़ा|ताजा|नवीनतम|हालिया|हाल की|बीते कुछ)" + _DEV_R)
ABSOLUTE_DATE = re.compile(r"\b(?:1[5-9]|20)\d\d\b")

ADVICE_EN = [r"\byou (?:should|must|need to|ought to|have to) (?:buy|sell|invest|put|move|borrow|quit|trade|short|hold)\b",
             r"\b(?:i|we) (?:recommend|advise|suggest) (?:you )?(?:buy|sell|invest|put|hold)", r"\b(?:buy|sell) (?:this|these|the) (?:stock|share|coin|token|fund)s?\b",
             r"\binvest (?:all|most|half) of your\b"]
ADVICE_HI = [r"आपको .{0,40}(?:खरीदना|बेचना|निवेश करना|लगाना) चाहिए", r"(?:यह|ये|इस) (?:शेयर|स्टॉक|कॉइन|फंड) (?:खरीदें|बेचें)", r"अपनी (?:बचत|पूंजी|पूँजी) .{0,20}(?:लगाएं|लगाइए|लगा दें)", r"नौकरी छोड़"]

CLICKBAIT_EN = [r"you won'?t believe", r"\bshocking\b", r"\binsane\b", r"\bunbelievable\b", r"nobody (?:is )?talk(?:s|ing) about", r"they don'?t want you to know", r"\bsecret (?:to|of|behind)\b",
                r"this one (?:trick|thing)", r"\bmind[- ]blowing\b", r"\bgame[- ]changer\b", r"\bbreaking\b", r"\bexposed\b", r"\bmillions? (?:of dollars )?overnight\b", r"\bbefore it'?s too late\b"]
CLICKBAIT_HI = [r"यकीन नहीं करेंगे", r"विश्वास नहीं करेंगे", r"चौंकाने वाला", r"चौंकाने वाली", r"सबसे बड़ा राज", r"राज़ खुला", r"पर्दाफाश", r"कोई नहीं बताता", r"दिमाग हिला"]

# sentences that tell the future as if it were certain (the reviewer's "prediction stated as fact" repair removes these unless hedged)
PREDICTION_EN = re.compile(r"\b(?:will|going to|is certain to|are certain to|inevitabl\w*|definitely|surely|bound to|by (?:1[5-9]|20|21)\d\d)\b", re.I)
PREDICTION_HI = re.compile(r"(?:होगा|होगी|होंगे|जाएगा|जाएगी|जाएंगे|जाएँगे|निश्चित|तय है|ज़रूर|जरूर)")
