"""Gemini REST client (requests only). The API key travels only in the x-goog-api-key header."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional

import requests

log = logging.getLogger("wealthdocs.llm")

BASE = "https://generativelanguage.googleapis.com/v1beta"
USER_AGENT = "wealthdocs/1.0 (YouTube documentary bot)"
_EXCLUDE = ("tts", "image", "live", "audio", "embedding", "embed", "aqa", "imagen", "veo", "transcribe", "robotics", "computer-use")


class LLMError(RuntimeError):
    """A Gemini call failed for good. Messages never contain the API key."""


class _Quota(Exception):
    """This model's quota is used up (or it is unavailable): try the next model."""


class _GroundingRefused(Exception):
    pass


class LLM:
    """Interface documented in CONTRACT.md."""
    can_ground = False

    def json(self, prompt, *, system=None, schema=None, role="text", grounded=False, temperature=0.4):
        raise NotImplementedError

    def text(self, prompt, *, system=None, role="text", grounded=False, temperature=0.4):
        raise NotImplementedError


# ---------------------------------------------------------------- JSON helpers

def _strip_fences(text: str) -> str:
    text = text.strip()
    m = re.match(r"^```[a-zA-Z0-9]*\s*\n(.*?)\n?```\s*$", text, re.S)
    if m:
        return m.group(1).strip()
    return text


def _repair(text: str) -> str:
    text = re.sub(r",\s*([}\]])", r"\1", text)
    # Close an unterminated string and unbalanced brackets (truncated output).
    stack: List[str] = []
    in_str = esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    if in_str:
        text += '"'
    text = re.sub(r",\s*$", "", text)
    return text + "".join(reversed(stack))


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply: tolerates fences, prose around it, trailing commas, truncation."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty reply")
    body = _strip_fences(text)
    dec = json.JSONDecoder()
    starts = [i for i, ch in enumerate(body) if ch in "{["][:20]
    last_err: Optional[Exception] = None
    for i in starts:
        try:
            return dec.raw_decode(body[i:])[0]
        except ValueError as exc:
            last_err = exc
    for i in starts[:3]:
        try:
            return json.loads(_repair(body[i:]))
        except ValueError as exc:
            last_err = exc
    raise ValueError("no valid JSON found" + (": " + str(last_err)[:80] if last_err else ""))


def _retry_delay(resp: Any, body: Any) -> Optional[float]:
    try:
        header = resp.headers.get("Retry-After")
        if header:
            return float(header)
    except (AttributeError, ValueError, TypeError):
        pass
    err = body.get("error", {}) if isinstance(body, dict) else {}
    for d in err.get("details", []) or []:
        val = d.get("retryDelay") if isinstance(d, dict) else None
        if val:
            m = re.match(r"([\d.]+)s", str(val))
            if m:
                return float(m.group(1))
    m = re.search(r"retry in ([\d.]+)\s*s", str(err.get("message", "")), re.I)
    return float(m.group(1)) if m else None


# ---------------------------------------------------------------- client

