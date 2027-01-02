"""Gemini REST client (requests only). The API key travels only in the x-goog-api-key header."""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests

log = logging.getLogger("wealthdocs.llm")

BASE = "https://generativelanguage.googleapis.com/v1beta"
USER_AGENT = "wealthdocs/1.0 (YouTube documentary bot)"
_EXCLUDE = ("tts", "image", "live", "audio", "embedding", "embed", "aqa", "imagen", "veo", "transcribe", "robotics", "computer-use")


class LLMError(RuntimeError):
    """A Gemini call failed for good. Messages never contain the API key.

    api_wide is True when the whole API is unusable for now (bad/missing key, every model out of quota or overloaded,
    network down): stop the day. False when only this request failed (rejected prompt, unusable JSON, ...): another
    subject may still work."""
    api_wide = False

    def __init__(self, message: str = "", api_wide: bool = False):
        super().__init__(message)
        self.api_wide = api_wide


class _Quota(Exception):
    """This model's quota is used up (or it is unavailable): try the next model."""
    daily = False
    specific = False  # True when the failure belongs to this one request, not to the model or the API


class _Unavailable(_Quota):
    """Overloaded (5xx / persistent 429): try the next model now, come back to this one later."""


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
    """Parse JSON from a model reply: tolerates fences, prose before and after it, trailing commas, truncation.
    When the reply holds several JSON values (a chatty "[1, 2]" note before the real answer), the longest one wins."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty reply")
    body = _strip_fences(text)
    dec = json.JSONDecoder()
    starts = [i for i, ch in enumerate(body) if ch in "{["][:40]
    last_err: Optional[Exception] = None
    clean = None  # type: Any   # (start, span, value): the longest complete JSON value
    for i in starts:
        try:
            value, end = dec.raw_decode(body[i:])
        except ValueError as exc:
            last_err = exc
            continue
        if isinstance(value, (dict, list)) and (clean is None or end > clean[1]):
            clean = (i, end, value)
    for i in starts[:6]:  # a truncated answer: the earliest start that can be closed wins if it encloses the complete one
        if clean is not None and i >= clean[0]:
            break
        try:
            repaired = json.loads(_repair(body[i:]))
        except ValueError as exc:
            last_err = exc
            continue
        if isinstance(repaired, (dict, list)):
            return repaired
    if clean is not None:
        return clean[2]
    raise ValueError("no valid JSON found" + (": " + str(last_err)[:80] if last_err else ""))


class RequestBudget:
    """Hard ceiling on HTTP requests sent to model APIs in ONE run, shared by every provider, and on the run's wall-clock time
    (`max_seconds`, measured from creation; 0 = no limit). `limit` 0 means no request ceiling. Reaching either raises an api-wide
    LLMError, so the run stops cleanly (Stopped) and a later scheduled slot continues with a fresh budget."""

    MIN_TIMEOUT = 10.0

    def __init__(self, limit: int = 0, max_seconds: float = 0.0, clock: Callable[[], float] = time.monotonic):
        self.limit = int(limit or 0)
        self.used = 0
        self.max_seconds = float(max_seconds or 0)
        self._clock = clock
        self._start = clock()

    def left(self) -> Optional[int]:
        return None if not self.limit else max(0, self.limit - self.used)

    def elapsed(self) -> float:
        return self._clock() - self._start

    def seconds_left(self) -> Optional[float]:
        return None if not self.max_seconds else max(0.0, self.max_seconds - self.elapsed())

    def timeout_for(self, default: float) -> float:
        """Timeout for one HTTP request: the usual one, but never past the time budget (and never below 10 seconds)."""
        left = self.seconds_left()
        return float(default) if left is None else max(self.MIN_TIMEOUT, min(float(default), left))

    def exhausted(self) -> Optional[str]:
        """The reason the run may not send another request, or None."""
        if self.limit and self.used >= self.limit:
            return "Per-run request ceiling reached (%d requests); stopping so the free daily quota is not exhausted" % self.limit
        if self.max_seconds and self.elapsed() >= self.max_seconds:
            return ("Per-run time ceiling reached: the %d-minute time budget is used up; stopping so the run ends cleanly and a later slot retries"
                    % round(self.max_seconds / 60.0))
        return None

    def spend(self) -> None:
        why = self.exhausted()
        if why:
            raise LLMError(why, api_wide=True)
        self.used += 1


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
            raise LLMError("GEMINI_API_KEY is not set", api_wide=True)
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
        self.req_budget = RequestBudget(0)  # replaced by get_llm with the run-wide ceiling
        self._cool = {}  # type: Dict[str, float]   # model -> clock time before which it is skipped
        self._think_bad = set()  # type: set  # models that rejected thinkingConfig
        self.debug_dir = Path(getattr(cfg, "root", ".")) / "work" / "debug"
        self.calls = []  # type: List[Dict[str, Any]]  # per-call stats: model, finish, tokens, seconds
        self.last_raw = ""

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
        except (LLMError, _Quota) as exc:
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
        role = role if role in ("review", "fast") else "text"
        if role in self._chains:
            return self._chains[role]
        # Only used without llm.*_chain (single-provider mode); with chains configured, the chain is the only authority.
        configured = list(self.cfg.get("gemini.%s_models" % role, []) or [])
        if not configured and role != "review":
            configured = list(self.cfg.get("gemini.text_models", []) or [])
        available = self.discover()
        if available:
            chain = [m for m in configured if m in available]
            if role != "review":  # reviewers are an allow-list (they must catch a planted wrong year); never auto-extended
                for m in self._fallback_models(available):
                    if m not in chain:
                        chain.append(m)
            if not chain:
                raise LLMError("This key cannot use any model with generateContent", api_wide=True)
            if configured and chain[0] != configured[0]:
                log.info("Preferred model %s unavailable; using %s", configured[0], chain[0])
        else:
            chain = configured
            if not chain:
                raise LLMError("No Gemini models configured and models.list is unavailable", api_wide=True)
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

    def _http(self, method: str, url: str, body: Optional[dict], params: Optional[dict] = None,
              quick_5xx: int = 99, grounded: bool = False) -> dict:
        headers = {"x-goog-api-key": self._key, "User-Agent": USER_AGENT, "Content-Type": "application/json"}
        delay = 2.0
        last = "unknown error"
        for attempt in range(self.max_retries + 1):
            if method != "GET":
                self.req_budget.spend()  # model discovery is not a generation request and does not count
            self._throttle()
            if method != "GET":
                self.requests_made += 1  # generation requests only; model discovery is not counted
            try:
                resp = requests.request(method, url, headers=headers, params=params, json=body, timeout=self.req_budget.timeout_for(170))
            except requests.RequestException as exc:
                last = "network error %s" % type(exc).__name__
                if isinstance(exc, requests.Timeout) and quick_5xx < 99:
                    raise _Unavailable(last)  # a model that hangs hands over to the next one
                if attempt >= self.max_retries:
                    raise LLMError("Gemini request failed: " + last, api_wide=True)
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
                limit = min(self.max_retries, quick_5xx)  # quick_5xx is 99 only for the last entry of a chain (patient)
                if grounded and status == 429 and hint is None:
                    limit = 0  # search grounding without quota answers 429 at once; do not wait it out
                if daily:
                    exc = _Quota(last)
                    exc.daily = True
                    raise exc
                if attempt >= limit:
                    if status == 429:
                        raise _Unavailable(last)
                    raise _Unavailable(last)
                wait = max(hint + 1 if hint is not None else delay, 1.0)
                log.info("Gemini %s (%s), retrying in %.0fs", status, msg[:150], wait)
                self._sleep(min(wait, 120))
                delay = min(delay * 2, 60)
                continue
            if status == 404:
                raise _Quota(last)
            if status in (400, 403):
                err_obj = LLMError("Gemini request rejected: " + last,
                                   api_wide=status == 403 or "api key" in msg.lower() or "api_key" in msg.lower())
                err_obj.status = status  # type: ignore[attr-defined]
                err_obj.api_message = msg  # type: ignore[attr-defined]
                raise err_obj
            raise LLMError("Gemini request failed: " + last, api_wide=status == 401)
        raise LLMError("Gemini request failed: " + last, api_wide=True)

    def summary(self) -> Dict[str, Any]:
        """Totals for the log: HTTP requests sent (retries included), successful calls and per-model counts."""
        by_model = {}  # type: Dict[str, int]
        for c in self.calls:
            by_model[c["model"]] = by_model.get(c["model"], 0) + 1
        return {"requests": self.requests_made, "answers": len(self.calls), "by_model": by_model,
                "seconds": round(sum(c["seconds"] for c in self.calls), 1)}

    # -- debugging
    def save_debug(self, label: str, prompt: str, raw: Any, note: str = "") -> Optional[Path]:
        """Keep a prompt and the raw reply for a failed step. The key is scrubbed."""
        try:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%H%M%S")
            path = self.debug_dir / ("%s-%s-%d.txt" % (stamp, re.sub(r"[^a-z0-9_-]+", "_", label.lower()), len(self.calls)))
            body = "NOTE: %s\nLAST CALL: %s\n\n=== PROMPT ===\n%s\n\n=== RAW REPLY ===\n%s\n" % (
                note, json.dumps(self.calls[-1] if self.calls else {}), prompt, raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False))
            path.write_text(self._clean(body), encoding="utf-8")
            log.warning("Saved debug output for %s to %s", label, path)
            return path
        except OSError:
            return None

    # -- generate
    def usable(self, model: str) -> bool:
        """False when models.list says this key cannot call it, or it is known dead or out of daily quota right now."""
        avail = self.discover()
        if avail and model not in avail:
            return False
        return model not in self._dead and self._cool.get(model, 0) <= self._clock()

    def retry_at(self, model: str) -> Optional[float]:
        """Clock time from which `model` may be tried again (0 = at once; a model out of daily quota: hours from now). None when
        it cannot be used in this run at all (unknown to this key, or gone)."""
        avail = self.discover()
        if (avail and model not in avail) or model in self._dead:
            return None
        return float(self._cool.get(model, 0.0))

    def _generate(self, prompt: str, system: Optional[str], role: str, temperature: float,
                  grounded: bool, json_mode: bool, schema: Optional[dict], max_tokens: int = 8192,
                  only_model: Optional[str] = None, patient: bool = True) -> str:
        use_ground = bool(grounded) and bool(self.cfg.get("gemini.use_search_grounding", True)) and self._ground is not False
        errors = []  # type: List[str]
        specific_only = True
        chain = [only_model] if only_model else self.models_for(role)
        for rnd in range(2 if not only_model else 1):
            now = self._clock()
            order = [m for m in chain if m not in self._dead and self._cool.get(m, 0) <= now]
            if not order:  # everything is cooling down: try them anyway rather than give up
                order = [m for m in chain if m not in self._dead]
            transient = False
            for idx, model in enumerate(order):
                # With only_model (ChainLLM) the list has one entry: only the chain's last usable entry is patient; every other
                # entry gets one retry and then hands over, so an outage costs two requests per model, not six.
                last = patient if only_model else idx == len(order) - 1
                try:
                    return self._call_model(model, prompt, system, role, temperature, use_ground, json_mode, schema, max_tokens, last)
                except _GroundingRefused:
                    self._ground = False
                    use_ground = False
                    try:
                        return self._call_model(model, prompt, system, role, temperature, False, json_mode, schema, max_tokens, last)
                    except _Quota as exc:
                        errors.append("%s: %s" % (model, exc))
                        specific_only = False
                except _Unavailable as exc:
                    errors.append("%s: %s" % (model, exc))
                    if exc.specific:
                        continue  # this request is the problem, not the model
                    specific_only = False
                    self._cool[model] = self._clock() + 300
                    transient = True
                    log.warning("%s unavailable (%s); trying the next model", model, str(exc)[:80])
                except _Quota as exc:
                    errors.append("%s: %s" % (model, exc))
                    specific_only = False
                    if "HTTP 404" in str(exc):
                        self._dead.add(model)
                    elif exc.daily:
                        self._cool[model] = self._clock() + 4 * 3600
                        log.warning("%s daily quota used up; skipping it for now", model)
            if not transient or rnd == 1:
                break
            log.info("All models overloaded; waiting 30 s before one more pass")
            self._sleep(30)
        raise LLMError("All Gemini models failed or are out of quota. " + " | ".join(errors)[-700:],
                       api_wide=not (specific_only and errors))

    def _thinking(self, role: str, model: str) -> Optional[dict]:
        """Keep reasoning short so it cannot eat the output budget: Gemini 3 uses levels, 2.5 uses token budgets."""
        if model in self._think_bad or "lite" in model and "2.5" not in model:
            return None
        if "gemma" in model:
            # Gemma 4 knows two levels only, "minimal" and "high" (its default; budgets and the other levels are refused with
            # HTTP 400). Left at the default it reasons until the output budget is gone (measured 2027-01-02: 8000 thought
            # tokens, 340 s, no answer), so reasoning is switched off for it.
            return {"thinkingLevel": "minimal"}
        if "gemini-3" in model or "gemini-4" in model or "latest" in model:
            return {"thinkingLevel": "medium" if role == "review" else "low"}
        return {"thinkingBudget": 1024 if role == "review" else 0}

    def _call_model(self, model, prompt, system, role, temperature, ground, json_mode, schema, max_tokens, last=False) -> str:
        quick = 99 if last else 1  # an overloaded model hands over to the next one after one retry
        for attempt in range(3):
            gen = {"temperature": temperature, "maxOutputTokens": max_tokens}  # type: Dict[str, Any]
            think = self._thinking(role, model)
            if think:
                gen["thinkingConfig"] = think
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
            started = self._clock()
            try:
                try:
                    data = self._http("POST", url, body, quick_5xx=quick, grounded=bool(ground))
                except LLMError as exc:
                    status = getattr(exc, "status", None)
                    msg = getattr(exc, "api_message", "").lower()
                    if status in (400, 403) and ground:
                        raise _GroundingRefused()
                    if status == 400 and "thinkingConfig" in gen and ("thinking" in msg or "invalid argument" in msg):
                        log.info("%s rejected thinkingConfig (%s); not sending it to this model again", model, msg[:80])
                        self._think_bad.add(model)
                        gen.pop("thinkingConfig")
                        data = self._http("POST", url, body, quick_5xx=quick)
                    elif status == 400 and "responseMimeType" in gen and ("schema" in msg or "mime" in msg or "json" in msg):
                        self._schema_ok = False
                        gen.pop("responseSchema", None)
                        if "mime" in msg:
                            gen.pop("responseMimeType", None)
                        data = self._http("POST", url, body, quick_5xx=quick)
                    else:
                        raise
            except _Quota:
                if ground and self._ground is None:
                    # Search grounding may simply not be in this key's free quota.
                    raise _GroundingRefused()
                raise
            text, finish, usage = self._parse(data)
            self._record(model, finish, usage, self._clock() - started)
            self.last_raw = text
            if finish == "MAX_TOKENS" and max_tokens < 32768 and attempt < 2:
                log.warning("%s hit MAX_TOKENS at %d (thinking used %s); retrying with a bigger budget",
                            model, max_tokens, usage.get("thoughtsTokenCount", 0))
                self.save_debug("max_tokens-" + model, prompt, text, "cut off at %d output tokens" % max_tokens)
                max_tokens = min(max_tokens * 2, 32768)
                continue
            if not text.strip():
                exc = _Unavailable("empty answer (%s)" % finish)
                exc.specific = True
                raise exc
            if ground:
                self._ground = True
            return text
        exc = _Unavailable("output kept hitting the token limit")
        exc.specific = True
        raise exc

    def _record(self, model: str, finish: str, usage: dict, seconds: float) -> None:
        info = {"model": model, "finish": finish, "prompt_tokens": usage.get("promptTokenCount", 0),
                "output_tokens": usage.get("candidatesTokenCount", 0), "thought_tokens": usage.get("thoughtsTokenCount", 0),
                "seconds": round(seconds, 1)}
        self.calls.append(info)
        log.info("gemini model=%s finish=%s in=%s out=%s think=%s %.1fs", model, finish, info["prompt_tokens"],
                 info["output_tokens"], info["thought_tokens"], seconds)

    @staticmethod
    def _parse(data: dict):
        cands = data.get("candidates") or []
        usage = data.get("usageMetadata") or {}
        if not cands:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates")
            exc = _Unavailable("no answer (%s)" % reason)
            exc.specific = True
            raise exc
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        return text, str(cands[0].get("finishReason", "")), usage

    # -- public API
    def text(self, prompt: str, *, system: Optional[str] = None, role: str = "text",
             grounded: bool = False, temperature: float = 0.4, max_output_tokens: int = 8192,
             only_model: Optional[str] = None, patient: bool = True) -> str:
        return self._generate(prompt, system, role, temperature, grounded, False, None, max_output_tokens, only_model, patient).strip()

    def json(self, prompt: str, *, system: Optional[str] = None, schema: Optional[dict] = None,
             role: str = "text", grounded: bool = False, temperature: float = 0.4,
             max_output_tokens: int = 8192, label: str = "json", only_model: Optional[str] = None,
             patient: bool = True) -> Any:
        raw = self._generate(prompt, system, role, temperature, grounded, True, schema, max_output_tokens, only_model, patient)
        try:
            return extract_json(raw)
        except ValueError:
            log.info("Invalid JSON from model; asking once more")
            self.save_debug(label + "-invalid-json", prompt, raw, "first reply was not valid JSON")
        again = (prompt + "\n\nYour previous reply was not valid JSON. Reply again with ONLY valid JSON, "
                 "no commentary and no code fences.")
        raw = self._generate(again, system, role, min(temperature, 0.2), grounded, True, schema, max_output_tokens, only_model, patient)
        try:
            return extract_json(raw)
        except ValueError as exc:
            self.save_debug(label + "-invalid-json-2", again, raw, "second reply was not valid JSON")
            raise LLMError("Gemini did not return valid JSON after a retry: %s" % exc, api_wide=False)


def _minutes(cfg: Any) -> float:
    """llm.max_minutes_per_run: wall-clock limit of the run's model calls (default 55, 0 = none)."""
    value = cfg.get("llm.max_minutes_per_run", 55)
    return float(55 if value is None else value)


