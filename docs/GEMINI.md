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
  Lite models (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`) took 60+ requests in a day with no limit message. `gemini-4-hydrogen` answered
  about 35 requests in a day without a limit message.
- `gemini-helium` has the same "limit: 20" a day, and `gemini-4-helium` counts against the SAME counter: its 429 names `model: gemini-helium`
  (measured 2027-01-02). The two helium entries together are 20 requests a day, not 40. The body also says when the day ends ("Please retry in
  19h22m" at 12:50 UTC, so the counters reset at about 08:00 UTC, 13:30 India time). Enforcement is not exact: a request now and then still
  passes after the limit message, which is not something to plan with.
- `gemini-2.5-flash` and `gemini-2.5-flash-lite` now answer 404 "no longer available to new users" (they were removed from the config).
- 503 "high demand" is frequent on the flash models and `gemini-3-flash-preview`; latencies of 60-220 s per call occur (thinking models).
  In chain mode (`only_model`) every entry except the last usable one gets ONE retry on 503/429/timeout and then hands over (two requests per model
  in an outage, not six); only the last usable entry is patient (up to `gemini.max_retries`).
- Search grounding: NOT available. A grounded request answers 429 RESOURCE_EXHAUSTED at once (no quota id). `llm.can_ground` is False; calls fall back to ungrounded.
- Thinking tokens count against `maxOutputTokens` (gemini-3-flash-preview used 10570 thinking tokens against 12000). The client sends
  `thinkingConfig` (`thinkingLevel` for Gemini 3/4: `low` for writing, `medium` for reviewing; `minimal` for Gemma; `thinkingBudget` for older models; dropped per model if rejected) and retries `MAX_TOKENS` with a doubled budget.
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
`llm.text_chain`, `llm.review_chain`, `llm.fast_chain` and `llm.light_review_chain` (the backup reviewers, see "Light reviewers") in `config/channel.yaml` are the ONLY model lists. The old `gemini.text_models` /
`review_models` / `fast_models` and `cloudflare.text_models` / `review_models` were removed from the config; the code reads them only in a
legacy single-provider setup that has no `llm.text_chain` (tests). With no chain at all the built-in defaults in `wealthdocs/llm/cloudflare.py`
(`DEFAULT_*_CHAIN`, same order as the config) apply. Gemini model discovery (`models.list`) only tells the chain which entries this key cannot call;
it never adds models to the review role.

## Claim check, fail closed
The claim-check reply must be one object `{"unsupported": [...], "checked": [every segment number]}` (`checked` written last). A reply without
the list, without `checked`, with a missing segment number, or with an item that cannot be placed is "not reviewed": it is asked once more, then
the blocking `llm_review_completed` check fails. A flagged sentence is located by its text (NFC, zero-width characters and whitespace
collapsed, case-folded, token-overlap fallback); the reviewer's number is used only when the text is not found. A batch is cached as clean only
after a complete, fully placed reply; flagged verdicts are cached too, with the model that gave them (`reviewed_by` in `qa.json`). Only three kinds of text written by the
program itself, word for word, skip the AI check because they state no fact: the spoken disclaimer line, the neutral line that replaces a hook or conclusion that
could not be kept, and the plain fallback title and description (all fixed non-AI checks still apply; anything else, even one changed character, is checked in full).
The prompt also tells the reviewer that a question to the viewer or a transition is not a claim. Title and description go through it as one extra item, and every number in title,
description, tags and thumbnail text must also be in the narration; otherwise they are rebuilt, then replaced by claim-free ones.
Holistic criteria use the same threshold in every round (`writing.holistic_block_above` in `config/channel.yaml`, default 3: a matter-of-taste criterion blocks only above that many concrete issues; unsupported facts always block); `predictions_distinguished` blocks on more than one issue and `revise` removes the named
unhedged sentence (or segment).

## Repair rounds
A script that fails its review is repaired in code and reviewed again, up to `writing.max_revisions` times (default 3). The first repair cuts single sentences the reviewer
called unsupported and fixes what fails the fixed rules. A second or third repair is strict: every segment the reviewer still objects to is removed as a whole, and a
title or description that failed the fact check again is replaced by a plain claim-free one written by code. Every round ends with a full review, so nothing is published
without passing review. A round costs about 2-6 requests (verdicts on unchanged text are remembered), far less than a new subject (about 20). If a repair changes nothing,
or too little is left (fewer than 30 segments or under 70% of the target words), the subject is rejected. Why: in the first production days 18 subjects were rejected,
mostly because the second review raised one new objection after the single allowed repair, which wasted the day's small free quota.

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
The review role never falls back to the text chain or to discovered models, and costs no extra quota. `llm.review_chain` remains the allow-list of
the strong reviewers. Since 2027-01-02 there is a second, separate allow-list, `llm.light_review_chain` (see "Light reviewers" below): it is
qualified only by the reviewer exam recorded there, and it may do only the sentence-by-sentence evidence check, never the normal claim check.
If no entry of `llm.review_chain` is usable because the whole API cannot answer (daily quota gone, outage; not the run's own request ceiling),
the light reviewers take over. Only if none is configured or usable either (or the run's own ceiling is reached), the call raises an api-wide
`LLMError`, the run stops, and a later attempt the same day retries or uses a stored spare script; a script is never passed or failed by a model
that cannot judge. Independently of the model, the
deterministic check `numbers_match_sources` catches a wrong year or amount in code.

## Light reviewers (backup when no strong reviewer is usable)
Why: the strong reviewers share small free daily quotas (about 95 review requests a day in total). On 2027-01-02 every strong reviewer was out of
quota by the afternoon and the Cloudflare token was refused, so a finished script could not be reviewed and nothing could be published.

What it is: `llm.light_review_chain` in `config/channel.yaml` is a second, separate list of `provider:model` entries (role name `light_review`).
Today it has one entry, `gemini:gemma-4-26b-a4b-it`, which has its own free quota. The code (`wealthdocs/writing/engine.py`, `_to_light`) asks it
ONLY when no entry of `llm.review_chain` is usable because the whole API failed (quota gone or outage); it is not asked when the run's own request
ceiling is reached. The list is never filled from defaults (`ChainLLM.chain` in `wealthdocs/llm/cloudflare.py`); an empty list switches the
fallback off, and the old behaviour returns (the run stops and a later attempt retries).

What it is asked. A light reviewer never gets the normal claim check ("list what is unsupported"), because it is too lenient with it (exam below).
It gets the sentence-by-sentence evidence check (`_evidence_check`, prompt `wealthdocs/writing/prompts/review_evidence.txt`), `EVIDENCE_BATCH` = 8
segments per request. Every sentence gets its own id and must receive one verdict: "supported" with a quote copied from the sources, "unsupported"
with the problem, or "no_claim". The code then looks every quote up in the text of the cited sources (`_quote_in`): at least 80 percent of the
quote's words must stand together in one stretch of the text, and every number of the quote must be among them. A quote made of two passages is
accepted only if each piece stands in the sources. A sentence counts as unsupported when the reviewer says so, when its quote is not in the
sources, or when "no_claim" is given to a sentence that contains a figure. A reply that leaves a sentence out is asked for once more and then the
review counts as not completed (fail closed), exactly like the normal claim check.

The overall review (story flow, usefulness, filler, predictions) also falls back to the light reviewers (`_overall_json`), with the normal prompt.
This part is weaker with a light reviewer: in the exam it passed flow, usefulness and filler on a draft where the strong reviewers had
objections. The fact check is the part that was hardened.

Waiting and spacing. With light reviewers configured, a strong-reviewer overload is not waited out for the claim check (the light ones take over
at once); the overall review still waits as before (`llm.overload_wait_seconds`). Calls to light reviewers are spaced
`llm.light_review_gap_seconds` (25) apart, because Gemma answers under a per-minute limit and a refused try still counts against
`llm.max_requests_per_run`. A review of a 46-segment script by the light reviewer takes 7 answers (6 evidence batches and the overall review)
instead of 3, and 5 to 8 minutes in the exam.

Gemma facts measured on 2027-01-02:
- It accepts only two reasoning ("thinking") levels, "minimal" and "high". Thinking budgets and the other levels are refused with HTTP 400. Left at
  its default ("high") it spent the whole output budget on reasoning (8000 thought tokens, 340 seconds, no answer), so the client
  (`_thinking` in `wealthdocs/llm/client.py`) sends "minimal" for every model whose name contains "gemma".
- `gemma-4-31b-it` answered only HTTP 503 (overloaded) that day and is in no chain.
- Other models the key lists but that cannot be used on the free plan that day: `gemini-4-carbon`, `gemini-4-neon`, `gemini-3.1-pro-preview`,
  `gemini-pro-latest` (HTTP 429 at the first request), `gemini-4-argon`, `gemini-2.5-pro` (HTTP 404).
- Gemma's own daily limit is not known: no daily-limit answer was seen after about 60 requests.

The reviewer exam (2027-01-02), which qualifies the light reviewer. Material: a real 46-segment English draft (Jensen Huang documentary) and a
real 44-segment Hindi draft, both written by an LLM from real source packs, with the strong reviewers' recorded verdicts. Seven errors were planted
in segments the strong reviewer had accepted (wrong year, wrong figure, wrong name or place, invented event, invented statement). Result files are
in `work/reviewer-exam/` (git-ignored working folder; the exam scripts were one-off and are not kept). Results for `gemma-4-26b-a4b-it`:

| Draft and question | Batch | Planted errors caught | Real faults found (strong reviewer's) | Other flags |
|---|---|---|---|---|
| English, normal claim check ("list what is unsupported") | 30 segments | 6 of 7 (missed the invented statement) | 2 of 6 | 4 |
| English, normal claim check | 8 segments | 6 of 7 | 2 of 6 | 6 |
| English, sentence-by-sentence evidence check (prototype) | 8 segments | 7 of 7 | 5 of 6 | 0 (from the model's verdicts) |
| English, the same check through the project's own code path (strong reviewer out of quota, fallback to light) | 8 segments | 7 of 7 | 5 of 6 | 4 (see below) |
| Hindi, sentence-by-sentence evidence check (prototype) | 8 segments | 6 of 7 | see below | 5 (see below) |

- Normal claim check: too lenient. Smaller batches alone do not help (rows 1 and 2), so the question had to change.
- Code path, English: of the 4 other flags, one was a fair objection and three were genuine quotes that the first version of the quote lookup did
  not find, because the model had joined two passages without dots. The lookup was corrected for that afterwards (`_quote_pieces`, `_quote_in`).
- Hindi: the missed error was a number written in Hindi words (484 for the source's 384). The 5 other flags were mostly fair; two caught a garbled
  publisher name that the strong reviewer had missed. The one real fault on record for that draft was a remark about the spoken disclaimer, which
  today's rules no longer count as a fault, so there is no real-fault score for it.
- Each full review of a 46-segment script by the light reviewer took 7 answers and 5 to 8 minutes, because of the per-minute limit and HTTP 503
  answers.

Tests: `tests/test_light_review.py` (offline).

## What is used where
- Fact extraction (2 requests for a typical 10-source pack, 3 at most) and hook rewrite: `fast` chain (cheap, lite first).
- Outline, segment writing (two large requests of about 30 segments), extension, metadata (title quality matters): `text` chain.
- Claim check (30 segments per request, every non-disclaimer segment, lessons included) and the holistic review: `review` chain. When none of it is
  usable, the `light_review` chain does both (see "Light reviewers").
- Review answers are cached for the run (per segment and per narration): a review of an unchanged script costs no request. The final review after the voice step
  that fails gets one strict repair: the script is spoken again, must still measure 8 to 10 minutes and is reviewed again (a stored spare script is never rewritten this way); after a repair only the changed segments are sent again.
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

So one subject attempt is about **10 requests when it passes at once, 13-16 with one repair round (up to `writing.max_revisions` rounds of about 2-6 each), 27 in the worst case**, for both kinds and both
languages (the script length is the same 8-10 minutes). Three subject attempts in a run are therefore about 30-50 typically, 80 at the very worst.
These totals were not recalculated for the added title check. They also assume strong reviewers: a review by the light reviewer costs 7 answers for a
46-segment script instead of 3.

Since 2027-01-02 the title and description are fact-checked as well and an incomplete review answer is asked once more, which adds up to about
4 requests to a subject attempt.

Hard ceiling: `llm.max_requests_per_run: 72` (all providers, retries included; one shared `RequestBudget`). Reaching it raises an api-wide `LLMError`, so the
run stops cleanly and the next attempt of the day starts with a fresh budget. `llm.min_requests_per_subject: 22`: `write_script` refuses to START a subject with
fewer requests left (it would die half-way). `llm.max_minutes_per_run: 55` is the same kind of ceiling on time. At most three attempts a day x 72 = 216
requests; the free capacity per day is about 20 + 20 (gemini-3.6 and 3.8) + 35 or more (hydrogen) + 20 (the two helium names together) + 60 or more
on each lite model + Cloudflare's 10,000 neurons (about 25 requests). Of these only about 95 requests a day are on the strong models that may review (the light reviewer has its own quota on top). Writing falls to the weaker models as the strong ones run out; reviewing does not (see the reviewer
rule), so on a day when the strong reviewers' quota is gone the light reviewers take over with the sentence-by-sentence evidence check, and only when they cannot answer either does the run stop. An unreviewed script is never published. Log line per stage and at the end of write/review/revise:
`LLM requests after ...: N of ceiling 72 (by role ..., models ...)` (`ChainLLM.log_summary()`).
Rate limit: `gemini.requests_per_minute: 8` never produced a per-minute 429.
Overload is not the same as no quota. A 503 or a time-out cools a model down for five minutes. On 2027-01-02 a run wrote a full script and then
stopped with "No model in the review chain is usable right now": every reviewer was either out of daily quota or cooling down after a 503 two
minutes earlier, and the same models answered again a few minutes later. Since then the chain waits (`llm.overload_wait_seconds: 600`): when every
entry that could still answer in this run is cooling down, the call sleeps until the first one is back and tries again, with at most 600 seconds
of sleep per call and one extra pass per entry, and never past the run's time ceiling. A daily quota that is gone and a rejected token are not
waited for.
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
