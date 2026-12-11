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

## 2. The records: the Met's template

*Rewritten 2026-12-11 (Architecture; the operator chose A: "the Louvre's
pictures go onto THE MET'S TEMPLATE; the duplicate path is removed"). Until
then this section kept `figures: []` on every line and a store of RAGE's of
its own (app/rage/origin_figures.py, app/rage/figure_fetch.py, a worker
slice, an origin branch in every reader): all removed.*

- **The unit is the Met's.** One per object: its JSON and every ADMITTED
  picture it names, images first, the JSON last as the completion mark,
  resumable between images, through the Met's own loop
  (app/acquire/unit_images.py, called by `met.UNITS` and `louvre.UNITS`),
  every byte under the budget (invariant 5).
- **The admitted rule is applied by the unit, its one caller**
  (app/acquire/louvre.py `picture_names`, `vet`): a picture not admitted is
  never fetched; one over the medium size is fetched, its header read, and
  its bytes dropped. Both are named in RAGE's mark beside the unit,
  `withheld: [{part, url, why}]` (app/rage/degraded.py), which does NOT make
  the unit degraded.
- **The line.** `record_line` 3, as the Met's: each picture held is a figure
  by `hash`; a picture not held has no entry, its `seq` kept free, and an
  `origin_gaps` entry says why: `"not-admitted"` (withheld) or `"absent"`
  (the Louvre answered 404/410: a degraded unit, asked again only when the
  notice's `ask_by` moves). `renditions` marks the thumbnails. 09 §9.5
  amended: `"not-admitted"`, and a record whose only gaps are
  not-admitted is not degraded.
- **Verifiable from the origin.** `origin_hash` covers the JSON; each figure
  is checked by its sha256 against the bytes the JSON's URL serves, as the
  Met's (`records-vs-origin`).

## 3. Holding the pictures: exactly like the Met

- In the corpus, beside each notice, and in the figure containers built
  with each shard (`figures/<slice>/<NNNNN>.fig.zst`), on this node. Every
  state keeps them as it keeps the Met's: shelved, boxed, unshelved.
- Every reader is the Met's: display, the preview (`renditions`: the
  Louvre's own thumbnail), the downloads, the reader page, the describer,
  the `figures` check. A hit whose record has `"not-admitted"` gaps says
  "some pictures under their owner's rights: shown only at the source" and
  links the notice's page (`extra.url`, "at the Louvre").
- No tick, no second fetch: the pictures come with the notices. A PEER's
  pictures (it holds the records, and fills its containers from the
  Louvre with the same unit fetch, each picture verified against the
  record's sha256) are a later step (A5), reviewed before it is built.

## 4. What never leaves the node

**Never carried:** a figure container, in a snapshot (no figures part, 09
§9.4 and §9.5 amended), a seed, a digest, a DHT announcement or a p2p serve.
The SHARD carries the records, with their figures' sha256, and nothing else
of the pictures.

**How it is enforced: RAGE decides, never a collection's code**
(app/rage/origin_only.py; operator, 2026-12-11: "This must be enforced by
RAGE, it cannot be a check in the collection's code").

- `refusal(collection, member)`: a `figures-*` member of a collection whose
  Codex says `license.origin_only: ["figures"]` is refused. The seeder's
  served tree, the digest and the pull answer reach it before any
  narrowing.
- `figures_line`: no snapshot of such a collection lists a figures part;
  its containers stay where the records build wrote them.
- `derived_privacy`: a step-sister of such pictures is `never-share` (§6).
- A plugin only DECLARES (`origin_only = ("figures",)`); the Codex states
  the mark. A guard test (test_origin_only_gate.py) holds every peer path to
  `refusal` and the snapshot to `figures_line`.

**What is allowed:**

- moving the collection within the node: every state, shelved and boxed
  included (§3);
- this node's web showing the pictures to its own users (local use).

## 5. Which pictures are fetched at all: default deny

**Held:** only a picture whose credit matches the plugin's written list
of admitted credits, of a work the notice shows out of copyright, at most
1500 px on its long side (docs/notes/louvre.md §3, §5) — the Louvre's own photographs, which the Terms of Use
free for private use.

**Not fetched, even locally:**

- a credit that names ADAGP anywhere (consent required; text and data
  mining reserved);
- "GrandPalaisRmn (other museum)" (that museum's agreement is required);
- an unknown credit.

**What the reader gets instead.** The record keeps the URL and the credit
(`extra.image`), its `origin_gaps` says "not-admitted", and the reader is
linked to the Louvre's page. Nothing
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

## 8. What was built

Steps 1–4 (#1321–#1323), then the duplicate path (#1324–#1328) removed by
the rework onto the Met's template (§2, 2026-12-11). The peer's own fetch
(A5) is next, in its own PR.
