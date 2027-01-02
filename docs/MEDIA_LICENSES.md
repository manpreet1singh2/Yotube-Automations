# Media sources and licences

Every picture or clip in a video is one of: (1) a licensed file from Wikimedia Commons, (2) optional free stock
(Pexels / Pixabay) for generic b-roll, or (3) a card the channel generates itself with Pillow. Nothing is paid and no
free trial is used. Code: `wealthdocs/visuals/`.

## 1. Wikimedia Commons (no key)

Used for named people, companies, places and events, via the public MediaWiki API with the User-Agent
`wealthdocs/1.0 (YouTube documentary bot)`, one request at a time, spaced out, with backoff on HTTP 429/5xx.

How a file is found: the Wikipedia article's lead image and the images used in the article, plus a Commons search
for the exact name. A file is kept only if its title, description or categories contain every token of the name
(the article's lead image is trusted). If nothing passes, a generated card is shown instead of unrelated stock.
Pictures of a person are never taken from Pexels or Pixabay.

Accepted licences (`visuals.allowed_licenses` in `config/channel.yaml`):

| Accepted | Notes |
|---|---|
| Public domain (PD-*, "Public domain") | No attribution legally required; we credit anyway. |
| CC0 | Same. |
| CC BY (any version) | Attribution required: author, licence, link. |

Always rejected: fair-use / non-free files, CC BY-NC, CC BY-ND, GFDL-only, "Attribution" without a CC version, files
with a `NonFree` flag or a `trademarked` restriction, logos/seals/coins/stamps/maps/posters by title or category,
SVG/GIF/PDF/TIFF, images under 1000 px wide.

**Why CC BY-SA is off by default.** BY-SA requires adaptations to be shared under the same licence. A video is an
adaptation of its pictures and the whole video, including narration and music, could be argued to need BY-SA. That
is unsettled and not worth the risk for a monetised channel. Add `"CC BY-SA"` to `allowed_licenses` only after
deciding to accept that risk.

The licence is read from the Commons `extmetadata` (`LicenseShortName`, `UsageTerms`, `LicenseUrl`, `Artist`,
`Restrictions`, `NonFree`, `Categories`), HTML is stripped from the artist, and large files are fetched as the API's
1920 px thumbnail rendering.

### How relevance and wrong-person safety work (deterministic, tested)

* Sources per named subject: the Wikipedia article's lead image and article images, the subject's own Commons
  category (people: exact category only; companies/places: also up to three useful sub-categories such as
  headquarters, factory, store, skyline), and a Commons search for the exact name.
* **People.** A file is used only when one of these ties it to that person: Commons structured data `depicts`
  (P180) lists their Wikidata id; it is the article's lead image; it sits in their own Commons category; their full name is
  in the file title; or their full name is in the description/categories. A file is refused when structured data
  says it depicts someone else, or when only a category carries the name while the description names other
  people. Titles with "and / with / meets / group" score lower, so solo portraits win.
* **Generic b-roll** (industry/concept): Commons search by `visual_query`; at least two thirds of the query's
  informative words must appear in the title, description or categories, the photo must be landscape, and
  recent (2008+) photos are preferred. After download, pictures that look like text/diagrams/scans (two-tone
  histogram, mostly white page) or are blurry/flat are rejected.
* Always rejected by title: logos, wordmarks, seals, coats of arms, icons, signatures, stamps, coins/banknotes, maps,
  flags, diagrams, charts, infographics, screenshots, posters, covers, scans, documents, paintings/drawings/engravings.
* **Picture-matches-narration rule** (`visuals/relevance.py`, no vision model): a third-party picture stays in a
  segment only if its title/description/categories/depicts tie it to the segment's person or entity, or contain every
  informative word of its `visual_query`. Non-matching pictures are replaced by designed cards. `gather` writes the
  evidence to `visuals/relevance.json`; `visuals.relevance_checks(script, assets)` re-verifies the final list
  (blocking only for wrong-person risk).
* **Logos: decision.** Logos are never used, even when a file is tagged public domain: simple-text logos can be
  free of copyright but are still trademarks, and "unsure" was the stated rule. Companies are shown through
  buildings, products, factories, people and cards.
* **Commons video (WebM/OGV): not used.** The render step passes `media="video"` files straight to ffmpeg, which
  decodes VP8/VP9/Theora, but ffmpeg is not installed on the dev Mac so this could not be tested, and Commons
  clips are mostly low-resolution amateur footage and large originals. Revisit only with a measured benefit.
* Each picture may appear twice in a video (three times only if fewer than 8 usable pictures exist), never closer
  than three segments apart.

## 2. Optional stock: Pexels and Pixabay

Only used when the free API key is set as a secret (`PEXELS_API_KEY`, `PIXABAY_API_KEY`), only for
industry / concept / place b-roll, never for a named person. Short landscape HD clips are preferred, then photos.

Terms checked on 2026-12-31:

* **Pexels** (`pexels.com/api/documentation`, `pexels.com/license`): API is free, key issued instantly, default
  200 requests/hour and 20,000/month. The Pexels licence allows free commercial use and modification without
  attribution. Prohibited: selling unaltered copies, implying endorsement by people or brands shown, trademark use,
  showing identifiable people in a bad light. The API docs ask that applications show a prominent link to Pexels
  and credit photographers where possible, so every Pexels asset carries the photographer and the Pexels page URL
  and the video description should list them. The licence page says nothing specific about YouTube monetisation or
  Content ID.
* **Pixabay** (`pixabay.com/service/license-summary`): free commercial use, attribution not required, modification
  allowed. Prohibited: selling or distributing unmodified files, using recognisable trademarks/logos commercially,
  using identifiable people in a misleading or immoral way. Content ID is not mentioned. The API documentation page
  (`pixabay.com/api/docs`) answered HTTP 429 when fetched, so the API terms were NOT re-verified in this session. From
  earlier knowledge: free key, 100 requests per minute, files must be downloaded rather than hotlinked (we download
  and cache them). Re-check before enabling the key.

## 3. Generated cards

Title, stat, bullet, timeline, section and text cards are drawn locally from the script text with the bundled Noto
fonts (SIL OFL, `assets/fonts/OFL.txt`). No third-party media. Statements that are predictions, possibilities or
opinions carry a visible label (PREDICTION / POSSIBILITY / OPINION, or the Hindi equivalent) so viewers can tell them
from facts.

## How attribution appears

`gather()` fills `author`, `license`, `license_url`, `source_url` (Commons file page) and `provider` on each
`VisualAsset`, and writes `workdir/credits.json` (one entry per distinct source, generated cards excluded). The
publish step puts these in the video description (a "Image credits" list: description, author, licence, link).
Attribution lives in the description, not in the video frames.

## Remaining legal caveats (honest list)

* **Personality / publicity rights.** A free copyright licence does not give permission to use someone's likeness
  commercially in every country. Documentaries about public figures are editorial use and generally fine, but the
  images must illustrate the person factually, never imply endorsement, and never be used in a misleading or
  demeaning way. Commons marks some files with a "personality rights" warning; these are accepted because the use is
  editorial, which is a judgement call and not legal advice.
* **Trademarks.** Company names and buildings appear editorially. Logos are excluded automatically when detected but
  detection is by title/category, so some logo-like images may slip through. Review is by the QA step only.
* **Licence correctness is the uploader's claim.** Commons occasionally hosts wrongly licensed files. We trust the
  metadata; removal requests must be honoured promptly (delete the video or swap the image).
* **Photos of other people in a picture.** Group photos may include people who are not the subject; scoring prefers
  solo portraits but cannot guarantee it.
* **Music/voice** are outside this module.
* **Failure behaviour.** `gather()` never raises for network or media problems and has a time budget
  (`visuals.time_budget_seconds`, default 720); after it, remaining segments get generated cards.
* **Not legal advice.** The channel owner is responsible for the final use. YouTube's own rules (reused content,
  inauthentic content, altered or synthetic content disclosure) still apply.
