"""Keep secrets out of public text (history.json, run-result.json, work files that become artifacts). Standard library only.

`mask_values` replaces the exact value of every configured secret; it is safe for any text, also research data.
`scrub` also removes what merely looks like a credential (name=value pairs, Bearer tokens, URL query strings); use it
only on failure reasons and error text, never on research or history data whose links must stay intact.
`hide_paths` shortens this machine's folders (project folder, home folder), so a committed file does not name the
account of whoever ran the pipeline.
"""
from __future__ import annotations

import os
import re
from typing import Any, List, Optional

SECRET_NAMES = ("GEMINI_API_KEY", "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN",
                "PEXELS_API_KEY", "PIXABAY_API_KEY", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID",
                "OPENVERSE_CLIENT_ID", "OPENVERSE_CLIENT_SECRET", "GH_TOKEN", "GITHUB_TOKEN")
MIN_LENGTH = 8
MASK = "***"

_PAIR = re.compile(r"(?i)\b(access_token|refresh_token|client_secret|upload_id|api_key|apikey|key|token|secret)"
                   r"(\s*=\s*)(?:\"[^\"]*\"|'[^']*'|[^\s&\"',;)\]}]+)")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_URL_QUERY = re.compile(r"(https?://[^\s?#\"'<>)]+)\?[^\s\"'<>)]*")


def _values(cfg: Optional[Any] = None) -> List[str]:
    found: List[str] = []
    for name in SECRET_NAMES:
        candidates = [os.environ.get(name, "")]
        if cfg is not None:
            try:
                candidates.append(cfg.secret(name) or "")
            except Exception:  # noqa: BLE001
                pass
        for value in candidates:
            value = (value or "").strip()
            if len(value) >= MIN_LENGTH and value not in found:
                found.append(value)
    return sorted(found, key=len, reverse=True)  # longest first so a value containing another is fully masked


def mask_values(text: str, cfg: Optional[Any] = None) -> str:
    """Replace the exact value of every known secret (8+ characters) with ***."""
    text = "" if text is None else str(text)
    for value in _values(cfg):
        if value in text:
            text = text.replace(value, MASK)
    return text


def scrub(text: str, cfg: Optional[Any] = None) -> str:
    """mask_values, plus name=value credentials, Bearer tokens and URL query strings. For error and failure text only."""
    text = mask_values(text, cfg)
    text = _BEARER.sub("Bearer " + MASK, text)
    text = _PAIR.sub(lambda m: m.group(1) + "=" + MASK, text)
    text = _URL_QUERY.sub(lambda m: m.group(1), text)
    return text


def _folder_pattern(folder: str) -> Optional["re.Pattern"]:
    folder = str(folder or "").rstrip("/\\")
    if len(folder.strip("/\\")) < 3:  # "", "/", "C:": far too short to replace safely
        return None
    # Only a whole path: not the same letters inside a link ("https://site.example/home/runner-up") or a longer name.
    return re.compile(r"(?<![A-Za-z0-9._~/\\-])" + re.escape(folder) + r"(?![A-Za-z0-9._~-])")


def hide_paths(text: str, root: Optional[Any] = None) -> str:
    """Write the project folder as "." and the home folder as "~" wherever a full path of this machine appears.

    For text that is committed to the public repository (history.json): a full path names the account and the
    folders of whoever ran the pipeline, and a reader needs neither. Links are left alone.
    """
    text = "" if text is None else str(text)
    places = []
    if root:
        places.append((str(root), "."))
        try:
            resolved = os.path.realpath(str(root))
        except OSError:
            resolved = ""
        if resolved and resolved != str(root):
            places.append((resolved, "."))
    home = os.path.expanduser("~")
    if home and home != "~":
        places.append((home, "~"))
    for folder, short in sorted(places, key=lambda item: len(item[0]), reverse=True):  # the project folder before home
        pattern = _folder_pattern(folder)
        if pattern is not None and folder.rstrip("/\\") in text:
            text = pattern.sub(lambda _m, s=short: s, text)
    return text
