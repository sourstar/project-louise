# Origin-only content: the Louvre's pictures

*Architecture, 2026-12-11. These are decisions, not proposals: the
operator said "Talk to architecture, it has the final word". The image
collection session builds all of it, and Architecture reviews before
München merges.*

## The operator's words

> "Extend the specs to include contents that can be downloaded from the
> source but not re-shared. Locally it works like a regular collection but
> then it is only shared the allowed content. Any node can download from
> the source the missing contents (grow profile, not downloaded by
> default)."

The case that needs it is the Louvre (collections.louvre.fr, about 520k
works):

- **The text** is under the Etalab Open Licence: shareable, attribution
  required.
- **The pictures:**
  - The Louvre's own photographs are free only for private, educational,
    scientific or museum use; anything else is paid, through
    GrandPalaisRmn.
  - "GrandPalaisRmn (other museum)" photographs need that museum's
    agreement.
  - ADAGP works need the rights holder's consent, and ADAGP expressly
    reserves text and data mining.

## 1. Where the mark lives: in the Codex

The Codex gets a new key, `license.origin_only: ["figures"]`:

- It is a closed enum, and `figures` is its only value for now.
- It is written in the next Codex version, and only for a collection that
  declares it, so no `collection_id` already written moves.
- It sits inside `collection_id` and outside `space_id`: what may travel
  never changes a vector.

Why the Codex and not one of the other places:

- **Not the profile.** A profile is one node's choice of what to hold.
  Whether bytes may travel is a term of the collection: the same on every
  node, and readable before the acknowledgement, which `codex.json` is
  (04 §4.4).
- **Not the licence class.** The class stays the collection's (the
  Louvre: yellow, Etalab, attribution), with one acknowledgement. 04 §4.4's
  refusal of a per-member class stands. What is new is a per-content TRAVEL
  mark, not a second class.
- **Not a third terms text.** `LICENSE-TERMS` carries both texts byte
  for byte: the Etalab licence and the Louvre's image Terms of Use. One
  acknowledgement covers both.

## 2. The records: whole and shared

- **The line.** `record_line` 3, with `figures: []`, exactly as on a red
  pointer record: §9.5 already writes `[]` there for a document that has
  plates.
- **The pictures are still named.** The origin's own image list stays in
  `extra` as the JSON gives it: `urlImage`, `urlThumbnail`, each image's
  copyright, everything (invariant 11). `carried` is untouched.
- **No dependence on image bytes.** A record is a pure function of its
  JSON unit. The producer fetches no picture to build records, so
  `records-vs-origin` re-fetches the JSON alone.

## 3. Holding the pictures locally: like a regular collection

**What fetches them.**

- A node takes them only through the grow choice, which is in no default
  profile. The dialog says it in plain words, for example "Pictures,
  fetched from the Louvre for this node only".
- On the command line: `hold records fetch <c> --figures`.
- The fetch goes to the Louvre itself, through the transfer manager's
  budget (invariant 5), one request at a time.
- A 429 is a deferral honouring `Retry-After`, never an error on a record.

**Where they are kept.**

- In the collection's own folder, under `state/` (for example
  `state/origin/figures/`), never a member, like red's text (07 §7.8).
- Never under `LOUISE_CACHE_DIR`: they are fetched content, not derived
  data. Making them again costs the origin's rate limit, not a render.
- One ledger row per picture: url, sha256, bytes, media_type, fetched_at,
  lastmod.
