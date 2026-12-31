"""Shared data contract. Every module exchanges only these types.

Do not change field names or meanings without updating every caller.
All classes are plain dataclasses; use to_dict()/from_dict() for JSON.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

KINDS = ("documentary", "opportunity")
LANGUAGES = ("en", "hi")
# How a statement must be understood by the viewer.
CLAIM_KINDS = ("fact", "opinion", "prediction", "possibility", "lesson")
VISUAL_KINDS = ("person", "company", "place", "industry", "event", "concept", "stat", "title")
SECTIONS = ("hook", "intro", "body", "lessons", "risks", "conclusion")


class _Base:
    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]):
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class NewsItem(_Base):
    title: str
    url: str
    publisher: str = ""
    published: str = ""  # ISO 8601 date or datetime, "" if unknown
    summary: str = ""


@dataclass
class Source(_Base):
    """One piece of evidence. Scripts may state only what sources support."""
    id: str  # "S1", "S2", ... unique inside a ResearchPack
    title: str
    url: str
    publisher: str = ""
    published: str = ""  # ISO date of the source, "" if unknown
    retrieved: str = ""  # ISO date we fetched it
    kind: str = "encyclopedia"  # encyclopedia | news | data | official
    text: str = ""  # plain-text extract used as evidence


@dataclass
class Topic(_Base):
    kind: str  # one of KINDS
    language: str  # one of LANGUAGES
    slug: str  # stable id, e.g. "documentary-warren-buffett"
    title: str  # working title in English
    subject: str  # person name (documentary) or opportunity theme
    reason: str = ""  # why chosen today, with evidence
    wikipedia_title: str = ""  # English Wikipedia page of the person, if any
    wikidata_id: str = ""
    news: List[NewsItem] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        data["news"] = [NewsItem.from_dict(n) if isinstance(n, dict) else n for n in data.get("news", [])]
        return super().from_dict(data)


@dataclass
class ResearchPack(_Base):
    topic: Topic
    sources: List[Source] = field(default_factory=list)
    # Structured facts from Wikidata etc: {"label": "Date of birth", "value": "...", "source_id": "S2"}
    data_points: List[Dict[str, str]] = field(default_factory=list)
    # People / companies / places worth showing: {"name": "...", "type": "person|company|place", "wikipedia_title": "..."}
    entities: List[Dict[str, str]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        data["topic"] = Topic.from_dict(data["topic"])
        data["sources"] = [Source.from_dict(s) for s in data.get("sources", [])]
        return super().from_dict(data)

    def source(self, source_id: str) -> Optional[Source]:
        return next((s for s in self.sources if s.id == source_id), None)


@dataclass
class Segment(_Base):
    """One narrated beat, roughly 12-30 seconds of speech."""
    index: int
    section: str  # one of SECTIONS
    narration: str  # spoken text, in the script language only
    on_screen: str = ""  # short heading shown on screen, script language
    claim_kind: str = "fact"  # one of CLAIM_KINDS
    source_ids: List[str] = field(default_factory=list)  # required for fact/opinion/prediction
    visual_kind: str = "concept"  # one of VISUAL_KINDS
    visual_query: str = ""  # ENGLISH search phrase for stock/Commons media
    entities: List[str] = field(default_factory=list)  # ENGLISH names of people/companies/places shown
    # Optional data card: {"type": "stat", "value": "$1.2B", "label": "..."}
    # or {"type": "bullets", "title": "...", "items": ["...", "..."]}
    # or {"type": "timeline", "items": [{"year": "1998", "text": "..."}]}. Text in script language.
    card: Optional[Dict[str, Any]] = None


@dataclass
class Script(_Base):
    topic: Topic
    language: str
    title: str  # YouTube title, script language, <= 95 chars
    description: str  # opening paragraph of the YouTube description, script language
    tags: List[str] = field(default_factory=list)
    segments: List[Segment] = field(default_factory=list)
    thumbnail_text: str = ""  # 2-5 words, script language

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        data["topic"] = Topic.from_dict(data["topic"])
        data["segments"] = [Segment.from_dict(s) for s in data.get("segments", [])]
        return super().from_dict(data)

    def word_count(self) -> int:
        return sum(len(s.narration.split()) for s in self.segments)


@dataclass
class AudioClip(_Base):
    segment: int  # Segment.index
    path: str  # WAV, mono, 48 kHz
    duration: float  # seconds
    engine: str = ""  # "gemini" | "piper"
    # Sentence timing inside this clip: [{"text": "...", "start": 0.0, "end": 3.2}]
    sentences: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class VisualAsset(_Base):
    """One picture, clip or generated card for a segment. A segment may have several."""
    segment: int  # Segment.index
    path: str
    media: str = "image"  # image | video | card
    width: int = 0
    height: int = 0
    duration: float = 0.0  # videos only
    description: str = ""  # what it shows
    # Attribution. Empty for generated cards.
    author: str = ""
    license: str = ""  # e.g. "CC BY 4.0", "Public domain", "Pexels License"
    license_url: str = ""
    source_url: str = ""
    provider: str = ""  # commons | pexels | pixabay | generated


@dataclass
class Check(_Base):
    name: str
    passed: bool
    detail: str = ""
    blocking: bool = True


@dataclass
class QAReport(_Base):
    checks: List[Check] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks if c.blocking)

    def failures(self) -> List[Check]:
        return [c for c in self.checks if c.blocking and not c.passed]

    def extend(self, checks: List[Check]) -> "QAReport":
        self.checks.extend(checks)
        return self

    def to_dict(self):
        return {"passed": self.passed, "checks": [c.to_dict() for c in self.checks]}


@dataclass
class RenderResult(_Base):
    path: str  # final MP4 (H.264 + AAC)
    duration: float
    width: int
    height: int
    srt_path: str = ""
    thumbnail_path: str = ""
    # [{"start": 0.0, "title": "..."}] for YouTube chapters
    chapters: List[Dict[str, Any]] = field(default_factory=list)
