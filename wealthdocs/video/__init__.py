"""Video: ffmpeg render (per-segment pieces, burned captions via libass) and ffprobe-based verification."""
from __future__ import annotations

from .render import RenderError, render
from .selftest import self_test
from .verify import verify

__all__ = ["render", "verify", "self_test", "RenderError"]
