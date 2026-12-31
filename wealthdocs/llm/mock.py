"""Offline LLM used when cfg.mock. The writing module short-circuits to built-in fixtures,
so this only has to be harmless and deterministic for any other caller."""
from __future__ import annotations

from typing import Any, Optional


class MockLLM:
    can_ground = False
    model_names = {"text": "mock", "review": "mock"}

    def __init__(self, cfg: Any = None):
        self.cfg = cfg
        self.calls = 0

    def json(self, prompt: str, *, system: Optional[str] = None, schema: Optional[dict] = None,
             role: str = "text", grounded: bool = False, temperature: float = 0.4, **_: Any):
        self.calls += 1
        if schema and schema.get("type") == "array":
            return []
        return {}

    def text(self, prompt: str, *, system: Optional[str] = None, role: str = "text",
             grounded: bool = False, temperature: float = 0.4, **_: Any) -> str:
        self.calls += 1
        return "Mock response."
