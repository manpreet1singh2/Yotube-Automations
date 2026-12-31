# Gemini usage

Checked 2026-12-31 against the official docs (ai.google.dev pages now redirect to aistudio.google.com/docs):
- Models: https://aistudio.google.com/docs/models
- Pricing / free tier: https://aistudio.google.com/docs/pricing
- Rate limits: https://aistudio.google.com/docs/rate-limits (per project; the live per-project numbers are in the AI Studio rate-limit dashboard, https://aistudio.google.com/rate-limit)
- Structured output: https://aistudio.google.com/docs/structured-output

The docs were read through a page summariser, and no live key was available, so nothing below was confirmed by a real call. The client verifies everything at run time (`models.list`, grounding probe).

## What the docs said (2026-12-31)
- Free-tier text models (input and output free): `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-3-flash-preview`, `gemini-2.5-flash-lite`, plus `gemini-helium` and `gemini-4-hydrogen`. Not free: `gemini-4-carbon`, `gemini-4-neon`, `gemini-3.1-pro-preview`.
- Deprecated or shut down: `gemini-2.5-flash` (routes to `gemini-3.5-flash-lite`), `gemini-2.5-pro`, `gemini-2.0-flash`, `gemini-2.0-flash-lite`. `gemini-flash-latest` is an alias that moves with new releases.
- The rate-limit page lists exact free numbers only for live/transcribe/"decision" models. For text models the per-project RPM/TPM/RPD must be read from the dashboard; the client therefore assumes only `gemini.requests_per_minute` (8) and handles 429s.
- Grounding with Google Search is free only on `gemini-2.5-flash-lite` (up to 500 requests per day, shared with its Flash RPD); other free text models list it as unavailable. Combining structured output with search needs Gemini 3/4 models (preview).
- Free TTS (owned by the audio module): `gemini-3.8-flash-tts`, `gemini-3.8-flash-lite-tts`, `gemini-3.1-flash-tts-preview`.
- The newest docs show a new "Interactions" endpoint. This project uses `generateContent` (v1beta), which `models.list` advertises per model via `supportedGenerationMethods`. If Google ever removes it from that list, discovery finds no usable model and the run stops with a clear `LLMError`.

## How the client works (`wealthdocs/llm/`)
- Plain `requests`; key only in the `x-goog-api-key` header; error texts are scrubbed of the key.
- Start-up: `models.list` (once), keep models with `generateContent`; role "text"/"review" take the configured list in order, then any other free-looking "flash" model (stable before preview, lite last; tts/image/live excluded) as a fallback. If `models.list` fails, the configured names are used unverified.
- Rate limit: at most `requests_per_minute` request starts per minute. Retries on 429/500/502/503/504 with exponential backoff, honouring `Retry-After` / `retryDelay` hints. A daily-quota 429 (or hint over 90 s) or a 404 moves to the next model. All models failed: `LLMError`.
- JSON: `responseMimeType=application/json` plus `responseSchema` when a schema is given (dropped automatically if the model rejects it), robust extraction/repair, one re-ask on invalid JSON.
- Grounding: `grounded=True` adds the `google_search` tool only if `gemini.use_search_grounding` is true and it has not been refused. A refusal (400/403, or quota error on the first grounded call) sets `can_ground=False` and the call is repeated ungrounded. `llm.can_ground` is True only after a grounded call really succeeded; reading it first sends one tiny probe. Grounded calls do not use JSON mode (the prompt asks for JSON and the reply is parsed).
- `cfg.mock`: `MockLLM`, no network; the writing module uses built-in fixture scripts.

## Requests per daily run (live)
| Step | Requests |
|---|---|
| models.list | 1 |
| Topic selection and research helpers (other module) | about 2-4 |
| Fact extraction (one per about 14,000 characters of sources, max 8) | 2-5 |
| Outline | 1 |
| Segment writing (batches of about 12 segments) | 4-5 |
| Metadata | 1 |
| Review: claim check (14 segments per request) + overall review | 4 |
| Revise (if needed) + re-review | 0-6 |
| Fit duration (up to 3 rounds) + final review | 0-12 |
| Total | about 20-30 normal, under 50 worst case |

At 8 requests a minute a normal run takes about 4 minutes of API time. Token use is a few hundred thousand tokens per run, well inside typical free limits, and source text is chunked so no request is large.

## Not possible on the free tier
- Search grounding on most models (only `gemini-2.5-flash-lite`, 500/day); the pipeline works without it.
- Pro-class models (`gemini-3.1-pro-preview`, `gemini-4-carbon`, `gemini-4-neon`).
- Any guarantee of rate limits: free-tier quotas change, are per project, and free-tier data may be used by Google to improve products. Never put private data in prompts.
- Paid features: no billing is enabled, and none of the code paths need it.