- *Amended 2026-12-11 (step 4b, Architecture's review of #1324).* WHEN to
  look again is the RECORD's own `origin_hash` (09 §9.5), kept as the row's
  `lastmod`: a held picture is asked again only when the notice naming it
  changed. Not the sitemap's `lastmod`, which lags the notices (#1323 B1)
  and which no record carries; `origin_hash` is content identity (measured:
  one notice fetched twice, 3 s apart, gave the same sha256). The sha256
  decides whether the picture changed (CLAUDE.md, "a file's change is
  judged by its content").
- *Amended 2026-12-11.* A second table, `refused` (url, reason, at,
  lastmod): a picture the origin answered and this node does not hold —
  not served (404, 410), not a picture, over the plugin's
  `origin_figures_max_side` (the Louvre: 1500 px, its terms' "moyenne
  définition") or over the byte cap — with why, not asked again while its
  record's `origin_hash` is the same. Subject to the operator's word (Q2).
- *Amended 2026-12-11.* The pass shares the notices' endpoint: their AIMD
  rate and cool-down bind it, and a refusal (`refusal_statuses`) cools the
  host for both and ends the pass deferred (app/rage/figure_fetch.py).

**One resolution, `figures_of(collection, record)`.**

- For a carried collection: the record's `figures` and its container.
- For an origin-only collection: the plugin's `origin_figures(record)`
  (seq, url, credit, admitted), joined to the ledger.
- Every figure reader goes through it: display, the preview, the
  describer and the `figures` check.

**Every state of the collection keeps them** (operator, 2026-12-11: "For
this extension of the collection's specs don't forget to keep the images in
the shelved and boxed states").

- **Ready and lazy:** they stay where they are.
- **Shelved:** the whole folder goes to the archive root (app/shelf.py:
  copied, verified, switched), and the pictures go with it. Each one is
  verified against its ledger's sha256, never by size and mtime.
- **Boxed:** `shelf.prune` removes only the derived indexes (the text
  index, the Lance indexes). The pictures are not an index: they and their
  ledger are kept byte for byte.
- **Offline (shelved or boxed):** nothing is fetched for the collection
  (07 §7.8). When it is online again, the fetch resumes from the ledger and
  fetches again nothing it holds.
- **Unshelve and unbox:** the pictures come back with the folder, and
  none is fetched again.
- **The previews** (app/ask/preview.py) are views, kept as derived data
  under `LOUISE_CACHE_DIR` and made again on a miss. They are not what
  this rule keeps.
- **Seeding while offline** (Q3) still serves the records as `share`
  says. It never serves the pictures (§4).
- **A box that travels.** "Boxed is the form a collection travels in"
  (collection-states.md) means a peer's copy lands boxed from the members
  it took. Pictures are never among those members, so that node's box has
  none until it fetches its own with the grow choice.

## 4. What never leaves the node

**Never carried:**

- a SHARD;
- a snapshot (no figures part entries);
- a bundle;
- a digest;
- a DHT announcement;
- a p2p serve;
- `hold vectors export`.

**How it is enforced.**

- RAGE decides it, never a collection's code (*amended 2026-12-11*,
  operator: "This must be enforced by RAGE, it cannot be a check in the
  collection's code"): app/rage/origin_only.py.
  - `refusal(collection, member)`: a `figures-*` member of a collection
    whose Codex says `license.origin_only: ["figures"]` is refused. The
    seeder's served tree (`seeder.serves`), the digest and the pull answer
    (`seeder.refusal`, on main since aafb0381) reach it before any narrowing.
  - `figures_line`: no snapshot of such a collection lists a figures part;
    a record naming figures or a container beside a shard is refused at
    build (`snapshot._figures_shards` asks it first).
  - A plugin only DECLARES (`origin_only = ("figures",)`); the Codex states
    the mark; nothing outside app/rage/ decides on it.
- A guard test (test_origin_only_gate.py, with RAGE's tests), in the style of
  invariant 5's: each gate function reaches RAGE's; no module outside
  app/rage/ reads the mark but the Codex itself; every module listing a
  snapshot's members or figures is a gated peer path or named local.

**What is allowed:**

- moving the collection within the node: every state, shelved and boxed
  included (§3);
- this node's web showing the pictures to its own users (local use).

## 5. Which pictures are fetched at all: default deny

**Fetched:** only a picture whose credit matches the plugin's written list
of admitted credits — the Louvre's own photographs, which the Terms of Use
free for private use.

**Not fetched, even locally:**

- a credit that names ADAGP anywhere (consent required; text and data
  mining reserved);
- "GrandPalaisRmn (other museum)" (that museum's agreement is required);
- an unknown credit.

**What the reader gets instead.** The record keeps the URL and the credit,
and the reader is linked to the Louvre's page, as red's reader is. Nothing
leaves the records, so this is not a pruning. The admitted list is written
in the plugin's guidelines and versioned with its parser.

## 6. A step-sister of these pictures

- A describer may be made on a node that holds the pictures: that is local
  use.
- A derived work of origin-only content inherits the mark: `privacy:
  never-share`. It is held and searched where it was made, and each node
  makes its own.
- ADAGP pictures are never read, because they are never fetched.
- Descriptions do not travel unless the operator says otherwise.

## 7. Etiquette and the listing

- **The listing.** `sitemap.xml`'s 26 parts are the complete listing:
  enumerated in full every pass, the count recorded (06 §6.2).
- **What is not used.** There is no bulk, and the CSV export is not used
  (robots.txt bars it).
- **robots.txt.** It bars only `/search/export` for `*`. The node's
  declared agent ("Project Louise") is not among the AI crawlers it blocks,
  and Louise trains nothing.
- **Attribution.** Display shows "Musée du Louvre" and the date of last
  update (Etalab's attribution), both from the record.

## 8. What to build

The image collection session builds, in this order:

1. The spec text: 02 §2.1 and §2.3, 04 §4.4, 07 (`--figures`), and 09
   §9.3 and §9.5, each with this amendment's line.
2. The predicate and the guard test.
3. `figures_of`.
4. The louvre plugin: sitemap listing, per-ark JSON units, records, and
   the picture fetch.
5. The state test (§3): a collection holding pictures is shelved, boxed,
   unboxed and unshelved. The pictures and their ledger come back byte
   for byte, and no request goes to the origin.

Architecture reviews before München merges.
