"""Visuals: licensed media from Wikimedia Commons (and optional free stock) plus generated cards.

Public API (see CONTRACT.md): ``gather(cfg, script, workdir)`` and ``thumbnail(cfg, script, assets, out_path)``.
"""
from __future__ import annotations

from .collect import gather
from .text import text_shaping_ok
from .relevance import relevance_checks
from .thumb import thumbnail

__all__ = ["gather", "thumbnail", "text_shaping_ok", "relevance_checks"]
