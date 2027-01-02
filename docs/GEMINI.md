# AI providers (Gemini first, Cloudflare Workers AI as fallback)

Everything below was observed with the owner's free-tier keys on 2026-12-31 (and docs read the same day). Nothing is paid;
no billing is enabled on either provider. Code: `wealthdocs/llm/` (`client.py` Gemini, `cloudflare.py` Cloudflare and the chain).

## Docs (read 2026-12-31)
- Gemini: https://aistudio.google.com/docs/models , /pricing , /rate-limits , /structured-output (ai.google.dev redirects there).
- Cloudflare Workers AI pricing: https://developers.cloudflare.com/workers-ai/platform/pricing/ . "Our free allocation allows anyone to use a total of
  10,000 Neurons per day at no charge." Past it, "further operations will fail with an error" (Free plan: no overage billing, upgrade is the only way
  on). All limits reset daily at 00:00 UTC. Some models need the Paid plan (the API answers 403 "not available on the Workers Free plan"; the client skips them).

## Free-tier limits actually observed on this key
- Gemini daily limit, from the 429 body: `quotaId GenerateRequestsPerDayPerProjectPerModel-FreeTier`, "limit: 20" requests per day, per model
  (`gemini-3.8-flash`, `gemini-3.6-flash`; the aliases `gemini-3.7-flash` and `gemini-flash-latest` share 3.8's counter, `gemini-3.5-flash` shares 3.6's).
  Lite models (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`) took 60+ requests in a day with no limit message. `gemini-4-hydrogen`, `gemini-4-helium`
  and `gemini-helium` answered on the free tier; a daily limit was not reached (about 35 requests on hydrogen in a day).
- `gemini-2.5-flash` and `gemini-2.5-flash-lite` now answer 404 "no longer available to new users" (they were removed from the config).
- 503 "high demand" is frequent on the flash models and `gemini-3-flash-preview`; latencies of 60-220 s per call occur (thinking models).
  The client falls through to the next model after one retry.
- Search grounding: NOT available. A grounded request answers 429 RESOURCE_EXHAUSTED at once (no quota id). `llm.can_ground` is False; calls fall back to ungrounded.
- Thinking tokens count against `maxOutputTokens` (gemini-3-flash-preview used 10570 thinking tokens against 12000). The client sends
  `thinkingConfig` (`thinkingLevel: low` for Gemini 3/4, `thinkingBudget` for older; dropped per model if rejected) and retries `MAX_TOKENS` with a doubled budget.
- Cloudflare: gpt-oss-120b used about 0.06-0.09 neurons per token: one fact-extraction call (2.2k in, 2.9k out) 268 neurons, one claim check 147 neurons.
  A whole script with review therefore costs roughly 2,000-2,500 neurons; the 8,000-neuron default budget (80% of the free 10,000) covers about three
  scripts. The counter is stored in `work/cloudflare_neurons.json` (resets at 00:00 UTC); on a fresh GitHub runner it starts from zero each run,
  so the budget is per run there and Cloudflare's own hard stop protects the day.
- Cloudflare token: worked on 2026-12-31; on 2027-01-02 it answered 401 "Authentication error" (rotated or revoked?). The client then disables Cloudflare for the run.

## Model chains (one ordered list per role, `llm.*_chain` in `config/channel.yaml`, entries are `provider:model`)
A failing entry (quota, overload, bad JSON, not on the plan, 401) hands over to the next one; out-of-quota entries are skipped without spending a request.
Tiny fixed test (`work/rank.log`; 14 points: Hindi and English 3-segment writing from sourced facts = 5 points each, claim check with a planted wrong year = 4):

| Entry | Score | Notes |
|---|---|---|
| gemini:gemini-3.5-flash-lite | 14 | fast (16 s for all three) but wrote "0 of 13" segments on real-size tasks and reviewed leniently on full drafts |
| gemini:gemini-4-helium | 13 | false positive on the opinion segment; 168 s |
| gemini:gemini-helium | 13 | same; 224 s |
| gemini:gemini-3.1-flash-lite | 13 | same |
| cloudflare:@cf/mistralai/mistral-small-3.1-24b-instruct | 13 | 18 s |
| cloudflare:@cf/meta/llama-3.3-70b-instruct-fp8-fast | 13 | digits dropped in Hindi |
| cloudflare:@cf/meta/llama-4-scout-17b-16e-instruct | 13 | two false positives |
| cloudflare:@cf/openai/gpt-oss-120b | 12 | Latin words in the Hindi test; otherwise solid; 66 s |
| cloudflare:@cf/openai/gpt-oss-20b | 10 | Latin words, source codes instead of publishers, digits changed |
| cloudflare:@cf/google/gemma-4-26b-a4b-it | 0 | empty answers (reasoning used the whole budget) |
| gemini:gemini-3.8-flash, 3.6-flash | not run | out of quota at test time; ranked by earlier full-size runs (good prose, slow, 20 requests/day each) |
| gemini:gemini-4-hydrogen | not run | used by the concurrent full run: good prose, 50-160 s per call |
| gemini:gemini-3-flash-preview | 0 | 429/503 at test time |

The tiny test does not separate the models well (all caught the planted year); the order in the config follows the evidence from full-size runs first
(strong Gemini models, then gpt-oss-120b, then the others, lite models last), and the test decides only who may review: every review-chain entry caught the
planted 2013 (source says 2023). If no review entry is usable the run stops with an api-wide `LLMError` (a later slot retries) instead of judging with nothing.

## What is used where
- Fact extraction, metadata, hook rewrite: `fast` chain (cheap, lite first).
- Outline, segment writing (2-3 large calls), extension: `text` chain.
- Claim check (26 segments per request, every non-disclaimer segment, lessons included) and the holistic review: `review` chain.
- Grounding: unavailable, never relied on.

## Requests per run (measured)
English documentary, 8 sources: write_script 6-14 requests (10 answers incl. retries), review 3-4, revise 0-2. Measured today: 24 HTTP requests and about 1,500 s wall time
for write + three reviews + two revisions, dominated by the slow strong models. Budget per subject: about 12 typical, 25 worst case.
Rate limit: `gemini.requests_per_minute: 8` never produced a per-minute 429.

## Not possible on the free tier
- Search grounding; Pro-class Gemini models; any guarantee of limits (they change; free-tier prompts may be used by the provider; never send private data).
- Cloudflare beyond 10,000 neurons a day, and the models that need the Paid plan (deepseek, glm).
