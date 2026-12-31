"""Typed failures of the research stage, so the pipeline can tell them apart.

- SubjectFailed: this particular subject cannot be researched (page missing or ambiguous, too little
  evidence). Another subject may work: treat like TopicRejected and try the next one.
- SourcesDown: the network or a whole source family (all feeds, Wikipedia) is unavailable. Trying
  other subjects will not help: stop the run (like Stopped) so a later scheduled run can retry.
- NoTopic: the news is reachable but no opportunity theme is supported by enough items today.
  Switching the day's kind (for example to a documentary) may work.
"""
from __future__ import annotations


class ResearchError(RuntimeError):
    """Base class for every deliberate failure of wealthdocs.research."""


class SubjectFailed(ResearchError):
    """This subject cannot be researched; try another."""


class SourcesDown(ResearchError):
    """Network or a whole source family is down; other subjects will fail the same way."""


class NoTopic(ResearchError):
    """No news-supported opportunity theme exists right now."""