def get_llm(cfg: Any) -> LLM:
    """One ordered chain of 'provider:model' entries per role (llm.text_chain / review_chain / fast_chain), across
    Gemini and, when its two secrets are present, Cloudflare Workers AI. `llm.max_requests_per_run` is the hard ceiling on
    HTTP requests for the whole run. Without chain config and with a single provider that has its own legacy model
    lists (gemini.text_models ...), that provider is used directly."""
    if cfg.mock:
        from .mock import MockLLM
        return MockLLM(cfg)  # type: ignore[return-value]
    providers = list(cfg.get("llm.providers", ["gemini"]) or ["gemini"])
    have = {}  # type: Dict[str, Any]
    if "gemini" in providers and cfg.secret("GEMINI_API_KEY"):
        have["gemini"] = GeminiLLM(cfg)
    if "cloudflare" in providers and cfg.secret("CLOUDFLARE_API_TOKEN") and cfg.secret("CLOUDFLARE_ACCOUNT_ID"):
        from .cloudflare import CloudflareLLM
        have["cloudflare"] = CloudflareLLM(cfg)
    if not have:
        raise LLMError("No LLM provider configured: set GEMINI_API_KEY (and optionally CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID)", api_wide=True)
    legacy = bool(cfg.get("gemini.text_models") or cfg.get("cloudflare.text_models"))
    if len(have) == 1 and not cfg.get("llm.text_chain") and legacy:
        only = list(have.values())[0]
        only.req_budget = RequestBudget(int(cfg.get("llm.max_requests_per_run", 0) or 0), _minutes(cfg) * 60)
        return only
    from .cloudflare import ChainLLM
    return ChainLLM(cfg, have)  # type: ignore[return-value]
