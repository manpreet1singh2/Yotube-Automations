"""Configuration: config/channel.yaml for settings, environment for secrets."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

ROOT = Path(__file__).resolve().parent.parent


class Config:
    def __init__(self, data: Dict[str, Any], root: Path = ROOT, mock: bool = False):
        self.data = data
        self.root = root
        self.mock = mock  # True: no network, no API calls; modules must use offline fixtures

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def secret(self, name: str) -> Optional[str]:
        """Read a secret from the environment. Never log the value."""
        value = os.environ.get(name, "").strip()
        return value or None

    @property
    def fonts_dir(self) -> Path:
        return self.root / "assets" / "fonts"

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    def font(self, language: str, bold: bool = True) -> Path:
        family = "NotoSansDevanagari" if language == "hi" else "NotoSans"
        return self.fonts_dir / f"{family}-{'Bold' if bold else 'Regular'}.ttf"


def load(path: Optional[Path] = None, mock: bool = False) -> Config:
    path = Path(path) if path else ROOT / "config" / "channel.yaml"
    with open(path, encoding="utf-8") as handle:
        return Config(yaml.safe_load(handle) or {}, mock=mock)
