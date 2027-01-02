"""Publishing: build the YouTube metadata, upload the finished video and prove it is online."""
from __future__ import annotations

from . import metadata, proof, youtube  # noqa: F401

__all__ = ["metadata", "proof", "youtube"]
