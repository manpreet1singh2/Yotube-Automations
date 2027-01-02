# Media sources and licences

Every picture or clip in a video is one of: (1) a licensed photo or video clip from Wikimedia Commons, (2) a photo from
Openverse (generic b-roll only), (3) optional free stock (Pexels / Pixabay) for generic b-roll, or (4) a card the
channel generates itself with Pillow. Nothing is paid and no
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
* Each picture or clip appears at most twice in a video (a clip once when four or more clips exist), never closer
  than three segments apart; a small pool gets designed cards, not a third showing.
* **Entities only count when the segment is about them.** For non-person segments a picture tied to a named entity
  is used only if the entity is in the segment's own `visual_query` and the file is its lead image, in its own
  category, or names it in the file title (an "AMD" chip photo no longer illustrates a "Department of Justice
  building" segment). B-roll that is a portrait, speech, election/party/military photo, map or chart is refused unless
  it also matches the query (event segments may show people).

## 1b. Wikimedia Commons video (no key)

Moving b-roll for industry / concept / place / event / company segments, never for a named person. Found with the
same MediaWiki API (`generator=search ... filetype:video`, `prop=videoinfo` with `derivatives`). The multi-gigabyte
original is never fetched: we pick the transcoded 1080p (else 720p) WebM derivative and download only its first
seconds with an HTTP Range request (`visuals.video.clip_seconds`, default 12 s), then cut it with ffmpeg stream-copy
into a muted clip, check that ffprobe can read it and that it decodes. Caps (`visuals.video` in `channel.yaml`):
60 MB per clip, 300 MB per run, 12 clips per run. Same licence filter as photos (Public domain / CC0 / CC BY), same
attribution. Accepted only if: at least 4 s long, source at least 720p and landscape, the words of the query are all
in the title/description/categories (title carries one). Refused by metadata: screen recordings, slideshows, lectures,
talks, interviews, presentations, animations/simulations/CGI, clips with subtitles or captions, trailers, logos,
gameplay, CCTV, vlogs, and anything naming a CEO/president/actor etc. The metadata cannot prove that a clip has no
burned-in text; the category and title words above are the only signal, so some such clips may slip through.

## 1c. Openverse (keyless, optional registered key)

Openverse (`api.openverse.org`, run by WordPress.org) is a search index of openly licensed images. Terms read from the
API schema/authentication notes and live response headers on 2027-01-02:

* **Anonymous use is allowed but tiny:** `x-ratelimit-limit-anon_search: 10/day` per IP (plus 100/min and 1000/day on
  other calls), 20 results per page. The docs describe it as "a few searches a day to try out the API". After the
  tenth search the API answers HTTP 429 with a `Retry-After` of about 24 h. About 40 queries a day are therefore NOT
  possible anonymously, and a GitHub Actions runner shares its address with others, so even ten may not be free.
* **Registration is free** (POST `/v1/auth_tokens/register/` with an application name, description and e-mail, then
  verify the e-mail) and gives a client id and secret; registered applications "are automatically granted higher
  limits" (the exact numbers are not published; more are available on request). It must be done from a normal
  computer: registering from a server behind Cloudflare may get a 403 challenge.
* Optional secrets: `OPENVERSE_CLIENT_ID` and `OPENVERSE_CLIENT_SECRET`. With them the code gets an OAuth2
  client-credentials token and allows `visuals.openverse.max_queries` (40) searches per run; without them it makes at
  most `visuals.openverse.anonymous_max_queries` (8), reads the `x-ratelimit-available-anon_search` header and stops at
  zero. Any 429/401/403 or three failed calls disable Openverse for the rest of the run, silently. Nothing paid.
* Openverse asks for no specific attribution text, but every record carries creator, licence, licence URL and the
  original landing page; we store them on the `VisualAsset` and in `credits.json`, so they reach the description.
  Openverse itself says it "cannot make any claims about the accuracy of license information".
* **Sources used** (`visuals.openverse.sources`, default): `wordpress` (WordPress Photo Directory: CC0, submissions are
  moderated, files 2048 px), `justtakeitfree` and `nappy` (CC0 stock sites), `nypl` and the Smithsonian collections
  (public domain / CC0 museum and archive holdings; historical, good for documentary events). **Excluded:**
  `wikimedia` (Commons is already a provider, including its mirrors), `flickr` and `nasa` (Openverse serves Flickr
  files at 1024 px, below our 1600 px minimum, and Flickr licences are uploader-declared and often washed), `rawpixel`
  (previews of 1024-1300 px), `stocksnap` (960 px thumbnails), `wellcome_collection` (medical images, the wrong-picture
  class we saw before), `inaturalist`, `sketchfab`, `thingiverse`, `svgsilh`, `phylopic` (not photos of business
  subjects).
* Requested licences come from `visuals.allowed_licenses` only (`cc0`, `pdm`, `by`; `by-sa` only if listed); `mature=false`.
  Because live tests showed that server-side `category`/`aspect_ratio` filters drop results with incomplete
  metadata (five such queries returned nothing), size, orientation and category are checked client-side: at least 1600 px
  wide (and, when the file name states its real size, as served), landscape (ratio 1.15+), a photograph (not
  illustration/digitised artwork), no sensitivity flags, no logo/document/poster/text/cartoon words, no watermark or
  stock-preview words (Shutterstock, Getty, "preview", "sample"...), CC BY only with a named creator. After download the
  existing quality filter rejects text-like, flat or mostly white images and the real width must be at least 1600.
* Relevance: only the contributor's own title and tags count (machine-generated tags with an accuracy score are
  ignored); every informative word of the `visual_query` must be present and the title must carry one. Never used for a
  named person, and the same picture/people/politics filter as Commons applies.

## Residual risk of the new sources

* A licence can be stated wrongly by an uploader (Commons, WordPress Photo Directory, stock sites alike); Openverse
  only mirrors what the source says. The channel accepts this and must remove or swap an image promptly after a valid
  complaint.
* Personality and privacy rights: b-roll can show identifiable strangers (street, crowd, workplace shots). CC0/CC BY
  is a copyright statement, not a model release. Mitigation: portrait/selfie/speech photos are refused for b-roll,
  but a face in a crowd cannot be detected.
* Trademarks and buildings: logos are excluded by title/tag words only; products and branded buildings can appear.
* Video clips may contain burned-in text, music (Commons clips are usually silent or the soundtrack is dropped by our
  `-an` cut) or people who are not identifiable from metadata.
* Anonymous Openverse quota: coverage is near zero without the optional registered key.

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
