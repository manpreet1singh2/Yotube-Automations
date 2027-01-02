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
  In chain mode (`only_model`) every entry except the last usable one gets ONE retry on 503/429/timeout and then hands over (two requests per model
  in an outage, not six); only the last usable entry is patient (up to `gemini.max_retries`).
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
| gemini:gemini-3-flash-preview | 0 | 429/503 at test time; text chain only, never a reviewer |

The tiny test does not separate the models well (all caught the planted year); the order in the config follows the evidence from full-size runs first
(strong Gemini models, then gpt-oss-120b, then the others, lite models last). See "Who may review" below for the reviewer rule.

## Which list is authoritative
`llm.text_chain`, `llm.review_chain`, `llm.fast_chain` in `config/channel.yaml` are the ONLY model lists. The old `gemini.text_models` /
`review_models` / `fast_models` and `cloudflare.text_models` / `review_models` were removed from the config; the code reads them only in a
legacy single-provider setup that has no `llm.text_chain` (tests). With no chain at all the built-in defaults in `wealthdocs/llm/cloudflare.py`
(`DEFAULT_*_CHAIN`, same order as the config) apply. Gemini model discovery (`models.list`) only tells the chain which entries this key cannot call;
it never adds models to the review role.

## Claim check, fail closed
The claim-check reply must be one object `{"unsupported": [...], "checked": [every segment number]}` (`checked` written last). A reply without
the list, without `checked`, with a missing segment number, or with an item that cannot be placed is "not reviewed": it is asked once more, then
the blocking `llm_review_completed` check fails. A flagged sentence is located by its text (NFC, zero-width characters and whitespace
collapsed, case-folded, token-overlap fallback); the reviewer's number is used only when the text is not found. A batch is cached as clean only
after a complete, fully placed reply; flagged verdicts are cached too, with the model that gave them (`reviewed_by` in `qa.json`). Only the
disclaimer line inserted by the code skips the check. Title and description go through it as one extra item, and every number in title,
description, tags and thumbnail text must also be in the narration; otherwise they are rebuilt, then replaced by claim-free ones.
Holistic criteria use the same threshold in every round; `predictions_distinguished` blocks on more than one issue and `revise` removes the named
unhedged sentence (or segment).

## Time budget
`llm.max_minutes_per_run` (default 55, 0 = none) is a wall-clock limit from the creation of the LLM object, next to the request ceiling: when it is
used up, `spend()` raises the same api-wide `LLMError` (the run ends as `Stopped`), and each HTTP timeout is capped to the time left (minimum 10 s).
`log_summary` shows the elapsed minutes.

