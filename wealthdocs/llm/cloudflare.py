"""Cloudflare Workers AI fallback (OpenAI-compatible chat endpoint). Free plan only: 10,000 neurons a day,
hard stop (calls fail, nothing is billed), reset 00:00 UTC. Never a reason to upgrade: a 403 'not available on the
Workers Free plan' just skips that model."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests

from .client import LLMError, extract_json

log = logging.getLogger("wealthdocs.llm")
USER_AGENT = "wealthdocs/1.0 (YouTube documentary bot)"
FREE_NEURONS_PER_DAY = 10000


class _Skip(Exception):
    """Try the next Cloudflare model."""
    def __init__(self, msg: str, specific: bool = False, stop_day: bool = False):
        super().__init__(msg)
        self.specific = specific
        self.stop_day = stop_day


class CloudflareLLM:
    can_ground = False

    def __init__(self, cfg: Any, token: Optional[str] = None, account: Optional[str] = None,
                 sleep: Callable[[float], None] = time.sleep):
        token = token or cfg.secret("CLOUDFLARE_API_TOKEN")
        account = account or cfg.secret("CLOUDFLARE_ACCOUNT_ID")
        if not token or not account:
            raise LLMError("Cloudflare credentials are not set", api_wide=True)
        self._token, self._account = token, account
        self.cfg = cfg
        self._sleep = sleep
        free = int(cfg.get("cloudflare.free_neurons_per_day", FREE_NEURONS_PER_DAY))
        self.budget = int(free * float(cfg.get("cloudflare.budget_fraction", 0.8)))
        self.neurons = 0.0
        self.requests_made = 0
        self.calls = []  # type: List[Dict[str, Any]]
        self._dead = set()  # type: set
        self._stopped = False
        self._state_file = Path(getattr(cfg, "root", ".")) / "work" / "cloudflare_neurons.json"
        self.debug_dir = Path(getattr(cfg, "root", ".")) / "work" / "debug"
        self.last_raw = ""
        self.neurons += self._load_today()
        self._started_at = self.neurons

    # -- budget
    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime())  # the allocation resets at 00:00 UTC

    def _load_today(self) -> float:
        try:
            data = json.loads(self._state_file.read_text())
            return float(data.get("neurons", 0)) if data.get("date") == self._today() else 0.0
        except (OSError, ValueError):
            return 0.0

    def _save(self) -> None:
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps({"date": self._today(), "neurons": round(self.neurons, 1)}))
        except OSError:
            pass

    @property
    def available(self) -> bool:
        return not self._stopped and self.neurons < self.budget

    def summary(self) -> Dict[str, Any]:
        return {"requests": self.requests_made, "neurons_this_run": round(self.neurons - self._started_at, 1),
                "neurons_today": round(self.neurons, 1), "budget": self.budget}

    def _clean(self, text: Any) -> str:
        return str(text).replace(self._token, "***").replace(self._account, "***")

    # -- models
    def usable(self, model: str) -> bool:
        return self.available and model not in self._dead

    def models_for(self, role: str) -> List[str]:
        key = "review_models" if role == "review" else "text_models"
        models = list(self.cfg.get("cloudflare." + key, []) or []) or list(self.cfg.get("cloudflare.text_models", []) or [])
        return [m for m in models if m not in self._dead]

    # -- call
    def _chat(self, model: str, messages: list, temperature: float, max_tokens: int) -> str:
        url = "https://api.cloudflare.com/client/v4/accounts/%s/ai/v1/chat/completions" % self._account
        headers = {"Authorization": "Bearer " + self._token, "Content-Type": "application/json", "User-Agent": USER_AGENT}
        body = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        delay = 2.0
        for attempt in range(3):
            self.requests_made += 1
            started = time.monotonic()
            try:
                resp = requests.request("POST", url, headers=headers, json=body, timeout=150)
            except requests.RequestException as exc:
                if attempt >= 1:
                    raise _Skip("network error %s" % type(exc).__name__)
                self._sleep(delay)
                continue
            try:
                data = resp.json()
            except ValueError:
                data = {}
            if resp.status_code == 200:
                usage = data.get("usage") or {}
                header = resp.headers.get("cf-ai-neurons") if getattr(resp, "headers", None) else None
                try:
                    used = float(header if header is not None else usage.get("neurons", 0) or 0)
                except (TypeError, ValueError):
                    used = 0.0
                self.neurons += used
                self._save()
                info = {"model": model, "neurons": used, "prompt_tokens": usage.get("prompt_tokens", 0),
                        "output_tokens": usage.get("completion_tokens", 0), "seconds": round(time.monotonic() - started, 1)}
                self.calls.append(info)
                log.info("cloudflare model=%s neurons=%s in=%s out=%s %.1fs (today %d/%d)", model, used, info["prompt_tokens"],
                         info["output_tokens"], info["seconds"], self.neurons, self.budget)
                msg = ((data.get("choices") or [{}])[0].get("message") or {})
                text = msg.get("content") or ""
                if not str(text).strip():
                    raise _Skip("empty answer (reasoning used the whole token budget?)", specific=True)
                return str(text)
            errs = data.get("errors") or []
            detail = self._clean(json.dumps(errs)[:300]) if errs else self._clean(data.get("error", ""))[:300]
            low = detail.lower()
            if resp.status_code in (401,):
                self._stopped = True  # a rejected token is rejected for every model: stop using Cloudflare this run
                raise LLMError("Cloudflare rejected the token", api_wide=True)
            if resp.status_code == 403 or "not available on the workers free plan" in low:
                self._dead.add(model)
                raise _Skip("model not on the free plan")
            if "neuron" in low and ("limit" in low or "exceed" in low or "allocation" in low) or resp.status_code == 402:
                self._stopped = True
                raise _Skip("daily free allocation used up", stop_day=True)
            if resp.status_code == 404:
                self._dead.add(model)
                raise _Skip("model not found")
            if resp.status_code in (429, 500, 502, 503, 504):
                if attempt >= 1:
                    raise _Skip("HTTP %d" % resp.status_code)
                self._sleep(delay)
                delay *= 2
                continue
            raise _Skip("HTTP %d %s" % (resp.status_code, detail[:120]), specific=resp.status_code == 400)
        raise _Skip("failed")

    def _generate(self, prompt: str, system: Optional[str], role: str, temperature: float, max_tokens: int,
                  only_model: Optional[str] = None) -> str:
        if not self.available:
            raise LLMError("Cloudflare free allocation exhausted for today (%d of %d neurons)" % (self.neurons, self.budget), api_wide=True)
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        errors, specific_only = [], True
        for model in ([only_model] if only_model else self.models_for(role)):
            if not self.available:
                break
            try:
                text = self._chat(model, messages, temperature, max_tokens)
                self.last_raw = text
                return text
            except _Skip as exc:
                errors.append("%s: %s" % (model, exc))
                specific_only = specific_only and exc.specific
                if exc.stop_day:
                    break
        raise LLMError("All Cloudflare models failed. " + " | ".join(errors)[-500:], api_wide=not (specific_only and errors))

    def text(self, prompt: str, *, system: Optional[str] = None, role: str = "text", grounded: bool = False,
             temperature: float = 0.4, max_output_tokens: int = 8192, only_model: Optional[str] = None, **_: Any) -> str:
        return self._generate(prompt, system, role, temperature, max_output_tokens, only_model).strip()

    def json(self, prompt: str, *, system: Optional[str] = None, schema: Optional[dict] = None, role: str = "text",
             grounded: bool = False, temperature: float = 0.4, max_output_tokens: int = 8192, label: str = "json", only_model: Optional[str] = None, **_: Any) -> Any:
        ask = prompt + "\n\nReply with ONLY valid JSON: no code fences, no commentary before or after."
        raw = self._generate(ask, system, role, temperature, max_output_tokens, only_model)
        try:
            return extract_json(raw)
        except ValueError:
            pass
        raw = self._generate(ask + "\nYour previous reply was not valid JSON; reply again with only the JSON.", system, role,
                             min(temperature, 0.2), max_output_tokens, only_model)
        try:
            return extract_json(raw)
        except ValueError as exc:
            self.save_debug(label + "-invalid-json", prompt, raw, "Cloudflare reply was not valid JSON")
            raise LLMError("Cloudflare did not return valid JSON after a retry: %s" % exc, api_wide=False)

    def save_debug(self, label: str, prompt: str, raw: Any, note: str = "") -> Optional[Path]:
        try:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            path = self.debug_dir / ("%s-cf-%s.txt" % (time.strftime("%H%M%S"), "".join(c if c.isalnum() else "_" for c in label.lower())))
            path.write_text(self._clean("NOTE: %s\n\n=== PROMPT ===\n%s\n\n=== RAW REPLY ===\n%s\n" % (note, prompt, raw)), encoding="utf-8")
            return path
        except OSError:
            return None


class ChainLLM:
    """One ordered list of 'provider:model' per role, best first. A model that fails (quota, overload, bad JSON,
    not on the plan) hands over to the next entry; entries that are out of quota are skipped until their cool-down ends."""

    def __init__(self, cfg: Any, providers: Dict[str, Any], clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg
        self.providers = providers
        self._clock = clock
        self._cool = {}  # type: Dict[str, float]

    def chain(self, role: str) -> List[Any]:
        key = {"review": "llm.review_chain", "fast": "llm.fast_chain"}.get(role, "llm.text_chain")
        raw = list(self.cfg.get(key, []) or []) or list(self.cfg.get("llm.text_chain", []) or [])
        out = []
        for entry in raw:
            prov, _, model = str(entry).partition(":")
            if prov in self.providers and model:
                out.append((prov, model))
        if not out:  # no chain configured: each provider's own list, Gemini first
            for prov, p in self.providers.items():
                for m in p.models_for(role):
                    out.append((prov, m))
        return out

    @property
    def primary(self) -> Any:
        return next(iter(self.providers.values()))

    @property
    def can_ground(self) -> bool:
        g = self.providers.get("gemini")
        return bool(g.can_ground) if g else False

    @property
    def requests_made(self) -> int:
        return sum(int(getattr(p, "requests_made", 0)) for p in self.providers.values())

    @property
    def calls(self) -> list:
        return [c for p in self.providers.values() for c in getattr(p, "calls", [])]

    @property
    def debug_dir(self) -> Path:
        return self.primary.debug_dir

    @debug_dir.setter
    def debug_dir(self, value: Path) -> None:
        for p in self.providers.values():
            p.debug_dir = value

    @property
    def model_names(self) -> Dict[str, str]:
        return {r: "%s:%s" % (self.chain(r)[0] if self.chain(r) else ("?", "?")) for r in ("text", "review")}

    def save_debug(self, *a: Any, **k: Any) -> Any:
        return self.primary.save_debug(*a, **k)

    def summary(self) -> Dict[str, Any]:
        out = {"requests": self.requests_made}  # type: Dict[str, Any]
        for name, p in self.providers.items():
            out[name] = p.summary()
        return out

    def _run(self, method: str, role: str, *args: Any, **kwargs: Any) -> Any:
        entries = self.chain(role)
        now = self._clock()
        errors = []  # type: List[str]
        all_wide = True
        tried = 0
        for prov, model in entries:
            p = self.providers[prov]
            if self._cool.get("%s:%s" % (prov, model), 0) > now or not p.usable(model):
                continue  # out of quota, not on this plan, or not offered to this key: skip without spending a request
            tried += 1
            try:
                return getattr(p, method)(*args, role=role, only_model=model, **kwargs)
            except LLMError as exc:
                errors.append("%s:%s: %s" % (prov, model, str(exc)[:100]))
                all_wide = all_wide and exc.api_wide
                if exc.api_wide:
                    self._cool["%s:%s" % (prov, model)] = self._clock() + 300
                log.warning("%s:%s failed (%s); trying the next entry", prov, model, str(exc)[:90])
        if not tried:
            raise LLMError("No model in the %s chain is usable right now" % role, api_wide=True)
        raise LLMError("Every model in the %s chain failed: %s" % (role, " | ".join(errors)[-600:]), api_wide=all_wide)

    def json(self, prompt: str, *, role: str = "text", **kwargs: Any) -> Any:
        return self._run("json", role, prompt, **kwargs)

    def text(self, prompt: str, *, role: str = "text", **kwargs: Any) -> str:
        return self._run("text", role, prompt, **kwargs)