class GeminiLLM(LLM):
    def __init__(self, cfg: Any, api_key: Optional[str] = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        key = api_key or cfg.secret("GEMINI_API_KEY")
        if not key:
            raise LLMError("GEMINI_API_KEY is not set")
        self._key = key
        self.cfg = cfg
        self._sleep = sleep
        self._clock = clock
        self.rpm = max(1, int(cfg.get("gemini.requests_per_minute", 8)))
        self.max_retries = int(cfg.get("gemini.max_retries", 5))
        self._last = None  # type: Optional[float]
        self._chains = {}  # type: Dict[str, List[str]]
        self._dead = set()  # type: set
        self._available = None  # type: Optional[List[str]]
        self._ground = None  # type: Optional[bool]
        self._schema_ok = True
        self.requests_made = 0

    # -- safety
    def _clean(self, text: Any) -> str:
        return str(text).replace(self._key, "***")

    # -- model discovery
    def discover(self) -> List[str]:
        """Names (without 'models/') the key can call with generateContent. [] if the list call failed."""
        if self._available is not None:
            return self._available
        names = []  # type: List[str]
        token = None
        try:
            for _ in range(10):
                params = {"pageSize": "1000"}
                if token:
                    params["pageToken"] = token
                data = self._http("GET", BASE + "/models", None, params=params)
                for m in data.get("models", []):
                    if "generateContent" in (m.get("supportedGenerationMethods") or []):
                        names.append(str(m.get("name", "")).replace("models/", ""))
                token = data.get("nextPageToken")
                if not token:
                    break
        except LLMError as exc:
            log.warning("models.list failed (%s); using configured model names unverified", exc)
            names = []
        self._available = names
        return names

    def _fallback_models(self, available: List[str]) -> List[str]:
        flash = [n for n in available if "flash" in n and not any(x in n for x in _EXCLUDE)]
        # Stable, non-lite first; previews and experiments last; newest name first.
        def rank(n: str):
            return (("preview" in n or "exp" in n), "lite" in n, [-ord(c) for c in n])
        return sorted(flash, key=rank)

    def models_for(self, role: str) -> List[str]:
        role = "review" if role == "review" else "text"
        if role in self._chains:
            return self._chains[role]
        configured = list(self.cfg.get("gemini.%s_models" % ("review" if role == "review" else "text"), []) or [])
        available = self.discover()
        if available:
            chain = [m for m in configured if m in available]
            for m in self._fallback_models(available):
                if m not in chain:
                    chain.append(m)
            if not chain:
                raise LLMError("This key cannot use any model with generateContent")
            if configured and chain[0] != configured[0]:
                log.info("Preferred model %s unavailable; using %s", configured[0], chain[0])
        else:
            chain = configured
            if not chain:
                raise LLMError("No Gemini models configured and models.list is unavailable")
        self._chains[role] = chain
        return chain

    @property
    def model_names(self) -> Dict[str, str]:
        return {r: (self.models_for(r) or ["?"])[0] for r in ("text", "review")}

    # -- grounding
    @property
    def can_ground(self) -> bool:
        """True only after a grounded call has really succeeded (probed once on first access)."""
        if not self.cfg.get("gemini.use_search_grounding", True):
            return False
        if self._ground is None:
            try:
                self._generate("Reply with the single word: ok", None, "text", 0.0, True, False, None, 64)
            except Exception as exc:  # any failure means we do not claim grounding
                log.info("Grounding probe failed: %s", self._clean(exc)[:120])
                self._ground = False
        return bool(self._ground)

    # -- HTTP
    def _throttle(self) -> None:
        gap = 60.0 / self.rpm
        now = self._clock()
        if self._last is not None and now - self._last < gap:
            self._sleep(gap - (now - self._last))
            now = self._clock()
        self._last = now

    def _http(self, method: str, url: str, body: Optional[dict], params: Optional[dict] = None) -> dict:
        headers = {"x-goog-api-key": self._key, "User-Agent": USER_AGENT, "Content-Type": "application/json"}
        delay = 2.0
        last = "unknown error"
        for attempt in range(self.max_retries + 1):
            self._throttle()
            self.requests_made += 1
            try:
                resp = requests.request(method, url, headers=headers, params=params, json=body, timeout=120)
            except requests.RequestException as exc:
                last = "network error %s" % type(exc).__name__
                if attempt >= self.max_retries:
                    raise LLMError("Gemini request failed: " + last)
                self._sleep(delay)
                delay = min(delay * 2, 60)
                continue
            status = resp.status_code
            try:
                payload = resp.json()
            except ValueError:
                payload = {}
            if status == 200:
                return payload if isinstance(payload, dict) else {}
            err = payload.get("error", {}) if isinstance(payload, dict) else {}
            msg = self._clean(err.get("message", ""))[:300]
            last = "HTTP %s %s" % (status, msg)
            if status in (429, 500, 502, 503, 504):
                hint = _retry_delay(resp, payload)
                daily = status == 429 and ("PerDay" in json.dumps(err) or (hint is not None and hint > 90))
                if daily or attempt >= self.max_retries:
                    if status == 429:
                        raise _Quota(last)
                    raise LLMError("Gemini request failed: " + last)
                wait = max(hint + 1 if hint is not None else delay, 1.0)
                log.info("Gemini %s, retrying in %.0fs", status, wait)
                self._sleep(min(wait, 120))
                delay = min(delay * 2, 60)
                continue
            if status == 404:
                raise _Quota(last)
            if status in (400, 403):
                err_obj = LLMError("Gemini request rejected: " + last)
                err_obj.status = status  # type: ignore[attr-defined]
                err_obj.api_message = msg  # type: ignore[attr-defined]
                raise err_obj
            raise LLMError("Gemini request failed: " + last)
        raise LLMError("Gemini request failed: " + last)

    # -- generate
    def _generate(self, prompt: str, system: Optional[str], role: str, temperature: float,
                  grounded: bool, json_mode: bool, schema: Optional[dict], max_tokens: int = 8192) -> str:
        use_ground = bool(grounded) and bool(self.cfg.get("gemini.use_search_grounding", True)) and self._ground is not False
        errors = []  # type: List[str]
        for model in self.models_for(role):
            if model in self._dead:
                continue
            try:
                return self._call_model(model, prompt, system, temperature, use_ground, json_mode, schema, max_tokens)
            except _GroundingRefused:
                self._ground = False
                use_ground = False
                try:
                    return self._call_model(model, prompt, system, temperature, False, json_mode, schema, max_tokens)
                except _Quota as exc:
                    errors.append("%s: %s" % (model, exc))
            except _Quota as exc:
                errors.append("%s: %s" % (model, exc))
                if "HTTP 404" in str(exc):
                    self._dead.add(model)
        raise LLMError("All Gemini models failed or are out of quota. " + " | ".join(errors)[:600])

    def _call_model(self, model, prompt, system, temperature, ground, json_mode, schema, max_tokens) -> str:
        gen = {"temperature": temperature, "maxOutputTokens": max_tokens}  # type: Dict[str, Any]
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": gen}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if ground:
            body["tools"] = [{"google_search": {}}]  # JSON mode cannot be combined with search on all models
        elif json_mode:
            gen["responseMimeType"] = "application/json"
            if schema and self._schema_ok:
                gen["responseSchema"] = schema
        url = "%s/models/%s:generateContent" % (BASE, model)
        try:
            data = self._http("POST", url, body)
        except LLMError as exc:
            status = getattr(exc, "status", None)
            msg = getattr(exc, "api_message", "").lower()
            if status in (400, 403) and ground:
                raise _GroundingRefused()
            if status == 400 and "responseMimeType" in body["generationConfig"] and (
                    "schema" in msg or "mime" in msg or "json" in msg):
                self._schema_ok = False
                gen.pop("responseSchema", None)
                if "mime" in msg:
                    gen.pop("responseMimeType", None)
                data = self._http("POST", url, body)
            else:
                raise
        except _Quota:
            if ground and self._ground is None:
                # Search grounding may simply not be in this key's free quota.
                raise _GroundingRefused()
            raise
        text = self._parse(data)
        if ground:
            self._ground = True
        return text

    @staticmethod
    def _parse(data: dict) -> str:
        cands = data.get("candidates") or []
        if not cands:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise LLMError("Gemini returned no answer (%s)" % reason)
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        if not text.strip():
            raise LLMError("Gemini returned an empty answer (%s)" % cands[0].get("finishReason", "?"))
        return text

    # -- public API
    def text(self, prompt: str, *, system: Optional[str] = None, role: str = "text",
             grounded: bool = False, temperature: float = 0.4, max_output_tokens: int = 8192) -> str:
        return self._generate(prompt, system, role, temperature, grounded, False, None, max_output_tokens).strip()

    def json(self, prompt: str, *, system: Optional[str] = None, schema: Optional[dict] = None,
             role: str = "text", grounded: bool = False, temperature: float = 0.4,
             max_output_tokens: int = 8192) -> Any:
        raw = self._generate(prompt, system, role, temperature, grounded, True, schema, max_output_tokens)
        try:
            return extract_json(raw)
        except ValueError:
            log.info("Invalid JSON from model; asking once more")
        again = (prompt + "\n\nYour previous reply was not valid JSON. Reply again with ONLY valid JSON, "
                 "no commentary and no code fences.")
        raw = self._generate(again, system, role, min(temperature, 0.2), grounded, True, schema, max_output_tokens)
        try:
            return extract_json(raw)
        except ValueError as exc:
            raise LLMError("Gemini did not return valid JSON after a retry: %s" % exc)


def get_llm(cfg: Any) -> LLM:
    if cfg.mock:
        from .mock import MockLLM
        return MockLLM(cfg)  # type: ignore[return-value]
    return GeminiLLM(cfg)