## Who may review (the reviewer rule)
`llm.review_chain` is a static allow-list taken from the recorded ranking: every entry caught the planted wrong year (2013 for the source's 2023)
in `work/rank.log` (helium x2, both lite models, mistral-small, gpt-oss-120b) or reviewed real full-size drafts in the 2026-12-31 production log,
where the reviewer flagged Hindi years such as "2013, not 2023" (gemini-3.6-flash, gemini-3.8-flash, gemini-4-hydrogen).
`gemini-3-flash-preview` has no such evidence (429/503 in the test) and is NOT in the review chain. The two lite models caught the planted year
in the small test but reviewed full drafts too leniently, so since 2027-01-02 they are NOT reviewers either (they still do the cheap bulk steps).
The review role never falls back to the text chain or to discovered models, and costs no extra quota. If no entry is usable (quota, plan, ceiling),
the call raises an api-wide `LLMError`, the run stops, and a later attempt the same day retries or uses a stored spare script; a script is never
passed or failed by a model that cannot judge. Independently of the model, the
deterministic check `numbers_match_sources` catches a wrong year or amount in code.

## What is used where
- Fact extraction (2 requests for a typical 10-source pack, 3 at most) and hook rewrite: `fast` chain (cheap, lite first).
- Outline, segment writing (two large requests of about 30 segments), extension, metadata (title quality matters): `text` chain.
- Claim check (30 segments per request, every non-disclaimer segment, lessons included) and the holistic review: `review` chain.
- Review answers are cached for the run (per segment and per narration): a review of an unchanged script, such as the final review after the
  voice step, costs no request; after a repair only the changed segments are sent again.
- Grounding: unavailable, never relied on.

## Requests per run (from the code; the 2026-12-31 runs measured 24 requests for one English script with write + 3 reviews + 2 revisions)
Only generation requests count (model discovery is free). One subject attempt:

| Step | Requests |
|---|---|
| write_script: facts 2 (3 max), outline 1, segments 2, metadata 1; extend 0-2, hook rewrite 0-1 | 6 typical (measured offline with 10 sources and a 46-segment plan), 9 worst |
| review: claim check 2 (46 segments, 30 per request) + holistic 1 | 3 (2 for a script of 30 segments or fewer) |
| revise (repair is done in code): extend 0-1, claim check of the new segments 0-1, practical-steps extension 0-2 | 0 typical, 4 worst |
| review after revise: unchanged segments cached, only the changed ones and the holistic review | 1-2 |
| fit_duration after the real audio (extend 0-1 per round, 3 rounds at most) + final review (cached if nothing changed, else 1-2) | 0-5 |

So one subject attempt is about **10 requests when it passes at once, 13-16 with one repair round, 27 in the worst case**, for both kinds and both
languages (the script length is the same 8-10 minutes). Three subject attempts in a run are therefore about 30-50 typically, 80 at the very worst.

Since 2027-01-02 the title and description are fact-checked as well and an incomplete review answer is asked once more, which adds up to about
4 requests to a subject attempt.

Hard ceiling: `llm.max_requests_per_run: 72` (all providers, retries included; one shared `RequestBudget`). Reaching it raises an api-wide `LLMError`, so the
run stops cleanly and the next attempt of the day starts with a fresh budget. `llm.min_requests_per_subject: 22`: `write_script` refuses to START a subject with
fewer requests left (it would die half-way). `llm.max_minutes_per_run: 55` is the same kind of ceiling on time. At most three attempts a day x 72 = 216
requests; the free capacity per day is about 20 + 20 (gemini-3.6 and 3.8) + 35 or more (hydrogen) + 60 or more on each lite model and helium +
Cloudflare's 10,000 neurons (about 25 requests). Writing falls to the weaker models as the strong ones run out; reviewing does not (see the reviewer
rule), so on a day when the reviewers' quota is gone the run stops instead of publishing a weakly reviewed script. Log line per stage and at the end of write/review/revise:
`LLM requests after ...: N of ceiling 72 (by role ..., models ...)` (`ChainLLM.log_summary()`).
Rate limit: `gemini.requests_per_minute: 8` never produced a per-minute 429.
Daily-quota memory (a model whose 429 says PerDay is skipped for 4 hours) lives in the process: a new GitHub run probes each exhausted model once (one
request that Gemini rejects without charging quota). Persisting it would need a file that survives between runs (not possible on a fresh runner without a commit).

## Cloudflare details that are handled
403 "not available on the Workers Free plan" (and 404) mark the model dead for the run and the chain moves on; 401 stops Cloudflare for the run (api-wide for
that entry only); when the reply carries no neuron count the client counts 0.09 neurons per token (conservative), so the budget of 80% of 10,000 stays a hard stop;
`finish_reason: length` is retried once with a doubled output budget; `content: null` with only reasoning, or empty content, skips to the next entry without
api-wide; content returned as a list of parts is joined; chatty JSON (code fences, prose before or after, trailing commas, truncation) is repaired by
`extract_json`, which prefers the longest complete JSON value and closes a truncated one.

## Not possible on the free tier
- Search grounding; Pro-class Gemini models; any guarantee of limits (they change; free-tier prompts may be used by the provider; never send private data).
- Cloudflare beyond 10,000 neurons a day, and the models that need the Paid plan (deepseek, glm).
