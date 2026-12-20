# 9. The SHARD format — every byte that is hashed, signed or moved

*(vocabulary amended 2026-10-08: SHARD, parts)*

A collection on disk is a **SHARD**: *Self-Hosted, Attested RAG
Distribution*, the format this document fixes. One directory holds one
collection — its Codex, its snapshots, its records, its vectors and
everything else a peer shares (02 §2.6) — and a peer that receives a
SHARD can check every byte of it against the identity it claims, which
is what the name is for.

**Bytes already written keep their names.** The format was called
*drag* (DRAG, *distributed RAG*) until 2026-10-08, and *pack* before
that; its pieces, now **parts**, were called *shards*. Renaming a key,
a magic or a path would change bytes that are hashed, signed or already
on disk, so none is renamed: the Codex's `slicing.shard_records`, the
snapshot's `shards`, the `shard` of a vector file's header, of a bundle
header, of a `bundle` event and of a coverage row, the attestation's
`shards`, the plan's `{"shards": …}` sample sizes, the rendezvous
`shard_id` and the magic `LOUISE-PACK-IDX1`/`LPK1` (§9.5) all keep the
old word. The `drag/` directory and `source = "drag"` (07 §7.8), which
no hash or signature covers, followed on 2026-10-11: `shard/` and
`source = "shard"`. Where this document writes *part*, a field
named `shard` means the same thing. A `credits` entry's `ids_per_shard`
and `shards` (§9.3) are another sense: they count a pre-embedded
archive's own shards, which are that archive's files, not parts.

This document is the byte-level reference the other eight point at. It
fixes, for every artefact whose identity is a hash, whose authorship is
a signature, or whose bytes cross a wire, exactly what those bytes are:
the path in the SHARD or the message on the wire, the fields and their
types, the rule by which the bytes are hashed or signed, and one worked
example on the project's own collections. Documents 02–08 say what an
artefact is *for* and point here for what it *is*; nothing in 02–08
restates a field table, and nothing here changes a rule stated there.
Where a section names a module of the platform, that module is the
implementation of the section, and the two agree byte for byte.

Two hash functions, two roles. `H` is SHA-256, and it is the function
behind every identity and every signed object: `collection_id`,
`space_id`, `lineage_id`, the snapshot hash, part roots and
`records_root`, bundle ids, attestation and event ids, the DHT keys and
the rendezvous scores. Its textual form is always `sha256:` followed by
64 lowercase hexadecimal digits. `content_hash` and `origin_hash` are
BLAKE2b with a 16-byte digest — 32 lowercase hexadecimal digits, no
prefix — and they are the only two places BLAKE2b appears: per-record
fingerprints inside parts, thirty-six million of them in PubMed, where
the cost of the function and the size of the field matter and where
neither is ever signed on its own. A reader that meets a digest can tell
the function from its length: 71 characters with the prefix is `H`, 32
without is BLAKE2b-128.

A signed object is signed as stored bytes, and a hashed object is hashed
as stored bytes. The producer writes the canonical form of §9.1 and that
file, or that message, is what the signature covers and what the hash
names; a verifier hashes the bytes it received and never a
re-serialisation of what it parsed. Parsing happens after the hash or
signature has been checked, for meaning only; a document that parses to
the same values under two different byte strings is two different
documents, and only the one whose bytes hash to the claimed identity is
the real one. A file on disk that is not in canonical form is not a
Louise artefact and is refused, never repaired.

## 9.1 Hashes and canonical JSON

**Canonical JSON.** Every hashed or signed JSON object is written in
one form, and only that form is ever hashed:

| rule | exactly |
|---|---|
| encoding | UTF-8, no byte-order mark, no trailing newline |
| object keys | strings, unique, sorted by Unicode code point of their UTF-8 bytes |
| whitespace | none outside strings; separators `,` and `:` |
| strings | JSON strings; non-ASCII characters unescaped; the escapes `\"`, `\\`, `\n`, `\r`, `\t`, `\b`, `\f` and `\u00XX` for the other control characters; every string is a sequence of Unicode scalar values — an unpaired surrogate is refused |
| integers | JSON numbers, no leading zeros, no sign on zero, no exponent |
| non-integer numbers | never a JSON number: a decimal string, `"0.95"`, digits with one optional `.`, no exponent, no leading `+` |
| `null`, `true`, `false` | allowed; `NaN` and `Infinity` refused |
| a field the schema lists whose value is absent | present as `null`, never omitted |
| a field the schema does not list | refused on any hashed or signed object |
| arrays | in the order the schema fixes; canonical JSON never sorts an array |

This is RFC 8785 restricted to no floating-point numbers. A parser that
reads a canonical object refuses a duplicate key, a float, an unpaired
surrogate and an unknown key, and refuses them before any value is used.
Blocks whose keys a plugin chooses — `origin.spec`, `profile`, a
record's `extra`, an attestation's `detail`, a seal entry's `signer` —
are opaque objects: their keys are free, they are canonicalised and
hashed like everything else, and a reader passes them through without
interpreting them.

**The one concatenation.** `H(a ‖ b ‖ …)` means SHA-256 over the
canonical JSON of the array `[a, b, …]` of strings, each string in its
textual form (`sha256:…` for an identity, `ed25519:…` for a key, a plain
string otherwise). There is no other concatenation: no separator bytes,
no length prefixes, no raw digests joined end to end, except inside the
bundle's signed payload (§9.7), which is framed and domain-separated on
its own terms.

```
H("sha256:3b1f…c2e0" ‖ "2026-08")  =  SHA-256( ["sha256:3b1f…c2e0","2026-08"] )
```

**BLAKE2b-128.** `content_hash` (§9.5) and `origin_hash` (§9.5, §9.17)
are BLAKE2b with `digest_size = 16`, no key, no salt, no
personalisation, over the bytes each section names; textual form 32
lowercase hexadecimal digits.

**Path segments from digests.** Where a digest names a directory — the
`<space>` segment under `vectors/` (02 §2.4), the `<set>` segment of the
calibration member (§9.12) — the segment is the first 16 hexadecimal
digits of the digest after the prefix. A collection's own directory is
NOT one of these: it is the local name (07 §7.7, §7.8), which is a
peer's own word for the collection and not derived from its id.

**The seeded sample.** Every sampled check draws its sample by one
function, `sample(seed, n, universe)`: sort the universe of ids by their
UTF-8 bytes; score each id by HMAC-SHA256 with key `seed` over the id's
UTF-8 bytes, reading the first 8 bytes of the tag as a big-endian
unsigned integer; take the `n` ids with the lowest scores, ties by the
id's bytes. A fraction `f` of a universe of size `N` is `n = max(1,
⌈f × N⌉)`. `seed` is 32 bytes: chosen by the verifier from its own
randomness and published in the attestation (§9.8), so that a sample is
reproducible by anyone once published and predictable by no one before;
or, where a rule names a deterministic seed — the k-means sample of
§9.6 is seeded with the snapshot hash's raw 32 bytes — the same function
with that seed. A plan (§9.3, `validation`) fixes `n` or `f` and never
the seed.

**Times.** Every time in a Louise object other than a bundle header is a
string, RFC 3339 in UTC to the second: `2026-09-01T04:00:00Z`. The
bundle header's `created_at` is an integer of Unix seconds (§9.7).
Durations are ISO 8601, `P1M`, `P6M`, `P14D`; `seconds(d)` counts a month
as thirty days and a year as 365.

**Worked example.** The PubMed collection's identity is `H` of the
canonical JSON of its Codex with the `descriptive` block removed
(§9.3), written `sha256:9d3e…41ab` — `H` of the file's own bytes is its
`codex_hash`, a different value; its September cutoff snapshot is
announced under
the DHT key made of the first 20 bytes of
`SHA-256(["sha256:9d3e…41ab","2026-08"])` (§9.16); a record in it,
PMID 38112034, carries `content_hash` `a3f0…7c19` (BLAKE2b-128 of its
cleaned title and abstract, §9.5) and `origin_hash` `5e21…0b44`
(BLAKE2b-128 of the update file it was parsed from).

## 9.2 Keys and signatures

**Keys.** A peer is one Ed25519 key pair. The textual form of a public
key is `ed25519:` followed by 64 lowercase hexadecimal digits (the 32
raw bytes). The private key lives at the path `NODE_KEY_PATH` names
(07 §7.8) as either the 32 raw seed bytes or the same seed as 64
hexadecimal digits with an optional trailing newline; nothing else — no
PEM, no passphrase, no algorithm field. On a POSIX filesystem the file
is refused when group- or world-accessible. The key material never
appears in a log, an error message, a config value or any object below;
the public key appears everywhere a producer or verifier is named. A
process that only recognises this peer's signatures reads the public key
alone, from the path `NODE_PUBLIC_KEY_PATH` names (07 §7.8): the textual
form above and a newline, nothing else.
Ordinary keys do not rotate: a lost key is a new key, and the bundles
and attestations the old key signed stay valid under the old key. A
certifier's key rotates at its anchor (§9.11), and only there.

**Signatures.** Ed25519 (pure, RFC 8032), 64 bytes. In a JSON object a
signature is 128 lowercase hexadecimal digits; in the bundle it is the
64 raw bytes of `MANIFEST.sig` (§9.7).

**What is signed.** Every signed object other than the bundle is signed
over

```
message = <domain> ‖ 0x00 ‖ SHA-256(canonical JSON of the body)
```

where `<domain>` is the ASCII bytes of one of seven strings and the hash
is the 32 raw bytes of the body's canonical-JSON digest:

| domain | signs |
|---|---|
| `louise/snapshot/v1` | a snapshot, by its hash (§9.4) |
| `louise/attestation/v1` | an attestation body (§9.8) |
| `louise/digest/v1` | a catalogue digest (§9.9) |
| `louise/event/v1` | an event body, and a pull request (§9.9) |
| `louise/pointer/v1` | a certifier's pointer (§9.11) |
| `louise/calibration/v1` | the calibration member's statement (§9.12) |
| `louise/rage-settings/v1` | a signer's recommended RAGE settings (§9.19; *added 2026-11-01*) |

The bundle is signed over its own framed payload under the domain
`louise-rag/bundle-sig/v1` (§9.7). A signature made under one domain
verifies under no other, so a key that signs bundles, snapshots and
digests can never be made to sign one thing while meaning another.

**The envelope.** Except for the snapshot (whose signatures live in a
sidecar, §9.4) and the bundle, a signed object travels and is stored as
one JSON object:

```
{"body": {…}, "sig": "<128 hex>"}
```

`body` is the canonical object the section defines; it always carries
`kind`, `version`, `key` (the signer, `ed25519:…`) and `time`. `sig` is
the signature of `body.key` over the message above. The envelope's own
bytes are canonical JSON too. The object's id, where it has one, is
`H(canonical JSON of body)` — never of the envelope — so two peers that
receive the same body compute the same id whatever byte string carried
it, and an id is never a field of the body it names.

**The trust file.** A peer's trust list is `state/trust.json` (07 §7.8),
local, never signed, never sent:

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-trust"` | yes | |
| `version` | `1` | yes | |
| `allow` | list of keys | yes | keys whose attestations are counted when the list is used as an allow filter; empty means every key is counted. It is also what `hold vectors import --strict` consults locally (07 §7.3), the one place the allow side touches a bundle; a bundle's admission is otherwise 03 §3.5's ladder |
| `deny` | list of keys | yes | keys whose attestations, digests and bundles are ignored |
| `quarantined` | list of `{key, attestation, time}` | yes | keys burned on this peer by a proof of forgery (03 §3.5): `attestation` is the id of the `forgery` attestation; the entry is removed only by `hold key trust <key> --restore`. The field keeps the name it had when a burned key was called quarantined; in prose the word now means a copy not yet tested (03 §3.6), and a key is *burned* |

A list is a filter over whose word is counted at all, never a weight
(08 §8.1, 03 §3.6).

**Worked example.** A peer verifying the Gazzetta Ufficiale's snapshot
`2026-08` reads the sidecar entry `{key: "ed25519:4a…", time:
"2026-09-01T06:12:40Z", sig: "…"}`, takes the snapshot file's hash
`sha256:c07d…` (§9.4), builds `"louise/snapshot/v1" ‖ 0x00 ‖ 0xc07d…`
(the 32 raw bytes), and verifies the 64-byte signature against
`ed25519:4a…`; then checks that `ed25519:4a…` is the key the Codex's
`certifier` block names and that the anchor (§9.11) lists it as valid at
`time`.

## 9.3 The Codex file

**Path.** `codex.json` at the root of the SHARD (02 §2.6). Its bytes are
the canonical JSON of the object below and nothing else — no pretty
form exists.

**Two hashes.** `codex_hash = H(bytes of codex.json)` is the file: what
a peer fetched, what a signature over the file covers, and what a
mismatch on receipt refuses. `collection_id` is the identity, and it is
`H` of the canonical JSON of the same object with exactly one key
removed — `descriptive` — so that a title and a summary travel inside
the Codex, signed and tamper-evident, without deciding what the
collection is (02 §2.1):

```
inner = the codex object, the key "descriptive" removed entirely
        (removed, not set to null: a null value is a different object)
collection_id = H(canonical-json(inner))
codex_hash    = H(bytes of codex.json)
```

Removing one named key is the whole rule; no field list is maintained
anywhere, and a later version that adds a descriptive field adds it
inside `descriptive` and moves no identity. The collection's directory
under `<LOUISE_ROOT>/collections/` is the LOCAL NAME, not the id
(07 §7.7's third form, and the tree of §7.8): a name holds one
collection for its life, and the collection's file names the id it
holds. A `codex.json` whose inner hash does not equal the id that file
names is refused; so is one pulled from a
peer whose bytes do not equal the `codex_hash` that peer's digest
advertised (§9.9). No snapshot carries a `codex_hash`: a snapshot is
byte-identical across peers and `codex_hash` is not, since `descriptive`
is outside the identity and inside the file. On the signed paths — the
`codex` event, which carries Codex objects (§9.9) — the signature covers
them and no separate hash is needed.

**Fields.** Every field is present; a field not in use is `null`. Nested
blocks are objects; the types are canonical-JSON types (§9.1), and a
number written as a decimal string is marked *decimal*.

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-codex"` | yes | |
| `version` | `6` · `7` · `8` · `9` · `10` · `11` · `12` · `13` · `14` · `15` · `16` | yes | the Codex format version (§9.18). Version 16 (*amended 2026-12-13*, operator: "Add the image embedding to each collection holding images", then "Run unattended"; 02 §2.4; docs/notes/figure-embeddings.md) is the version-10, -11 or -15 object with `space.figures` (below) — `space.exactness` required, `space.document` and `license.origin_only` present exactly where declared — written for a space that embeds its records' figures and for no other, so no Codex, space or `collection_id` already written moves; below 16 `figures` is an unknown key. Version 15 (*amended 2026-12-11*, operator: "Extend the specs to include contents that can be downloaded from the source but not re-shared"; 04 §4.4; docs/notes/origin-only-content.md) is the version-10 or -11 object with `license.origin_only` (below) — `space.exactness` required, `space.document` present exactly where the space prefixes its documents, so a derive or refit onto any bit-exact space keeps the mark; a near-exact space (below 10) cannot carry it — written for a Codex that declares it and for no other, so no Codex, space or `collection_id` already written moves; below 15 `origin_only` is an unknown key. Version 14 (*amended 2026-12-07*, operator: "Embed the default reliability index in the codex"; 02 §2.10; docs/notes/reliability-index.md) is the object a DERIVED WORK's Codex would otherwise be written as — an annotations Codex at 9 or 12, a step-sister's at 13 — with `reliability` (below), written for a derived work that carries a scored campaign and for no other, so no Codex, space or `collection_id` already written moves; below 14 `reliability` is an unknown key. Version 13 (*amended 2026-11-29*, the operator: "Step sister it is"; 02 §2.7; docs/notes/derived-reading-amendment.md) is the version-11 object with `step_of` (below), written for a STEP-SISTER Codex and for no other, so no Codex, space or `collection_id` already written moves; by the version rule `space.exactness` (since 10) and `space.document` (since 11, where the space prefixes documents) are required as at 11; below 13 `step_of` is an unknown key. Version 12 (*amended 2026-11-18*, operator's option A: docs/notes/wiki-gutenberg-claude-plan.md §12) is the version-9 ANNOTATIONS object with `select` on at least one target of `annotates` (below), written for such a Codex and for no other, so no Codex, space or `collection_id` already written moves; it has no space. Each rule it pins travels in its SHARD as the member `select/<sha256 hex>.toml` (§9.4, §9.16; *amended 2026-11-23*). Version 11 (*amended 2026-11-02*, operator: Nemotron-3-Embed for wikidata, gutenberg and wikipedia; docs/notes/nemotron-embed.md) is the version-10 object with `space.document` (below), written for a space that prefixes its documents and for no other, so no Codex, space or `collection_id` already written moves; `space.exactness` is required as at 10. Version 10 (*amended 2026-11-01*, operator: "if it useful add a parameter in the codex specifying if the collection requires bit exactness or near bit exactness"; CLAUDE.md invariant 12) is the version-9 object with `space.exactness` (below), written for a space that requires bit-exact runs and for no other, so no Codex, space or `collection_id` already written moves; its `slicing.container` is required as at 9. Version 9 (*amended 2026-10-20*, docs/notes/wiki-gutenberg-amendments.md, operator's decisions A-K1–A-K4) is this object with `slicing.container` (below) and, for an annotations Codex, `annotates` as a LIST of targets; it is written for a Codex that declares `container: "parquet"`, for an annotations Codex with more than one target, and for one whose claims use the `mention`, `relation`, `community` or `language-stage` type (*amended 2026-11-16*) — and for no other, so no Codex, space or `collection_id` already written moves (the two annotations collections of 2026-10-09 keep version 7 and their bytes). A version-9 annotations Codex writes `annotates` as a list even of one target, and a version-9 Codex carries `annotates` exactly when it is an annotations Codex (its `space` null); its `space.cut` is present where the token cut is declared and absent otherwise, since a Parquet collection need not cut by tokens. Version 8 is written for a space that declares the token cut (`cut`, below) alone (*amended 2026-10-18*, docs/notes/char-cut-truncation.md): it is the version-6 object with `space.cut`, its engines backend engines, and no other Codex is ever written at 8, so no Codex, space or `collection_id` already written moves; it is not an annotations Codex and carries no `annotates`. Version 7 is written for an ANNOTATIONS Codex alone (02 §2.10; *amended 2026-10-09*, docs/notes/annotation-collections.md): it is this object with `annotates`, `space` and `work` null and `layers` `[]`, and no other Codex is ever written at 7, so no Codex, space or `collection_id` already written moves. Version 5 is this object with no backend engine (below, *the engine*), and a Codex none of whose engines is a backend engine is written at 5, so no Codex, space, engine or `collection_id` already written moves and an argv engine or one stated before VeGa keeps its bytes (*amended 2026-10-08*, docs/notes/vega.md); `space_from` copies a version-5 `space` into a version-5 Codex unchanged. Version 4 is this object with no layer carrying `input` — a layer of a version-4 Codex reads as `{"form": "text"}`, but writing the key into it would change its bytes and so its `collection_id` and `space_id`, so a version-4 Codex keeps both; `space_from` copying from a Codex below version 5 writes version 4, so that the copy's `space_id` is the source's (*amended 2026-10-08*, docs/notes/input-forms.md). Version 3 is this object with no engine carrying `options` — so a version-3 `space` is a valid version-4 one, and `space_from` copies it into a version-4 Codex unchanged (operator, 2026-10-03). Version 2 is this object with `space.encoder`, and a non-null `space.query.encoder`, as `{image, weights, label}` — the engine's image digest alone in place of the engine — that `image` inside `space_id`, and no `space.calibration.query_vectors`; version 1 is version 2 without `record_line`. A Codex already written stays at its version and cannot be moved, because `version` is inside the canonical bytes and so inside `collection_id` — changing it does not upgrade a collection, it names a different one. Version 2 is WRITTEN in one case only: a Codex whose `space` is copied with `space_from` (02 §2.7) from a version-2 Codex keeps that shape and that version, so its `space_id` is the source's — in the shape of version 3 and later the image leaves `space_id` and the copy would be another space, every vector of the source inadmissible to it. A version-2 space is never stated anew (operator, 2026-09-21) |
| `descriptive` | object | yes | `{title: string, summary: string}` — for people. The one key outside `collection_id`; covered by `codex_hash`; displayed, never used to sort, merge or resolve (08 §8.2). `title` is one line; `summary` is one short paragraph. Neither may be empty |
| `plugin` | string | yes | the plugin's `source_id` (06 §6.1); the uid prefix |
| `origin` | object | yes | the origin block, below |
| `toolchain` | object | yes | `{platform_image, mother_platform_image}` — image digests, `sha256:…`; `mother_platform_image` is `null` except on a daughter, where it is the mother's `platform_image` |
| `parser` | object | yes | `{id: string, version: integer}` — the readable alias of what the platform image contains |
| `cleaning_version` | integer | yes | the cleaner's version in the platform image (06 §6.3) |
| `protocol_version` | integer | yes | the plugin protocol version the plugin implements (06 §6.1) |
| `record_line` | `1` · `2` · `3` | yes | the shape of this collection's record lines (§9.5): `1` without a `figures` key, `2` with it, `3` with `figures` and `origin_gaps` (*amended 2026-11-28*: what the origin did not give, said in the record). A collection never moves between them — one whose records gain plates is a NEW collection (02 §2.7) — and the format enforces it rather than a reviewer: this field is inside `collection_id`, so a Codex edited to change it is a different collection by construction. Carried by name and not folded into `version` above, because §9.18 versions the record line as its own schema: `version` tracks what wrote the Codex, `record_line` tracks what is in the parts, and a figureless collection created under a later format writes `version` 3 with `record_line` 1 |
| `layers` | list of layer | yes | `{chunker: {id, version, params}, rule, input}`, in evaluation order; the last rule is `"default"` (06 §6.3). `params` is an object whose keys the chunker id fixes, `{}` when it takes none. `input` is the encoder's input FORM for the layer's chunks — the model's documented input format, inside `space_id` with the rest of the layer (*amended 2026-10-08*, docs/notes/input-forms.md): `{"form": "text"}`, the chunk's text as it stands; or `{"form": "pair", "split": "first-section"}`, a tokenizer text pair — the record's first section's body and the rest of its sections' bodies joined by `"\n\n"` — admitted only on a chunker that makes one chunk per record (`abstract`). Any other form or split is refused. From version 5, required on every layer; below it, absent. `[]` on an annotations Codex (version 7), which cuts nothing |
| `slicing` | object | yes | below |
| `space` | object or null | yes | below; `null` exactly on an annotations Codex (version 7), which has no space: nothing pins it, it is in no ranked list and no vector is admissible to it (02 §2.10) |
| `work` | object | yes | `{tokens: integer, per: duration}` — the work parameter (02 §2.4): tokens of the encoder's tokenizer per `per`; `per` defaults to the update cadence when the recipe omits it, and is always written out; `null` exactly on an annotations Codex (version 7) |
| `modality` | `"text"` · `"dna"` | yes | what the bytes are; decides encoder and reranker eligibility (06 §6.1) |
| `erasure` | `"append-only"` · `"retractable"` · `"erasable"` | yes | how content may leave (04 §4.4) |
| `validation` | object | yes | the plan (03 §3.2), below |
| `license` | object | yes | `{class: "green" · "yellow" · "red", terms_sha256: "sha256:…" or null}`; `null` on green and only on green. *Amended 2026-12-11* (version 15; 04 §4.4; docs/notes/origin-only-content.md): `origin_only`, a list drawn from the closed enum `["figures"]`, non-empty and ABSENT (never `[]`) where nothing is origin-only, names the content a node fetches from the origin and never hands on. *Amended 2026-12-11* (Architecture, the operator's choice A: "the Louvre's pictures go onto THE MET'S TEMPLATE"): the records name their figures by `hash` as any line-3 collection's (§9.5), the pictures a node may not hold in `origin_gaps` (`"not-admitted"`); each node builds and holds the figure containers from its own fetch exactly as for any collection, and no snapshot lists a figures part (§9.7), so no `figures-*` member is published, seeded or served. Inside `collection_id`, outside `space_id`. A collection with the mark is never green (its pictures' terms are a condition), and `terms_sha256` hashes the one `LICENSE-TERMS` that carries every text it is under. *Amended 2026-11-29*: a step-sister's `class` is the stricter of her source's and her method's weights' classes, and she carries `terms: [{of: "source" · "method", sha256: "sha256:…" or null}]` beside it, both texts traveling (§9.13; operator, "Option A"); `terms_sha256` is then `H` over the canonical JSON (§9.1) of the `terms` list, so well defined with any mix of nulls, and null only where both entries are null. *Amended 2026-12-06* (operator: "ODbL 1.0"; docs/notes/step-sister-authors-amendment.md §6): her second text is her OWN licence, the ODbL 1.0, and its entry is `{of: "own", sha256}` — her class is the stricter of her source's and yellow (ODbL's share-alike), so a step-sister is never green |
| `privacy` | `"public"` · `"restricted"` · `"never-share"` | yes | 04 §4.4; `erasure: "erasable"` requires `"never-share"` |
| `update` | object | yes | `{cadence: "monthly" · "weekly", day: integer, grace_days: integer ≥ 0}`. `day` is read by the cadence: 1–28 as a day of the month when monthly, 1–7 as an ISO weekday when weekly. Any other value is refused. The cadence fixes the snapshot-id form (§9.4) and so is fixed for a chain: a daughter continues her mother's chain and keeps it, and only a sister, who begins her own, may change it (02 §2.7) |
| `publication` | `"open"` · `"certified"` | yes | 02 §2.8 |
| `certifier` | object or null | yes | `{key: "ed25519:…", anchor: "https://…", is_origin: boolean}`; non-null exactly when certified |
| `embedding` | `"open"` · `"endorsed"` · `"certifier-only"` | yes | 03 §3.8; `"open"` on an open collection |
| `succession` | `"frozen"` or `{"open-after": duration}` | yes | 02 §2.8; `"frozen"` on an open collection |
| `content` | `"manifest-only"` or null | yes | `"manifest-only"` exactly when certified |
| `continues` | id or null | yes | daughter: the mother's `collection_id` |
| `continues_through` | snapshot id or null | yes | daughter: the last snapshot that is the mother's — the boundary, named from the side that already exists (02 §2.7). Everything after it is the daughter's |
| `origin_reachable_until` | snapshot id or null | yes | daughter: the last snapshot whose parts the origin still reproduces |
| `derived_from` | id or null | yes | sister and corrective sister: the `collection_id` of the collection she is derived from, her sister (02 §2.7, amended 2026-11-08) |
| `space_from` | id or null | yes | sister: the Codex whose `space` and `layers` were copied byte for byte. `cleaning_version` is not among them: a sister keeps her sister's in any case, since changing it would re-derive the corpus she inherits (02 §2.7) |
| `derivation` | object or null | yes | how this space's vectors may be obtained WITHOUT an encoder, when it is a pure function of another space's: `{from: id, kind: "truncate" · "quantise", params: {…}}`, `from` being a `space_id` and never a `collection_id`. `null` where there is none. NOT part of `space_id` (02 §2.4) |
| `replaces` | object or null | yes | corrective sister: `{codex: id, defect: {check, toolchain, witnesses, expected, observed, rationale}}` (03 §3.6); `witnesses` is a non-empty list of part names `"<slice>/<n>"` or uids |
| `facets` | list of objects | yes | which record fields a search may filter on and a reader may list (05 §5.7), sorted by `field`, `[]` when none. Each is `{field: string, kind: "flat" · "tree" · "range", separator: string or null, authority: {name: string} or null}`; `separator` is non-null exactly when `kind` is `"tree"`. `field` is a top-level record field (§9.5) or `extra.<key>`. Declares structure only: the values live in the records |
| `credits` | list of objects | yes | whom this collection's content and vectors are owed to, sorted by `(kind, archive, producer)`, never empty. Each entry has the same six keys — `{kind: "archive" · "community" · "corpus", archive: string or null, producer: string, license: string or null, attribution: string, coverage: "all" or {ids_per_shard: integer, shards: integer}}` — and `kind` fixes which of them carry meaning, below. Derived at creation from the plugin's declaration, the platform's registry and what is inherited, never composed by hand (02 §2.7); hashed, so no later build can alter or drop any of it |
| ↳ `kind: "corpus"` | | | the corpus provider — whom the TEXT is from. Exactly one entry, on every collection including green ones: every corpus has a provider and every provider is named, whether or not a licence compels it. `archive` is null, `coverage` is `"all"`, `license` is the corpus licence (`null` only where there is none to name), `producer` and `attribution` come from the plugin (06 §6.1) |
| ↳ `kind: "archive"` | | | a pre-embedded archive whose vectors this collection carries — zero or more, one per archive, `archive` naming it. Expanded from the platform's registry by the recipe's `archives`. `coverage` is load-bearing and not merely compliance: 06 §6.3's `archive:<id>` layer rule reads it to decide which layer a document falls in, and NO OTHER KIND is read there. The archive's SIGNING KEYS are deliberately NOT here: they are in the registry (06 §6.6), because a key is a changeable local fact — lost, rotated, or issued years after a collection was created (§9.2, "a lost key is a new key") — and freezing one into `collection_id` would fork the identity every time one moved, while blocking a collection from ever adopting an archive that started signing after it was written |
| ↳ `kind: "community"` | | | the peers who embed for this collection, as ONE collective and never as a roster. At most one entry, present exactly when `embedding` is `"open"` or `"endorsed"` and absent when it is `"certifier-only"` — so it is derived from a field already in the Codex rather than declared, and a collection that accepts no community vectors credits none. `archive` and `license` are null, `coverage` is `"all"` |
| `profile` | object or null | yes | plugin-defined descriptor, opaque and hashed (an ELI profile: `{eli: {jurisdiction, work_pattern, …}}`). One key the platform reads (*amended 2026-10-12*): `validity: {kind: "versions-per-work", from: "<record field>", work: "<record field>"}` declares a VERSIONED collection — every version of a Work is a record, `from` names the field holding the start of its validity (`extra.vigenza_from`), `work` the field naming the Work (`extra.eli_work`); a search then answers a date by validity and shows one version per Work by default (05 §5.1, 07 §7.3). The end of a version's validity is derived by the peer and is in no record |
| `annotates` | object (version 7) · list (version 9) | annotations Codex only | `{collection_id: id, from_snapshot: snapshot id}` — the TARGET collection an annotations collection makes claims about, and the target snapshot the claims were checked against and hold from. *Amended 2026-11-18* (version 12): a target may carry `select` `{id: string, version: integer ≥ 1, sha256: <64 hex>}`, the rule choosing which of the target's records the claims are about — its name, its version and the sha256 of its bytes exactly as written (for wiki-gutenberg, docs/notes/wiki-gutenberg-selection.toml). A SELECTION, not a pruning: every record of the target stays, and the claims are made about the selected ones (invariant 11: a rule is written in the Codex before it applies). ABSENT, never null, on a target taken whole; an unknown key below version 12; inside `collection_id`, so another rule names another collection. Where the rule's bytes travel with the SHARD is open (to be built before the first publication) (02 §2.10; *amended 2026-10-09*). At version 9 (*amended 2026-10-20*) a LIST of such objects in a fixed order, one per target — wiki-gutenberg annotates gutenberg (the text) and wikidata (the entities); a claim's end names its target by the uid's plugin prefix, so no index is carried in the claim. Required and non-null at version 7; ABSENT, never null, below it — like an engine's `options`, so that every Codex already written keeps its bytes. An annotations Codex is also fixed in the rest: `plugin` `"annotations"`; `origin.spec` `{source_id: "annotations", nonce: <32 hex digits>}`, `unit` `"file"`, `cutoff_rule` `"record-date"`; `record_line` 1; `modality` `"text"`; `erasure` `append-only` or `retractable`; `privacy` `public` or `restricted`; `publication` and `embedding` `"open"`; `facets` `[]`; `credits` exactly one `corpus` entry, the annotator; every lineage field, `derivation`, `certifier`, `content` and `profile` null; and `validation.checks` drawn from `roots`, `records`, `license`, `signature`. Anything else is refused |
| `step_of` | object | step-sister Codex only (version 13) | *amended 2026-11-29* (02 §2.7): `{collection_id, snapshot, method}` — the SOURCE collection, the source snapshot read, and the method that processes its records; ABSENT, never null, on every other Codex. Inside `collection_id`; NOT inside `space_id`, which is computed as any text space's (the method is upstream of the space) |
| `step_of.method` | object | with `step_of` | `{kind: "model", mode: "describe", model: {weights: "sha256:…", precision, label}, engine, prompt: {sha256, text}, decoding: {temperature: 0, seed, max_tokens, top_k: 1}, input: {max_side, format, resizer}, set, config: "sha256:…"}`. `mode` is a closed enum (`"ocr"` joins only with its own amendment, docs/notes/ocr-in-rage.md). `model.weights` is the LOAD's weights digest as the run the read gate passed states it — `H` over the canonical `{"${WEIGHTS}": …, "${WEIGHTS:MMProj}": …}` (below, `weights`; the same definition as `space.encoder.weights` for a loaded encoder), so the projector is covered by construction and has no key of its own; read from the run, never typed (*amended 2026-11-29*, review: Architecture's "A"). `config` stays beside it: the config pins which files the load names, the load digest pins their bytes. `precision` is stated, never defaulted (`"F16"`, …). `engine` is an engine block as `space.encoder.engine` (below), with the server's slots: the ONE engine that writes her records, its vendor's reproducibility mode in the model's env (invariant 12); nobody re-runs it, an optional re-read being qualitative (03 §3.2). `prompt.text` is byte-exact and `prompt.sha256` its hash; it is her source plugin's own prompt (`describe_prompt`), the platform's (`describe/method.json`) where the source supplies none, or an operator's file (`create step --prompt-file`) (*amended 2026-12-07*, operator: "each source supplies its own prompt, with an operator option"). Decoding other than greedy is refused at create. `input` is the figure's deterministic resize, fixed byte for byte (*amended 2026-11-29*, review): the figure is decoded, its EXIF orientation applied, an alpha channel composited over white, then converted to 8-bit RGB (no colour profile applied); if its longer side L exceeds `max_side`, it is scaled so that side is `max_side` and the other S is `max(1, round(S × max_side / L))` (round half to even), with the resampler `resizer` names (`"pillow-<version>/lanczos"`: Pillow's `Image.resize` with `Resampling.LANCZOS` at that exact version, the one the platform image pins); it is never enlarged. The engine receives those pixels encoded as `format` (`"png"`). `extra.consistency.input_sha256` (§9.5) is SHA-256 over the PIXELS, not the encoded file: the RGB8 buffer, rows top to bottom, three bytes per pixel, the width and height being fixed by the rule above — so an encoder's version cannot move it, and a peer holding the figure and the resizer reproduces it. Her method makes no thumbnail: `thumbnail` is an unknown key, refused (*amended 2026-11-30*, 05 §5.3's view). `set` is the read set's id: `describe/<set>.jsonl` in the platform image, its figures' sha256 listed (03 §3.2 `read-gate`). `config` is the sha256 of the describer's model file as the node serves it (its YAML: weights, projector, precision, engine options, seed, temperature 0, `parallel:1`, the prompt cache off) — its `parallel:<n>` read as `parallel:1` before hashing (*amended 2026-12-14*, operator: "Make the describer read several figures at once"; docs/notes/describer-slots.md): the slots are the run's, measured by the read gate at the run's own slots, never the method's — Louise's own configuration names the model (operator, 2026-11-29, option B) `check` is optional (*amended 2026-12-06*, operator "B": "cross check that in the description the name of the author and the date of the artefact, if any, match the metadata, otherwise fix it"): `{version, fields: {makers: [path, …], begin, end, date}, prompt: {sha256, text}}`. `fields` names the SOURCE record's paths (a §9.5 key, `creators` or `date`, or `extra.<key>`; `begin`, `end` and `date` may be null) that state who made the work and when — the source plugin's `attribution_fields` where it states them (the Met: `creators`, `extra.artistDisplayName`, `extra.artistAlphaSort`, `extra.objectBeginDate`, `extra.objectEndDate`, `extra.objectDate`), §9.5's `creators` and `date` otherwise. A path may go on into an `extra` value, `extra.<key>.<sub>…`, reading `<sub>` of every item where the value is a list (*amended 2026-12-12*, Architecture, for the Louvre, whose `date` holds a notice's first start year alone and none before year 1: `extra.dateCreated.startYear`, `extra.dateCreated.endYear`, `extra.displayDateCreated`); it is JSONPath's `$.extra.<key>[*].<sub>` (RFC 9535), member names and array wildcards only. A path that reads several years spans them, `begin` the least and `end` the greatest, and several displays of `date` are joined by `"; "`; a scalar reads as before, so no held method's verdict moves and `version` is unchanged — a node that predates the amendment refuses such a path at validation, never misreads it; a maker named as no one ("Unidentified artist", "Anonymous, …") and a begin and end both 0 state nothing. `version` names the matching rules (app/hold/attribution.py, version 1): a reading's quoted signature or authorship phrase whose name is none of the record's makers, or a year, decade or century outside the record's [begin, end], DISAGREES; what the record does not state is never contradicted. Version 2 (*amended 2026-12-07*, operator "A": 28 of campaign 1's 173 wrong claims contradicted the record's object name or medium) may add `fields.object` (paths: `title` or `extra.<key>`; the Met: `extra.objectName`, `title`, `extra.classification`) and `fields.medium` (an `extra.<key>`; the Met: `extra.medium`): a kind of object the reading says the work IS that none of the record's names is, and a material it says the work is made of that the medium neither names nor covers, also DISAGREE (app/hold/object_check.py: hand-made subsets of the Getty AAT; flat works' media and textiles unchecked). Version 3 (*amended 2026-12-07*, operator "Run unattended", after campaign 2 measured version 2 fresh: half its flags false, a fifth of the record's contradictions caught) replaces it: a medium that leaves its materials open ("various materials") and a material said of a part contradict nothing; fibres are checked where the medium names fibres alone; a print's technique ("likely an etching") disagrees with the technique its medium names; the rules' bytes are pinned per version (`object_check.DIGESTS`). Version 2 was never held by a collection and is refused. A version-1 check reads neither and is applied as it was. A reading that disagrees is answered once more in its own exchange — the method's prompt with the figure, the model's text, then `prompt.text` (byte-exact, `{record}` and `{disagreements}` filled), with the same decoding — and what still disagrees, or the whole first text where that answer is refused, empty or cut, loses its sentences (§9.5 `extra.check`). It is inside `collection_id` and outside the read gate: the gate validates the RUN, the correction being one more prompt on it |
| `reliability` | list | derived-work Codex only (version 14) | *amended 2026-12-07* (operator: "Embed the default reliability index in the codex"; "Yes, the model and prompt in the key"; 02 §2.10; docs/notes/reliability-index.md): the DEFAULT reliability index, the author's scored campaigns of the methods whose claims the collection holds, one entry per (method, stratum): `{method: "sha256:…", stratum: {<field>: <string>, …}, units: [[good, wrong, unsure], …], sample: {id: string, seed: 64 hex or null}, rubric: {sha256, text}, scored: "YYYY-MM-DD", carried_from: "sha256:…" or null}`. `method` is `H` over the canonical JSON (§9.1) of the AUTHOR the claims carry (*amended 2026-12-12*, the operator: "the reliability index is to deal with the error rate of the machine made descriptions and derives from a profiling campaign we did. Future models or human made descriptions will have an higher reliability index; for the same reason the author tag must be implemented as in the met described"; docs/notes/reliability-index.md §3): for a step-sister her descriptions' author tag, `{kind: "model", id: <step_of.method.model.label>, model: <step_of.method.model.weights>, prompt: <the prompts' digest>}` (docs/notes/step-sister-authors-amendment.md §2's `extra.method`), for an annotations collection a claim's author: a model claim's `{kind, id, model, prompt}` of its `method` (§9.5, claim records; its `version`, the code around the model, and `temperature` are not the author), a matcher's whole `{kind, id, version}` (a matcher's code is its author), and no index for a `wikidata` or `human` claim (1.0 by rule). The prompts' digest covers EVERY prompt the model answers while making the content, `{name: <sha256 of its text>}`: one prompt, `"sha256:" + <its hex>`; several, `H` over the canonical JSON of `{name: "sha256:<hex>"}` — a step-sister's `describe` (`step_of.method.prompt`) and, where she has an attribution check, `check` (`step_of.method.check.prompt`). So a new model (a quantisation is another weights file) or any changed prompt is a new author with no index until its own campaign; what the platform's code sets around the model (decoding, input, the read set, the check's fields and cut, a claim method's `version`) moves no key (the operator gave louvre-described, whose check reads other fields, the Met's index); and two step-sisters one author described hold one index. Two keys written before are read, never written again: `H` of a step-sister's WHOLE `step_of.method` (met-described, 2026-12-08) and her tag with the describe prompt alone (2026-12-12, 9151ab99); `hold collection refit <name> --reliability-of <name>` re-keys it (07). `stratum` names fields of the SOURCE record (a §9.5 key, `extra.<key>`, or a named platform derivation over the record's own fields, `derive:<name>@<version>`, deterministic and versioned like a chunker) and the values that select it, the values the record stated in the snapshot the method read (`step_of.snapshot`; for an annotations collection, the claim's source snapshot), read from the corpus alone; every entry of one method names the same fields as, or a superset of, another entry's, and a record takes the most specific entry it matches — two entries whose field sets neither contains the other are refused. An entry's sample is drawn from the records that take it, and a unit is counted in that one entry (*amended 2026-12-07*, the Image and Gutenberg-data sessions). `units` is one triple per sampled unit (an object, a book), its claims counted good, wrong and unsure (an unverifiable claim is unsure), in the sample's order: never R, never an interval, which a reader computes: R = Σ good / Σ all; the interval is a bootstrap over the m units with at least one claim — seed = the raw 32 bytes of `H(method ‖ C(stratum) ‖ C(units))`, C(x) the canonical JSON text of x — §9.1's one concatenation, SHA-256 over the canonical JSON array of the three strings, never their bytes joined end to end (*amended 2026-12-12*: the reader had joined them; gutenberg-data found it); resample r ∈ [0, 10000) draws m units with replacement, draw j being the j-th 8-byte big-endian word of HMAC-SHA256(seed, u32be(r) ‖ u32be(b)), b = 0, 1, … (an HMAC counter-mode stream after NIST SP 800-108; its message is the eight bytes of the two counters, not §9.1's `H`), mod m; each resample's Σ good / Σ all as an exact fraction; sorted ascending, the bounds are the values at 0-based indexes 250 and 9749, rounded half to even at display; fewer than two units, no interval (docs/notes/reliability-index.md §5, *amended 2026-12-07*). `sample.id` names the drawn sample, `seed` its draw where it was drawn by §9.1's sampler; `rubric.text` is the scoring instructions byte-exact and `rubric.sha256` their hash. `carried_from` is the method digest whose outputs on this very sample this method's equal byte for byte, its counts carried (RULE 1); null otherwise. `hold collection refit <name> --reliability-of <sister>` writes the entries of her author that another step-sister holds, byte for byte — its pooled entries alone (`stratum` {}: a stratum names that sister's own record fields); another author is refused (07, *amended 2026-12-12*). A chain of methods is one method here, scored end to end; no entry is a product of others. Sorted by (`method`, canonical `stratum`) bytes; no two entries share both. ABSENT, never null, where no campaign is scored and below version 14. Inside `collection_id`: the default is fixed with the collection, and a later scoring, the author's own included, is a review (§9.8 `reliability`), never a move of it (*amended 2026-12-08*, the writer built, app/hold/reliability.py: `method` enters the interval's seed as its text, `sha256:<hex>`, as it stands in the entry; a version-14 Codex is written and read for a STEP-SISTER in this build, an annotations collection's at 14 refused until its campaign exists; `hold collection refit <name> --reliability FILE` writes it, 07) |

The relations are exclusive in this way: a daughter has `continues` and
`continues_through`; a sister has `derived_from` and, when it was made with
`--space-from`, `space_from`; a corrective sister has `derived_from` and
`replaces`; a root has none of them. Any other combination is refused.
`credits` descends by KIND, because the three kinds have three
lifetimes. The `corpus` and `community` entries are the same on every
relative without exception — a daughter, a sister in any space, a
corrective sister: the corpus is the same corpus, and the community will
embed for whichever of them accepts community vectors, so neither credit
is inherited work that a new space could leave behind. The `archive`
entries are: a daughter's equal her mother's, since she inherits the
vectors; a sister's equal her sister's when her `space_id` matches her
sister's and are her own recipe's when it does not, there being no third
case; a corrective sister has none, since it starts from zero (02 §2.7).
So `credits` is never `[]` — the corpus entry is always there — and the
part of it a relative may differ in is exactly the part that describes
vectors it did not compute.

**The origin block.**

| field | type | required | meaning |
|---|---|---|---|
| `spec` | object | yes | the identifying half of the acquisition spec, serialised as §9.17 fixes; a document whose text a credited archive supplies is located in that archive instead (06 §6.4), and the spec's shape does not change for it |
| `form` | string | yes | which origin form was taken and why, one sentence (06 §6.4) |
| `unit` | string | yes | how a record's origin bytes are reached, which is the cost of verifying one: `"file"` the origin publishes the document alone, `"container-member"` a container must be fetched to reach it, `"index-page"` an index makes the container seekable (06 §6.4), `"figure"` a step-sister's record is the reading of ONE figure of her source (*amended 2026-11-29*, 02 §2.7). It never changes what `origin_hash` covers — that is always the one document (02 §2.3) |
| `clock` | string | yes | IANA zone of the origin's clock: `"America/New_York"`, `"UTC"`, `"Europe/Rome"` |
| `cutoff_rule` | `"dated-dumps"` · `"update-files"` · `"record-date"` | yes | how the origin's state at the cutoff instant is enumerated (06 §6.2) |
| `jurisdiction` | string or null | yes | ISO 3166-1 alpha-2, for a legal corpus; `null` otherwise |

**The slicing block.** `keys` is the ordered list of slice keys; each
key has a block; `shard_records` and `order` close the part rule
(`shard_records` keeps the old word: bytes already written keep their
names).

| field | type | required | meaning |
|---|---|---|---|
| `keys` | list of strings | yes | slice keys in path order: `["year"]`, `["lang", "pages"]`, `[]` for one slice `all` |
| `<key>` | object | one per key | for a year key: `{field, bins}` — `field` names the record field read (`date`), `bins` is the list below; for an id-range key: `{field, bin: integer}` — the record's `native_id` divided by `bin` (`field: "id"`: the number of the entity's own id, wikidata's `Q42` → 42); for a language key: `{field: "lang"}`; for a FAMILY key (*amended 2026-10-24*, pack-format.md §2): `{field: "extra.claims", rule: "wikidata-families", map: "sha256:…"}` — the family the rule gives the record's own statements under the map pinned at creation, whose bytes are the SHARD member `slicing/<sha256 hex>.json` (§9.4, §9.16; app/plugins/wikidata/families.py) |
| `unknown` | string | yes | the slice a record joins when the key cannot be read: `"year=unknown"` |
| `parts` | object | no | `{rule: "content", min: integer, max: integer}` — parts cut by content (02 §2.2, *amended 2026-10-24*): a record ends its part when the part holds `max` records, or at least `min` and the first 8 bytes of SHA-256 over the record's uid (UTF-8), big-endian, are divisible by `shard_records − min`; `1 ≤ min < shard_records < max`. Absent: parts cut every `shard_records`, closed parts kept where they ended |
| `shard_records` | integer | yes | records per part: 30,000 for PubMed, 2,000 for Wikipedia, 50 for Gutenberg; 1,000,000 for a claims collection in Parquet (below) |
| `container` | `"jsonl"` · `"parquet"` | version 9 | the record parts' file form (§9.5 "The file"): the zstd-framed JSONL of every collection so far, or one Parquet file per part. ABSENT, never null, below version 9, where a Codex reads as `"jsonl"`; REQUIRED at version 9, which is written for every collection kind that declares it (*amended 2026-10-20*, operator: Parquet parts offered to every collection, not to annotations collections alone). Inside `collection_id`: the container is part of what a part's bytes are, though not of what its records are — `records_root` does not depend on it |
| `order` | `"bytes"` · `"numeric"` | yes | how records sort within a slice: UTF-8 byte order of `native_id`, or integer order of it |

The `bins` grammar, evaluated in list order over a year `Y`: `"<N"` —
one bin for every year before `N`, named `pre<N>`; `"<k>y<N"` — bins of
`k` years from the previous bound up to `N`, named `<lo>-<hi>`; `"1y"`
— one bin per year from the previous bound on, named `<Y>`. A slice
name is `<key>=<value>` for each key in order, joined by `/`:
`year=1975-1979`, `year=2023`, `lang=de/pages=3M` (`pages` = `native_id
// bin`, written with `M` for a bin of one million). A slice name
matches `^[A-Za-z0-9=_\-][A-Za-z0-9=_.\-]*(/[A-Za-z0-9=_\-][A-Za-z0-9=_.\-]*)*$`;
it becomes a directory under `records/`. A segment of exactly 16
lowercase hexadecimal characters is refused, because it is the shape of
a `<space>` segment and would read as one in a member name (§9.16; until
2026-10-08 it collided `index-<slice>` with `index-<space>`).

**The space block.**

| field | type | required | meaning |
|---|---|---|---|
| `encoder` | object | yes | `{weights: "sha256:…", engine: <engine>, label: string}` — the weights digest (below: of the file, or of the directory where the model is one), the engine the reference vectors were computed with (below), and a readable label without guarantee. The engine's image is named here and nowhere else: `toolchain` pins the platform build only (02 §2.1), and §9.18 would refuse a Codex carrying a third `toolchain` key |
| `dim` | integer | yes | vector width as stored |
| `dtype` | `"f16"` · `"f32"` · `"i8"` · `"i5"` · `"i4"` | yes | storage type of vectors. The three integer types are quantised and carry a per-vector scale beside them (§9.6, §9.7); a space in one of them is normally reached by the top-level `derivation` above rather than by an encoder, because few encoders emit integers |
| `ctx` | integer | yes | the encoder's input window in tokens; a chunk is truncated to it. *Amended 2026-10-18* (docs/notes/char-cut-truncation.md): HOW is part of the function, so the space states it. A space that cuts by tokens has the encoder cut, with the model's own tokenizer, the platform sending the chunk whole with `ctx` as its window; every space before that day is cut by the platform to about `ctx` x 4 characters, which is how its calibration reference was made, and stays so. The field naming the cut is `cut`, below |
| `exactness` | `"exact"` | version 10 | what every run contributing to the space must reproduce (03 §3.3, CLAUDE.md invariant 12): `"exact"`, its own bytes — the two single-text passes, every fresh load and its batched answers byte-equal to its single-text ones; a near-exact run contributes nothing to such a collection, and a node's own `[encoder] exactness` may only be stricter. ABSENT, never null, below version 10, and absent means the rule: a run is admitted exact or near-exact (within cosine 0.99999 across orders, loads and batches, and at 0.999 against the stored CPU reference; docs/notes/near-exact-runs.md). Outside `space_id`, like the engine: it admits runs and does not change the function; inside `collection_id` (*amended 2026-11-01*) |
| `document` | object | version 11 | `{instruction: string}` — the text prepended to every DOCUMENT input of the space: a chunk, the calibration set at `create`, the gate's and the re-check's texts, a probe — as `query.instruction` is to a query, no separator added or trimmed, by the one client that sends documents. Nemotron's `"passage: "`. A model trained with a document prefix computes another function without it. Inside `space_id`: every document vector is a function of it. ABSENT, never null, below version 11 and where a space prefixes nothing; required at version 11, a non-empty text. A text form only: a space whose layers feed pairs declares none (*amended 2026-11-02*) |
| `figures` | object | version 16 | `{projector: "sha256:…", engine, input: {max_side, format, resizer[, grid]}, calibration: {set: "sha256:…", vectors: "sha256:…"}}` — how the space embeds the figures its records carry (`record_line` 2 or 3, §9.5), in the space its text is in: one vector per figure, by the LOAD of `encoder`'s weights with the projector file whose sha256 is `projector` as its `${WEIGHTS:MMProj}` — so the run that embeds a figure states the weights digest `H({"${WEIGHTS}": encoder.weights, "${WEIGHTS:MMProj}": projector})` (below, *the weights digest*), which binds both files — the input prefixed with `document.instruction` where declared. `input` is the figure's deterministic resize, the rule of `step_of.method.input` byte for byte, with two additions (*amended 2026-12-15*, operator: "Match the model: bicubic at 1120 … an image embedder must carry these information so that a collection using it adopts the optimal setting automatically. If the original image is smaller it shall not be upscaled"; docs/notes/figure-embeddings.md D10): `resizer` may name `"pillow-<version>/bicubic"` (`Resampling.BICUBIC`), and an optional `grid` (an integer, 1 ≤ `grid` ≤ `max_side`) replaces the size rule with the IMAGE EMBEDDER'S OWN: if L exceeds `max_side`, r = L / `max_side` and each side becomes ⌊side / r⌋ (refused where one reaches 0); then each side is rounded UP to a multiple of `grid` — the only enlargement, at most `grid` − 1 pixels a side, the one the engine makes to anything it is sent. A figure so prepared is one the engine copies rather than resamples (llama.cpp 7c02357, `mtmd_image_preprocessor_longest_edge`, Pixtral: 1,120, bicubic, a 28-pixel grid), so `input_sha256` covers the pixels the model sees. Where a recipe states no `input`, `hold collection new` writes the one the platform's image embedder of that `projector` carries (app/hold/image_embedders.py), `{max_side: 1120, format: "png", resizer: "pillow-<version>/bicubic", grid: 28}` for Nemotron 3.5.1's; an unknown projector gets the reading's rule. A value the recipe states wins, key by key. No Codex carrying `figures` had been written, so version 16 is amended in place (RULE 1). `engine` is an engine block as `encoder.engine`: the one the figure reference vectors were computed with, a backend engine (an image answer is certified by VeGa's wrapper) whose `options` carry `"MMProj": "${WEIGHTS:MMProj}"`. `calibration` is the image set's id and the figure reference vectors' hash (§9.12). `projector` and `input` are inside `space_id`; `engine` and `calibration` outside, as the text side's. ABSENT, never null, below version 16 and where a space embeds no figures; required at 16. A step-sister embeds none: her records carry no figures (*amended 2026-12-13*) |
| `cut` | `"tokens"` | version 8 only | how an input longer than `ctx` is cut: by the ENCODER, at `ctx` tokens of the model's own tokenizer — VeGa's wrapper in front of a backend engine, the platform sending the input whole with `ctx` as its window (03 §3.3), since the platform holds no tokenizer. Inside `space_id`. ABSENT, never null, below version 8, and absent means the platform's cut to about `ctx` x 4 characters that every space written before 2026-10-18 was calibrated through (*amended 2026-10-18*, docs/notes/char-cut-truncation.md) |
| `pooling` | string | yes | `"cls"`, `"mean"`, `"last"` — the pooling the encoder is run with |
| `normalise` | boolean | yes | whether vectors are unit-normalised before storage; `true` in every text space |
| `query` | object | yes | `{encoder: {weights, engine} or null, instruction: string or null}` — an asymmetric space's query encoder, with its own weights digest and engine, and its prefix; both `null` in a symmetric space |
| `tolerance` | decimal | yes | the cosine a vector must reach against the reference (03 §3.1) |
| `calibration` | object | yes | `{set: "sha256:…", vectors: "sha256:…", query_vectors: "sha256:…" or null, quorum: {n: 16, min_pass: 12}}` — the calibration set's id, the reference vectors' hash and, in an asymmetric space, the query reference vectors' (§9.12), and the quorum |
| `envelope` | id | yes | the hash of the envelope tensor in the calibration member (§9.12) |
| `epoch` | string | yes | `"0"` for a root; a daughter keeps her mother's AND a sister her sister's, so a sister of a corrective sister keeps the salted one and stays in that corrective sister's space (02 §2.7); a corrective sister's is `H(canonical JSON of {"replaces": <replaced collection_id>})`, written `sha256:…`. Any other value is refused |
| `evaluation` | object or null | yes | `{suite: {name, version, sha256, public}, metric, value: decimal, conditions: {…}, coverage_check: {targets, resolved}, run_by: key, run_at: time, tier: "reproducible" · "asserted"}`; `null` when no score is claimed |

**The engine.** How the reference vectors were computed, written out
whole so that anyone can compute them again (02 §2.4):

| field | type | required | meaning |
|---|---|---|---|
| `name` | string | yes | the serving software: `"llama.cpp"`, `"text-embeddings-inference"`, the name of a server the platform ships |
| `build` | string | yes | its build or release as the software names it — `"b10630"`, `"1.8.0"`, a commit |
| `variant` | string or null | yes | the variant of that build where the software publishes several — `"sycl"`, `"cpu"`, `"cuda"`; `null` where there is one |
| `image` | id | yes | the digest of the OCI image holding that build, the one that was run; for a backend engine, the digest of the backend's installed files (below). It must be obtainable (02 §2.4), and it travels like weights (04 §4.3) |
| `args` | list of strings | yes | the argument vector the engine was started with inside `image`, program first, in order. The weights file is written `${WEIGHTS}`, the listening port `${PORT}` and, in a backend engine alone, the backend's directory `${BACKEND}` (below), and nothing else in it names the host |
| `env` | object | yes | the environment variables set for the engine beyond the image's own, name → string; `{}` when none. On a card it carries the vendor's bitwise-reproducibility mode (`GGML_SYCL_ENABLE_DNN=0` on Intel SYCL, `ROCBLAS_DEFAULT_ATOMICS_MODE=0` on AMD ROCm; CLAUDE.md invariant 12, docs/notes/approved-encoders.md): a card engine without it states no run. Never a credential: the Codex is public |
| `options` | object | no | the options the engine received when it loaded the weights, for an engine a model runner loads by a call rather than by its argument vector — a LocalAI backend's `LoadModel`. They are the runner's record of that call as the runner sent it (for LocalAI, `load_options` in `GET /system`, `deploy/localai/patches/`), with the weights file written `${WEIGHTS}`, the runner's models directory `${MODELS}`, and every number that is not an integer as its decimal string (§9.1). The variables the runner sets in the engine's environment — LocalAI's `EnvVars` — are the engine's `env` and are written there only, never again among the options (operator, 2026-10-03). A second file the load opens — a LoRA adapter, a projector, a draft model — is written `${WEIGHTS:<field>}`, `${WEIGHTS:<field>[i]}` for a list (`${WEIGHTS:LoraAdapters[0]}`), and is part of the weights digest below; it must reach the engine as an absolute path, so that the file hashed is the file opened, and a relative name makes the run unstatable (amended 2026-10-31, operator: a LoRA "decouples the embedder from a tuning"). An option naming any other absolute path makes the run unstatable. ABSENT, never null, for an engine started by `args` alone, which therefore keeps the bytes and the `engine_id` it had in version 3 (operator, 2026-10-03). Never a credential |
| `device` | string | yes | the device the reference vectors were computed on, as its driver names it — `"Intel(R) Arc(TM) Pro B70 Graphics"`, `"cpu"` |

`name`, `build`, `variant` and `device` are readable; they are bound by
`image` and by the reference vectors, not by any check. `image`, `args`,
`env` and `options` are what a peer runs to reproduce the reference, and running
them on the named device is how a peer may get `space.calibration.vectors`
back bit for bit. **`engine_id`** = `H(canonical JSON of the engine
object)`. It names an engine wherever a producer's engine is recorded:
the bundle header (§9.7), attestations (§9.8), benchmarks (§9.9) and
calibration objects (§9.12).

**A backend engine** (*amended 2026-10-08*, docs/notes/vega.md). An
engine the model runner installed from its own gallery — a LocalAI
backend — and launches behind VeGa's wrapper (03 §3.3) is not in any
image the platform runs: the runner fetches it, upgrades it and moves
its tags as it likes (operator, 2026-10-08: no pinning). Its engine
object has the keys above, and the wrapper, which is the backend's
parent, writes them from what it launched, at every load:

| field | a backend engine's value |
|---|---|
| `name` | `"localai/<name>"`, `<name>` being the `name` the runner's install record (`metadata.json` in the backend's directory) gives, or the directory's name where there is no record |
| `build` | the `version` the install record declares; where it declares none — the case on the reference node — the first 12 hexadecimal digits of `image`'s tree digest, without its `sha256:` prefix. Never the record's `uri`, whose tag moves |
| `variant` | `null` |
| `image` | the **tree digest** of the backend's directory and of VeGa's wrapper (*amended 2026-10-31*), below — never the digest the runner's gallery wrote into the install record, which is the registry's word for a tag at install time and not a digest of the bytes on disk |
| `args` | `["${BACKEND}/run.sh", "--addr", "127.0.0.1:${PORT}"]`: the argument vector the wrapper started the backend with, from the backend's directory, as the runner starts one; `${BACKEND}` is the backend's directory, whose bytes `image` names, so the vector is relative to it as the options are to `${MODELS}` |
| `env` | the variables the runner set for the load — LocalAI's `EnvVars` — as for any engine the runner loads by a call; what the backend's own `run.sh` exports is inside `image` |
| `options` | the `ModelOptions` of the `LoadModel` call exactly as the wrapper received them, read as protobuf JSON with the protocol's field names and unset fields omitted, then written as the `options` row states. A field the wrapper's copy of the runner's protocol definition cannot name refuses the load: an option missing from the engine would be a declaration where 02 §2.4 asks for what ran |
| `device` | the card the backend's processes hold memory on, as its driver names it, read from their DRM clients; `"cpu"` when they hold none |

The run's `driver` (§9.12) is the driver the backend loads, which may be
one it carries rather than the system's.

The tree digest, `image`, is

```
image = H( canonical JSON of { <path>: <entry>, … } )
```

over every entry below the backend's directory, the directory itself
excluded, walked without following symbolic links, except the install
record `metadata.json` at the top level — the runner's note of the
install, not a byte the backend runs, so a reinstall of the same bytes
is the same engine. `<path>` is relative to the directory,
`/`-separated, UTF-8. `<entry>` is, for a regular file,
`{"type": "file", "size": <bytes>, "sha256": "<64 lowercase hexadecimal
digits of SHA-256 over its contents>"}` (*amended 2026-10-13*, operator:
the execute bit is out — on the reference node's NFSv4-ACL dataset ZFS
synthesises it, and across a reboot the same untouched files reported it
on 700 instead of 5,734, moving the engine's identity; a bit that cannot
change a vector is not part of what computes one — a program without it
does not start, loudly); for a symbolic link,
`{"type": "link", "target": "<the link's own string>"}`, never followed;
for a directory, an empty one included, `{"type": "dir"}`. Anything else
— a socket, a FIFO, a device — or a name or link target that is not
UTF-8 states no run. Owners, times and modes are not in it.
It is written `sha256:<hex>` like every `H`. It is not the weights digest
of a directory: that one refuses links and maps a path to a digest, this
one keeps links, because a backend is a program and its links are part
of it.

**The wrapper is part of the engine** (*amended 2026-10-31*, operator,
choice A). VeGa's wrapper decides what the backend is given: the cut to a
window, a pair's form. A change to it can change a vector, and the run
named only the backend's tree: a wrapper change (#110) left every run its
identity and its validation. So the same object also holds the wrapper's
package, the directory the runner launches the wrapper from:
- the wrapper's CODE, by an allow-list: every `*.py` file below the
  package, outside `venv/` (the third-party environment) and every
  `__pycache__`, and the top-level `run.sh` the runner starts, each as a
  regular file above, its path prefixed `/vega/` (a relative path never
  begins with `/`, so the two halves cannot collide). Nothing else the
  package holds: the wrapper's settings (`vega.json`), the install record,
  the digests it keeps, the receipts socket's directory, a kernel cache a
  model's environment may let the driver write there, a revision note.
  Each of those, hashed, would move the run under load;
- one setting of `vega.json`, the one that changes what is embedded: `cuts`
  as `"/vega/vega.json#cuts": {"type": "setting", "value": "<tokenizer or
  context_size>"}`.
The host's settings (the receipts socket, the cards) are not in it. A
wrapper change is therefore a new run of every backend behind it, gated
before a vector is written (03 §3.3).

A backend engine is told by its bytes: its program, `args[0]`, begins
with `${BACKEND}/`, which no other engine may carry, and its `image` is
then a tree digest and names no OCI image. It is admitted from Codex
version 6 and peer's calibration statement version 4 (§9.12, §9.18).

**A backend engine is archived.** The runner's gallery drops old
versions and moves its tags, and a verifier who wants the reference
vectors back needs the exact files the Codex names. So the node that
creates a Codex naming a backend engine keeps that backend's installed
directory for the Codex's life, as it keeps the platform image every
Codex names — on the reference node, beside those images on tank
(`louise-platform-images/`, deploy/reference/DEPLOYMENT.md). It
travels as an archive of the directory, whose own bytes are not the
identity: a peer that receives one unpacks it and computes the tree
digest, and that is the whole check. 04 §4.3's announcement and §9.16's
DHT key use the tree digest as they use an image's.

**The weights digest.** For a model held as one file — a GGUF —
`weights` is `H(bytes of the file)`. For a model held as a directory —
a Hugging Face snapshot, an OpenVINO IR beside its tokenizer — it is
`H` of the canonical JSON object that maps the path of every regular
file in the directory, relative to it and `/`-separated, to that file's
digest, `sha256:…`. A symbolic link is refused. Code the model loads
from its directory is a file like any other, because it is part of the
function: two copies that differ in it are two encoders. The same rule
gives the `weights` of a query encoder and of the run identity (§9.12).

A model loaded from SEVERAL files — weights and a LoRA adapter, a
projector, a draft model, each written `${WEIGHTS:<field>}` among the
`options` — has as its weights digest `H` of the canonical JSON object
that maps `${WEIGHTS}` to the digest above, each second file's
placeholder to that file's digest, and each option that says how much of
an adapter is applied (`LoraScale`, `LoraScales`) to its value as the
`options` write it. `W + s·BA` is one set of weights: a tuning applied
at another strength, or another tuning on the same base, is another
encoder and so another space. A load that names no second file keeps
the digest of its one file or directory (amended 2026-10-31).

**space_id.**

```
space_id = H( canonical JSON of
  {"cleaning_version": <int>,
   "encoder":          {"weights": "<space.encoder.weights>"},
   "layers":           <the layers list, byte for byte>,
   "space":            {"ctx", "dim", "dtype", "epoch", "normalise", "pooling", "query"
                        and, where the space declares them, "cut", "document" and
                        "figures" as {"input", "projector"}}} )
```

`cut` enters exactly where the space declares it (version 8): a space that
declares none hashes as it always did (*amended 2026-10-18*). So does
`document`, as the Codex writes it, `{"instruction": …}` (version 11,
*amended 2026-11-02*). So do `figures`' `projector` and `input` (version 16,
*amended 2026-12-13*): a space that embeds no figures hashes as it always
did, and one that does is another space, its text vectors byte for byte
the same function's.

`query` enters as the Codex writes it, except that a non-null
`query.encoder` is reduced to `{"weights"}`. `layers` carries each
layer's `input` from version 5, so the form the encoder is fed is inside
`space_id` (*amended 2026-10-08*).

Not `tolerance`, not `calibration`, not `envelope`, not `evaluation`,
not `work`: those are the contract around the function, not the
function. Not the `engine` and not the `label`: the engine is how the
reference was computed. Whether another engine computes the same
function is measured (03 §3.3), never declared (02 §2.4). `space_from` copies `space` and `layers` byte for byte and
never `cleaning_version`, which stays the one of the sister she is derived from (07 §7.3); `derive`
refuses when the named Codex's `cleaning_version` differs from hers, and
refuses in any case when the resulting `space_id` differs from the
source's. The `<space>` path segment is the first 16
hexadecimal digits of the digest.

**The validation block.**

| field | type | required | meaning |
|---|---|---|---|
| `checks` | list of check names | yes | the checks that apply, from 03 §3.2's table of plan checks, in the order they run. §9.8's table is wider: it adds the results that are never planned — `merge`, `forgery`, `withdraw`, `supersedes` — which a peer produces from what it finds, not from a plan |
| `sample` | object | yes | per sampled check, its size: `{"records": {"shards": decimal}, "chunks": {"shards": decimal}, "records-vs-origin": {"shards": decimal}, "vectors-sample": {"shards": decimal}}` — a decimal is a fraction of the snapshot's parts (the key stays `shards`), `"1"` is exhaustive. The plan sets how many PARTS a check samples and never how many chunks: `vectors-sample` draws sixteen per sampled part and passes on the quorum `{n: 16, min_pass: 12}` of 03 §3.3, the same sixteen T3 draws by the importer's private randomness (03 §3.5). A plan-set count would need a scaling rule for the threshold that a creator could get backwards — raising the sample to strengthen the check and weakening it instead — and would drift from T3, whose randomness is deliberately unpublished |
| `required` | list of check names | yes | certified collections: what must have passed before the collection is shown as certified (03 §3.7); `[]` on an open collection |

`validation.json` at the SHARD's root is this block written out in
canonical JSON for tools; `hold check` reads it and refuses to run when
its bytes differ from the block in the Codex (03 §3.2).

**lineage_id** is not a field. It is the `collection_id` of the root
reached by following `continues` only; a peer computes it from the chain
of Codexes it holds, and the chain travels with every Codex (§9.9,
`pull codex`).

**Recipe.** `hold collection create <plugin> --recipe FILE` reads a
TOML file whose tables and keys are the Codex fields the plugin does not
default (06 §6.6); the recipe is input, never hashed, never shared.

**What `hold collection show --json` prints.** One object: `{codex:
<the Codex>, collection_id, space_id, lineage_id, relation: "root" ·
"daughter" · "sister" · "corrective-sister", snapshots: [{snapshot_id,
hash, signatures: integer, held: boolean}], holdings: {slices: [...],
kinds: [...], members: integer}, license: {class, acknowledged: boolean,
time}, trust_level, certification: {certified_by, anchor_state} or null,
vitality: "actively-held" · "dormant", state: "refused" · "quarantine" ·
"in-use", reasons: [string…], origin_check: "passed" · "pending" ·
"acknowledged-unchecked" · "failed" · "not-planned"}`. `state` is the copy's state on
this peer (03 §3.6), derived when the command runs and stored nowhere;
`reasons` is empty exactly when `state` is `"in-use"`, and otherwise
names each test or acknowledgement the copy waits for, or why it is
refused (07 §7.8). `origin_check` is `"not-planned"` for a never-share
collection — a deposit collection (02 §2.9), whose origin is the client
that wrote it, so no `records-vs-origin` can run (operator, 2026-10-06).
Until 2026-09-19 this object carried `refused: string or null` in their
place. *Amended 2026-10-09*: it also carries `annotates`. For an annotations
collection (02 §2.10) it is `{collection_id, from_snapshot, target}`, where
`target` is the annotated collection's local name when this peer holds it
and null otherwise; for every other collection it is null. An annotations
collection's `space_id` is null. *Amended 2026-11-07*: it also carries
what this node embeds of what it holds (07 §7.8), as the slice scope and
the embed selection resolve it: `embed_slices`, the held slices embedded
(every held one where the file names none; `"all"` where the held slices
cannot be listed), `embed_slices_not_held`, what the file names that is not
held, and `embed_select`, `"all"` or `"smart"` — all null, `[]` for the
list, for a copy no collection file of this node names. *Amended
2026-12-19*: with `--card` it also carries `card`, the collection's card
as the Library's page renders it (07 §7.3 "One card") — the object
`app/node/collection_card.py` `card` returns, with `not_counted: [string…]`,
or `{says: string}` where this node runs no collection at that place. It
is a reading for display, printed and stored nowhere; its keys are the
page's and are not fixed here.

**Worked example.** The PubMed collection's Codex, abbreviated to the
fields that carry its choices (every other field is present in the file):

```
{"kind":"louise-codex","version":4,
 "descriptive":{"title":"PubMed","summary":"Every MEDLINE abstract, sliced by year, for biomedical retrieval."},
 "plugin":"pubmed",
 "origin":{"spec":{…ftp.ncbi.nlm.nih.gov/pubmed/baseline and updatefiles…},
           "form":"the XML baseline and update files, because the API paginates and the FTP files are checksummed",
           "unit":"container-member","clock":"America/New_York","cutoff_rule":"update-files","jurisdiction":null},
 "toolchain":{"platform_image":"sha256:1f…","mother_platform_image":null},
 "parser":{"id":"pubmed","version":4},"cleaning_version":1,"protocol_version":2,"record_line":1,
 "layers":[{"chunker":{"id":"abstract","version":1,"params":{}},"rule":"default"}],
 "slicing":{"keys":["year"],"year":{"field":"date","bins":["<1950","5y<2000","1y"]},
            "unknown":"year=unknown","shard_records":30000,"order":"numeric"},
 "space":{"encoder":{"weights":"sha256:e2…","label":"MedCPT-Article-Encoder",
                     "engine":{"name":"llama.cpp","build":"b10630","variant":"sycl","image":"sha256:8c…",
                               "args":["llama-server","-m","${WEIGHTS}","--embedding","--pooling","cls","-c","512","-ngl","99","-np","1","--port","${PORT}"],
                               "env":{"GGML_SYCL_ENABLE_DNN":"0"},"device":"Intel(R) Arc(TM) Pro B70 Graphics"}},
          "dim":768,"dtype":"f16","ctx":512,"pooling":"cls","normalise":true,
          "query":{"encoder":{"weights":"sha256:b7…","engine":{…the same, its own weights…}},"instruction":null},
          "tolerance":"0.95","calibration":{"set":"sha256:6b…","vectors":"sha256:d4…","query_vectors":"sha256:5e…","quorum":{"n":16,"min_pass":12}},
          "envelope":"sha256:77…","epoch":"0","evaluation":null},
 "work":{"tokens":40000000,"per":"P1M"},"modality":"text","erasure":"retractable",
 "validation":{"checks":["roots","records","chunks","records-vs-origin","vectors-sample","calibration","centres","labels","license","signature"],
               "sample":{"records":{"shards":"0.05"},"chunks":{"shards":"0.05"},"records-vs-origin":{"shards":"0.05"},"vectors-sample":{"shards":"0.10"}},
               "required":[]},
 "license":{"class":"red","terms_sha256":"sha256:b9…"},"privacy":"public",
 "update":{"cadence":"monthly","day":1,"grace_days":7},
 "publication":"open","certifier":null,"embedding":"open","succession":"frozen","content":null,
 "continues":null,"continues_through":null,"origin_reachable_until":null,
 "derived_from":null,"space_from":null,"replaces":null,"profile":null}
```

`collection_id` is `H` of these bytes with the keys sorted, the
whitespace removed and the `descriptive` block dropped; `codex_hash` is
`H` of the file exactly as written, `descriptive` included; the space
segment under `vectors/` is the first 16
digits of `H` over `{"cleaning_version":1,"encoder":{"weights":"sha256:e2…"},
"layers":[…],"space":{"ctx":512,
"dim":768,"dtype":"f16","epoch":"0","normalise":true,"pooling":"cls",
"query":{"encoder":{"weights":"sha256:b7…"},"instruction":null}}}` — the
engine nowhere in it.

## 9.4 The snapshot file and its sidecar

**Paths.** `snapshots/<snapshot_id>.json` — the snapshot, canonical
JSON, no signature inside; its hash is `H(bytes of the file)`.
`snapshots/<snapshot_id>.sig.json` — the sidecar of signatures, a set
that grows and is never hashed. Superseded record parts keep their old
bytes beside the new ones (§9.5), so every snapshot in the chain stays
servable and checkable.

**The id.** A snapshot is named for the period of the collection's
cadence that CLOSED at its cutoff instant, and the cutoff is 00:00:00 on
`update.day` of the period that follows, in `origin.clock`.

| cadence | cutoff | id | example |
|---|---|---|---|
| `monthly` | 00:00:00 on day `update.day` (1–28) of month `M+1` | `YYYY-MM` of `M` | `2026-09-01T00:00:00 America/New_York` names `"2026-08"` |
| `weekly` | 00:00:00 on ISO weekday `update.day` (1–7) of ISO week `W+1` | `YYYY-Www` of `W` | `2026-09-07T00:00:00 America/New_York` names `"2026-W36"` |

Both forms are fixed-width, zero-padded and sort lexicographically
within a chain, which is all any DHT key (04 §4.2), path or member name
needs of them. A chain never mixes them: the cadence is in the Codex and
a daughter keeps her mother's. A record belongs
to the snapshot when the origin artefact it was parsed from is one the
Codex's `cutoff_rule` enumerates at that instant (06 §6.2).

*Amended 2026-10-23* (operator: annotations are updated, not replaced; 02
§2.10). An ANNOTATIONS collection's next snapshot may be written DURING
the period it names, not only after its cutoff: its origin is its
annotator, whose claims at the time of writing are the state, so no
cutoff passes over anything. Still one snapshot per period, consecutive in
the chain, and never ahead of the period open now.

*Amended 2026-12-08* (operator, through München: the Met's 174 objects
fetched after 2026-11's cutoff, which a step-sister reads only from a
snapshot). **A snapshot WITHIN a period.** After period `P`'s snapshot,
and while the next period `P+1` is still open, a collection may freeze
what it holds beyond `P` as a snapshot of its own, named `P.NN`:

| id | made | its `previous` | example |
|---|---|---|---|
| `YYYY-MM.NN`, `YYYY-Www.NN`, `NN` 01–99 | at any instant after `P`'s cutoff and before `P+1`'s: that instant is its cutoff | `P` for `.01`, `P.(NN-1)` after | `"2026-11.01"`, made 2026-12-08, follows `"2026-11"` |

The id sorts after `P` and before `P+1` (`"2026-11" < "2026-11.01" <
"2026-11.02" < "2026-12"`), so every rule above that reads "the newest"
or "the chain's order" off the ids holds unchanged, and a step-sister's
read takes it as her source's latest. `P+1`'s `previous` is the last
`P.NN`. Nothing in the snapshot changes: no field records the instant,
so an as-of day (05) resolves to period snapshots only, and `P.NN`
answers none. Refused, nothing written (`hold snapshot create
--snapshot P.NN`, 07 §7.3): on an annotations collection (it writes the
open period during it and never needs one); where a later snapshot is
held; where it extends a chain whose newest is not the one right before
it; and once `P+1`'s cutoff has passed — `P+1`'s own snapshot is then
the one to make. A FIRST snapshot takes the id it is given, as a
period's does (a carry names its predecessor's — unless the records it
seeds reach past that period's record-date cutoff, 06 §6.2, as a
predecessor's snapshot made before 2026-12-12 can: they are then what
was held at an instant after it, and the seeded snapshot is `P.01` of
the first period whose own cutoff they do not pass; amendment
2026-12-17, RULE 1, gutenberg-nemo's `2026-10` holding 121 books issued
2026-11-01..15). It is announced in the
DHT under `P`'s keys (04 §4.2), where a searcher probes; a pull then
answers the newest. A fetcher walking back from `P+1` asks `P`,
`P.01`, … in order until one hashes to `P+1`'s `previous`.

**Fields.**

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-snapshot"` | yes | |
| `version` | `2` | yes | version 1 is this object without `figures`. A platform writing this document's format writes 2 for every collection, with `figures: []` where there are none; snapshots already written stay 1, and a chain links by `previous` hash rather than by version, so nothing is re-issued (§9.18) |
| `collection_id` | id | yes | the Codex this snapshot applies |
| `snapshot_id` | `YYYY-MM` or `YYYY-Www`, or either with `.NN` | yes | by the cadence, above; `.NN` for a snapshot within a period (*amended 2026-12-08*) |
| `previous` | id or null | yes | the hash of the snapshot before; `null` on a root's first; on a daughter's first, the hash of the snapshot named by the Codex's `continues_through` |
| `origin_run` | string | no | for a dated-dump origin, the run this snapshot's records were built from (Wikimedia's `20261101`): the last run before the cutoff (02 §2.2) that carries the collection's files, or, while that run is not complete, a newer one that completes first — never an older one (*amended 2026-11-17*, operator: "if the current dump fails, don't use an old dump"; docs/notes/collection-updates.md §6). Absent for other origins, and on snapshots made before the field: their run is the Codex's `files` (*amended 2026-11-17*, operator: B) |
| `shards` | list of part | yes | every record part the snapshot consists of, sorted by (`slice` bytes, `n`); the key keeps the old word |
| `relations` | list of relation part | yes | the relations parts (§9.14), same order; `[]` when the collection has none |
| `figures` | list of figures part | yes | the figures containers (§9.5), same order; `[]` when the collection carries no plates — which is every collection whose Codex has `record_line` 1 — and on every snapshot of a collection whose Codex marks figures origin-only, whose containers stay on each node (§9.5, *amended 2026-12-11*) |
| `files` | object | yes | every whole-collection member with its transport root: `{"validation.json": {root, bytes}, "LICENSE-TERMS": {root, bytes} or null, "LICENSE-TERMS-OWN": {root, bytes} (a step-sister only, her own licence, ODbL 1.0, §9.13; absent on every other collection — *amended 2026-11-29* as `LICENSE-TERMS-METHOD`, *2026-12-06* as her own), "calibration/<set>.safetensors": {root, bytes}, "calibration/<set>.sig.json": {root, bytes}, "seals/<snapshot_id>.json": {root, bytes} or null}`, and `"slicing/<sha256 hex>.json": {root, bytes}` where the Codex's slicing block names a family map (§9.3; required then, absent otherwise — *amended 2026-10-24*). And `"select/<sha256 hex>.toml": {root, bytes}` for each selection rule an annotations Codex's targets pin (`annotates[].select`, §9.3): the rule's bytes as `--select` gave them, hashing to the pin; required then, absent otherwise (*amended 2026-11-23*, operator: "A" — a peer reads which records the claims are about from what it downloaded, as it reads `LICENSE-TERMS`; `hold check`'s `roots` fails a copy whose rule is missing or another). A SHARD file that is neither here, nor a part that a `shards`, `relations` or `figures` entry names, nor a file of the `rage-settings` member (§9.19) is not a member and is not served (07 §7.8). An annotations collection (02 §2.10) has no space, so its `files` carries no calibration entries: `validation.json`, `LICENSE-TERMS` and the seals file, the last two null when it is green and open (*amended 2026-10-09*), and the members of the selection rules its targets pin, where they pin any (*amended 2026-11-23*) |
| `delta` | object | yes | `{added: [uid…], changed: [uid…], tombstoned: [{uid, reason}…]}`, each list sorted by uid bytes; `reason` is `"retracted"` (the origin says the record should not have existed), `"withdrawn"` (the origin no longer supplies it) or `"pruned"` (the origin still supplies it and a pruning rule the collection's guidelines write — invariant 11 — now leaves it out; operator, 2026-12-18) |

A part entry:

| field | type | required | meaning |
|---|---|---|---|
| `slice` | string | yes | the slice name (§9.3) |
| `n` | integer | yes | the part number within the slice, from 1; the file is `records/<slice>/<n as five digits>.jsonl.zst` — `.parquet` for a collection whose Codex declares `slicing.container: "parquet"` (§9.3, §9.5 "The file (B)"; *amended 2026-10-20*). The entry carries no container key: the Codex says it, once |
| `root` | id | yes | the BitTorrent v2 pieces root of the stored part file, `.jsonl.zst` or `.parquet` (§9.5) |
| `records_root` | id | yes | SHA-256 over the part's `content_hash` values as raw 16-byte digests concatenated in record order |
| `first_id`, `last_id` | string | yes | the `native_id` of the first and last record |
| `records` | integer | yes | records in the part |
| `chunks` | integer | yes | chunks over all its records under the Codex's layers |
| `chunks_root` | id | yes | SHA-256 over, in chunk order, each chunk's id as UTF-8 bytes followed by the raw 16-byte BLAKE2b-128 of its text. It depends on the records and the Codex's layers alone — exactly as the `chunks` count above already does — so "the snapshot is records only" (02 §2.2) still holds, and computing it costs the chunking pass the count costs anyway |
| `tokens` | integer | yes | `chunks × space.ctx` — the upper bound §4.5 and §4.7 use |
| `bytes` | integer | yes | size of the stored file |
| `toolchain` | `"own"` · `"mother"` | yes | which `platform_image` produced it: the Codex's own, or on a daughter the mother's for inherited parts |
| `writer` | string | no | the zstd that compressed the file, as `"pyarrow <version>"` (the library bundles zstd and does not export its version); a part whose root the previous snapshot listed keeps that entry's. A peer rebuilding the part from a patch (§9.9) matches the root for certain only under the same writer. Absent in snapshots written before 2026-10-12, whose bytes stay as they are (amended 2026-10-12, operator) |

A relations part entry has `slice`, `n`, `root`, `edges` (integer) and
`bytes`; it sits beside the record part of the same slice and number.

A figures part entry has `slice`, `n`, `root`, `figures` (integer) and
`bytes`, and sits beside the record part of the same slice and number,
holding every plate that part's records name (§9.5). Its `root` is here
rather than in a sharer's digest for two reasons: the container is
re-issued exactly when its part is, so it costs a snapshot nothing to
carry what it is already carrying; and a peer can price the plates —
often the larger half of a collection — before it fetches one byte. The
entry carries no digest over the figure hashes themselves: those are on
the record lines, whose part `root` this snapshot already fixes and a
certifier already signs, and a second digest over them would be a second
answer to a question that has one.

**Parts, exactly.** Within a slice, records sort by `native_id` under
`slicing.order`; they are cut every `shard_records` records; parts are
numbered from `00001` in that order. A later snapshot re-issues a
changed record's part under the same number with a new `root`; a new
record whose id falls in a closed part's range — `[its first_id, the next
closed part's first_id)`, the first closed part owning every id below its
own — re-issues that part one record larger (02 §2.2, *amended
2026-12-09*); other new records fill the slice's open part — its highest-numbered, and the
only one that has not yet held `shard_records` records — re-issuing it
under its number, and open a new number only once it is full. Having
held that many closes it for good: dropping a tombstoned record at a
later re-issue leaves it short and it is never refilled, so "open" is
a part that has never been full, not one that is not full now; a
tombstoned record leaves its part in the snapshot that tombstones it,
re-issuing the part (02 §2.2, *amended 2026-11-07*, operator: B). The set
of parts re-issued
by a snapshot is the set whose `root` differs from the same `(slice, n)`
in `previous`; nothing lists it separately.

**Chain rules.** Consecutive snapshots have consecutive ids — the next
period of the collection's cadence, `2026-08` then `2026-09`,
`2026-W36` then `2026-W37`, or the next snapshot within the period,
`2026-08` then `2026-08.01` then `2026-08.02` then `2026-09`
(*amended 2026-12-08*); each names
the hash of the one before; all name one `collection_id`, except a
daughter's first, whose `previous` belongs to the Codex named by
`continues` and whose inherited parts carry the mother's roots and
`toolchain: "mother"`. A peer applies a snapshot only when it holds the
one `previous` names.

**Re-running `hold snapshot create`.** For an id that exists: identical
bytes → nothing to do, exit 0; different bytes → refused, exit 2, the
first differing part named, and the id a snapshot within the period
would take where one may be made (`--snapshot 2026-11.01`, *amended
2026-12-08*); while the fetch for that cutoff is incomplete → deferred,
exit 3 (07 §7.7).

**The sidecar.**

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-snapshot-sig"` | yes | |
| `version` | `1` | yes | |
| `snapshot` | id | yes | the hash of the snapshot file these signatures cover |
| `signatures` | list of `{key, time, sig}` | yes | sorted by (`key`, `time`); `sig` is over `"louise/snapshot/v1" ‖ 0x00 ‖ <the 32 raw bytes of snapshot>` |

A signature says *I computed this too* (02 §2.2); a signature by the
Codex's `certifier.key` is the certification. Two peers merge sidecars
by union; a signature whose `snapshot` does not equal the file's hash is
dropped. A snapshot arriving without any verified signature is held in
staging and not promoted (04 §4.3).

**Worked example.** PubMed, the snapshot closing at the September cutoff:

```
{"kind":"louise-snapshot","version":2,"collection_id":"sha256:9d3e…41ab","snapshot_id":"2026-08",
 "previous":"sha256:51c0…2e7a",
 "shards":[{"slice":"year=1975-1979","n":1,"root":"sha256:0be4…","records_root":"sha256:a91c…",
            "first_id":"1","last_id":"137402","records":30000,"chunks":30000,"tokens":15360000,
            "bytes":10485760,"toolchain":"self"}, …,
           {"slice":"year=2026","n":3,"root":"sha256:7d20…","records_root":"sha256:44f1…",
            "first_id":"40931122","last_id":"40952017","records":18317,"chunks":18317,"tokens":9378304,
            "bytes":6291456,"toolchain":"self"}],
 "relations":[],
 "figures":[],
 "files":{"LICENSE-TERMS":{"root":"sha256:b9…","bytes":4210},
          "calibration/6b1a3f0e9c2d4b7f.safetensors":{"root":"sha256:d4…","bytes":1573376},
          "seals/2026-08.json":null},
 "delta":{"added":["pubmed:40931122",…],"changed":["pubmed:38112034",…],
          "tombstoned":[{"uid":"pubmed:38004411","reason":"retracted"}]}}
```

Its sidecar after two peers computed it and a third signed it later:

```
{"kind":"louise-snapshot-sig","version":1,"snapshot":"sha256:c07d…",
 "signatures":[{"key":"ed25519:19…","time":"2026-09-01T05:40:02Z","sig":"…"},
               {"key":"ed25519:4a…","time":"2026-09-01T06:12:40Z","sig":"…"},
               {"key":"ed25519:c3…","time":"2026-09-03T11:00:19Z","sig":"…"}]}
```

## 9.5 Record parts

**Paths.** `records/<slice>/<NNNNN>.jsonl.zst` (`.parquet` under a Parquet Codex, §9.5 "The file (B)"; the superseded name below keeps the suffix) is the newest version of
part `n` of the slice. When a snapshot re-issues the part, the file it
supersedes is renamed `records/<slice>/<NNNNN>.<last snapshot id>.jsonl.zst`
— the last snapshot in which those bytes were current — and kept, so
that snapshot can still be served and checked (01, promise 7), for as long
as the plugin's `origin_versions` keeps it: always under `"history"`, not
past the next snapshot under `"replaces"`, and under
`"history-until-baseline"` until every record of it names an earlier
`origin_period` than the part's current version (06 §6.2, 02 §2.3;
*amended 2026-11-07*, operator: C).

**The record line.** One record is one line: a JSON object with exactly
these keys, written in this order, compact (no whitespace outside
strings), UTF-8 with non-ASCII unescaped, terminated by `\n`. The
order is fixed so that two writers produce the same bytes; a line is
canonical JSON with the key order fixed by this table instead of by code
point.

**Two shapes, and which one a collection uses.** A line has no version
field of its own: its shape is its Codex's `record_line` (§9.3), which is
`1` for a line without `figures` and `2` for a line with it. The Codex
carries it because the shape is fixed for a collection's LIFE — a
collection whose records gain plates is a new collection (02 §2.7), never
the same one amended — and the Codex is the only immutable per-collection
object there is. A reader therefore knows which shape to expect before it
fetches a single part, `codex.json` being one of the three members
fetchable before an acknowledgement (04 §4.4).

| key | type | required | meaning |
|---|---|---|---|
| `uid` | string | yes | `<plugin>:<native_id>` (06 §6.1) |
| `native_id` | string | yes | the origin's own id; a string always, even when numeric |
| `lang` | string | yes | ISO 639-1 (639-3 where no two-letter code exists); `"und"` when unknown |
| `title` | string | yes | cleaned; `""` when the origin has none |
| `creators` | list of strings | yes | in the origin's order; `[]` when none |
| `date` | string or null | yes | `YYYY`, `YYYY-MM` or `YYYY-MM-DD` |
| `subjects` | list of strings | yes | in the origin's order |
| `keys` | list of strings | yes | canonical ids `<namespace>:<id>` the document is about (06 §6.5); sorted by bytes |
| `sections` | list of `[heading, text]` | yes | the cleaned text in order (06 §6.1): UTF-8, NFC, LF newlines, no trailing whitespace on any line; `[]` on a pointer record |
| `figures` | list of figure | `record_line` 2 only | the plates this document carries, in `seq` order; `[]` when it has none, and `[]` on a pointer record. A collection whose Codex marks figures origin-only (§9.3, version 15; docs/notes/origin-only-content.md) names them here like any other (*amended 2026-12-11*, Architecture, the operator's choice A, replacing the same day's `[]` on every record): the pictures its node holds, each by `hash`; the containers that hold the bytes are never published (§9.7). An entry NAMES a figure and never holds it — the bytes are the member `figures-<slice>` (§9.16), which a peer may hold or not. Absent entirely where `record_line` is 1 |
| `extra` | object | yes | plugin-defined, fixed keys; **everything the origin asserts about the entity that the keys above have no home for** (01 promise 9, 06 §6.4) — ids, publication details, classifications, keywords, an author's identifiers. Its keys are fixed for the collection's LIFE, so a field omitted here is not deferred: adding one bumps the parser and mints a new `collection_id` (§9.3, 02 §2.7). The deposit plugin's are 06 §6.7's: a collection answers at the parser version its Codex names, so one created before a key was added keeps the shape it had (amended 2026-10-25, operator: "Keep all", which added a source page's `html_*`). `origin_url` on a red-class source; `in_force` on a legal source; `seal` on a certified source whose origin file carries a seal, holding that file's `file_hash` (§9.15); `reason` never (a reason belongs to the tombstone) |
| `origin_gaps` | list of gap | `record_line` 3 only | WHAT THE ORIGIN DID NOT GIVE FOR THIS RECORD (*added 2026-11-28*, operator: "keep the record, mark it as degraded, mark the parts as missing and carry on"; "B"): one entry a part, `{"part": <the origin's own name for it>, "why": "absent" · "unreadable" · "unplaced" · "another's: <its key>" · "not-admitted"}`, sorted by `part` bytes — a package the origin lists and does not serve, a description it serves unreadable, a part it gives and its text places nowhere (*amended 2026-11-28*, operator: "if there is no mark there is no mark, consider the article degraded": an image no marker stands for is no `figures` entry), a file whose bytes are another entity's. *Amended 2026-12-11* (Architecture, the louvre rework's Q1): `"not-admitted"` — the origin gives the part and the collection's WRITTEN admitted rule does not let a node hold it (the Louvre's pictures: a credit outside its list, a protected work, one over the CGU's medium definition); no figure entry names it, its `seq` kept free, as for an absent one. `[]` on a record the origin gave whole. Not in `content_hash`: what the record holds is unchanged; what it lacks is said. A record holding a gap other than `"not-admitted"` is DEGRADED: the node asks its origin again only when the origin shows the entity changed (its listing's date, a newer dump), never on every pass. Absent entirely where `record_line` is 1 or 2 |
| `origin` | string | yes | the locator of this record's own origin bytes: their path relative to the origin base or their URL — a URL into a credited archive where that archive supplies the document's text (06 §6.4) — and where the document is a member of a container the path or URL followed by `#` and the plugin's member index (06 §6.4); or, for an origin of dated dumps, the unit named by the ORIGIN'S OWN STABLE KEY and resolved in the snapshot's run through the origin's own index (below, *amended 2026-11-17*, operator: "Choice B"); never an absolute local path |
| `content_hash` | BLAKE2b-128 | yes | below |
| `origin_hash` | BLAKE2b-128 | yes | BLAKE2b-128 of this document's own origin bytes, the ones `origin` locates — one record, one hash, whatever the origin ships them in (02 §2.3); a record without one is refused at build |

**A step-sister's record** (*amended 2026-11-29*, 02 §2.7). A §9.5 record
line at `record_line` 1, one per figure read — no plate: a preview of the
figure is a view, never hers (*amended 2026-11-30*, the operator: "the preview
thumbnail for the met go in the collection and not in met described"; 05
§5.3):

- `native_id` is a FUNCTION of the record's identity, never a counter: the
  first 63 bits of BLAKE2b-64(source uid ‖ figure sha256), as a decimal
  string — byte for byte (*amended 2026-11-29*, review): BLAKE2b with
  `digest_size = 8`, no key, no salt, over the bytes §9.1's one
  concatenation hashes, the canonical JSON of `[<source uid>,
  "sha256:<figure hex>"]`; the 8 digest bytes read as an unsigned
  big-endian integer and shifted right by one bit; written with no
  leading zeros, a 0 refused as a collision is — so the uid `step:<n>` is an integer as the text index and the
  vector table require; a collision is refused at build. A counter would
  renumber on a re-run, a recovered build or a second producer, and
  `records_root` with it.
- `title` is `""`; the hit names the source record at ask time, by key
  (05 §5.3).
- `sections` is `[["", <the method's text>]]`, byte-exact as the method
  answered after §9.5's cleaning.
- `origin` is the locator `<source uid>#figure=<sha256>`; `origin_hash` is
  BLAKE2b-128 of the figure's bytes, as everywhere.
- `extra` holds `source: {uid, content_hash, snapshot}` (the source record,
  its `content_hash` in the snapshot read), `consistency: {input_sha256,
  output_sha256}` (the figure's input after `step_of.method.input`, and the
  sha256 of the text — two hashes the producer writes, which prove
  consistency, not provenance: the provenance is the publisher's signature,
  since VeGa issues no receipt for a generative answer). A record names no
  run: its method is the Codex's (`step_of.method.config`).
- *Amended 2026-11-30* (the operator: met-described's grow choices, "exposed
  artifacts, 1 photo each; same, all photos; non exposed artifacts per
  category, 1 photo each; same, all photos"): `extra.source` may carry
  `slice`, HER slice for the reading, as her source's plugin names it
  (`read_slices`; the Met: `view=on/photo=first|more`,
  `view=off/department=<department>/photo=first|more`, on view where the
  record states a `GalleryNumber`, "first" the record's first figure read).
  Her parts are sliced by it (keys `view`, `department`, `photo`); a reading
  of a source plugin that names none is in slice `all`. It is written by the
  read run from the source record it read, and rewritten with `source` when
  a carried reading's object moves (it went on view): the text is the same.
- Under a method with a `check` (*amended 2026-12-06*), `extra` also holds
  `check`: `null` where the reading agreed with its record, else `{version,
  read, disagreed, corrected, correction, still, cut}` — the first text
  (`read`), what in it disagreed (`[{kind: "maker"|"date", said}]`), the
  correction's text (or `null`, `correction` saying `"refused"`, `"empty"`
  or `"cut"`), what still disagreed, and the sentences removed. `sections`
  is then the text after the check, and `consistency.output_sha256` its
  sha256; a text cut to nothing is `unread` `"empty"`. A collection whose
  method has no check holds no `check` key.
- **A refusal is a result.** A figure the method refused or answered empty
  is a record with `sections` `[]` and `extra.unread` `"refused"` or
  `"empty"`, its output's sha256 in `extra.consistency`; it is not retried
  until the method changes. Only an unreachable or crashed engine defers,
  and a deferred figure has no record yet; the snapshot names it unread.

**A git collection's record** (*amended 2026-11-29*, 06 §6.8). A §9.5
record line at `record_line` 1, one per entry and one per Python symbol
of the tree at the snapshot's run (§9.4 `origin_run`, a 40-hex commit),
and one per commit of the history that commit reaches (*amended
2026-11-29*, operator: "2A"):

- `native_id` is a FUNCTION of the record's identity, never a counter:
  the first 63 bits of BLAKE2b-64 over the canonical JSON of `[<path>,
  <qualname>]`, read as the step-sister's is (above, byte for byte),
  `<qualname>` `""` for a file's own record. `<path>` is the entry's path
  in the tree, `/`-separated (a path that is not UTF-8 is refused).
  A commit's is the same function over `["", <commit id>]`: no entry's
  path is empty.
  `<qualname>` is the symbol's dotted qualified name within its module
  (`ManifestConnection.execute`); a name defined twice in one file
  (`@overload`, a conditional definition) takes `~<n>` from its second
  definition on, in file order (`f~2`). A collision is refused at build.
  The uid keeps across commits while the symbol's body changes, so
  supersession works.
- `lang` is `"und"`: the tree states no language. `title` is
  `<path>` for a file's record, `<dotted module>.<qualname>` for a
  symbol (`app.db.ManifestConnection.execute`). `creators` and
  `subjects` are `[]`, `date` null — a tree states neither. A COMMIT's
  `title` is its message's first line, `creators` `[<author ident>]`,
  `date` the author's day in the author's own zone, `keys`
  `["git-commit:<id>"]`, `sections` `[["", <the message>]]`.
- `keys` is `["py:<dotted module>"]` for a Python module's record,
  `["py:<dotted module>.<qualname>"]` for a symbol, `[]` otherwise; a
  `py:` id is what an unresolved edge names (§9.14).
- `sections` is `[["", <the record's source text>]]` — the lines 06 §6.8
  assigns it, byte-exact after §9.5's cleaning, in file order; a
  Markdown file's sections are cut at its headings; a symbolic link's
  text is its target; `[]` for a binary file and a submodule.
- `origin` is `<path>` for a file's record and `<path>#<qualname>` for a
  symbol, RESOLVED IN THE SNAPSHOT'S RUN (the origin's own key, below):
  no commit, no line number, so an unchanged file writes the same lines
  in every snapshot. `origin_hash` is BLAKE2b-128 of the FILE's bytes at
  that commit, as git stores them (the blob) — every record of one file
  shares it, the file being the unit the parser consumed (Codex `unit`
  `"container-member"`). A commit's `origin` is `commit/<id>`, and its
  `origin_hash` BLAKE2b-128 of the commit object's own bytes (what `git
  cat-file commit <id>` prints).
- `extra` holds exactly these keys, every one on every record, null
  where it does not apply: `path`; `kind` (`"module"` · `"class"` ·
  `"function"` · `"method"` · `"file"` · `"binary"`); `qualname`;
  `lines` (`[first, last]`, 1-based, inclusive, of the record's own
  lines; for a module the file's span); `mode` (git's tree mode, six
  octal digits: `100644`, `100755`, `120000`, `160000`); `git_blob`
  (git's object id of the entry — a submodule's is the commit it pins: SHA-1 over the ASCII bytes `blob `, the file's length in
  decimal, one NUL byte, then the file's bytes — git's own object
  format, NOT §9.1's concatenation; 40 lowercase hex. A repository in
  git's SHA-256 object format is refused at create until amended);
  `size` (the file's bytes); `decorators` and `bases` (as written,
  in order); `signature` (the `def` line through its colon, as
  written); `all` (a module's `__all__` where it is a literal list of
  strings); `imports` (a module's record: its module-level imports,
  `[[<as written>, <to>], …]` in file order, once each — `<as written>`
  the module, or `<module>.<name>` for `from … import`, relative imports
  made absolute) and `calls` (a function's or method's record: the
  callees its body names, `[[<as written>, <to>], …]` in order of first
  appearance, once each, a call that makes no edge not listed) — `<to>`
  as 06 §6.8 resolves it against the tree at the run (*amended
  2026-11-29*, stage b). A commit's (*amended 2026-11-29*, "2A"):
  `commit` (its id), `tree`, `parents` (in order), `author` and
  `committer` (`{ident, time, tz}`: the identity as written, seconds
  since the epoch, the zone as git writes it, `-0000` kept), `encoding`
  (as the object names it, else null), `headers` (EVERY header of the
  object in stored order, `[[<name>, <value>], …]`, a value's
  continuation lines joined by LF — `gpgsig` and `mergetag` among them),
  `changes` (`[[<A · D · M>, <path>], …]` against the first parent, all
  added for a root commit, a rename a deletion and an addition, sorted by
  path bytes). A TAG's (*amended 2026-11-29*, operator: "Both recommend
  options"): native id over `["", "refs/tags/<name>"]`; `title` the
  name, `keys` `["git-tag:<name>"]`, `origin` `refs/tags/<name>`;
  `origin_hash` over the tag object's own bytes for an annotated tag,
  over the ASCII object id the ref names for a lightweight one; `extra`
  `tag` (the tag object's id, null when lightweight), `target` and
  `target_type` (what it names), `tagger` (`{ident, time, tz}`, null
  when lightweight or when the tag states none), `headers` (every header
  as stored). `lfs` (every record: `{oid, size, held}` for a Git LFS
  pointer, null otherwise) — the file's text, `size` and `origin_hash`
  are then the LFS OBJECT's, its sha256 checked against `oid` before it
  landed; `held` false where the LFS server says it does not hold it,
  and the record is the pointer.

**An origin named by the origin's own key** (*amended 2026-11-17*,
operator: "Choice B"; docs/notes/collection-updates.md §6). An origin of
dated dumps publishes the same documents again in every run, at other
places in other files. A record whose `origin` named the run's file and
the place in it changed at every run, and its part with it, whatever the
document did. Such an origin's record may instead name each unit by a key
the origin itself keeps across runs. The path is the run-free name of the
file the unit is read from, and the member after `#` is the key. The unit
is RESOLVED IN THE RUN THE SNAPSHOT NAMES — the snapshot's `origin_run`
(§9.4), else the Codex's `files` run (§9.17) — through the origin's own
index of that run, or, where the origin publishes none, an index built
from the run in one pass (06 §6.4). `origin_hash` is unchanged: the hash of
the unit's bytes in that run. So the line of an unchanged document is
byte-identical from run to run, and a verifier needs the run, which the
snapshot states. The plugin's parser version says which form its records
carry; a collection keeps the form its Codex's parser writes.

Wikipedia's form, from parser 6. Each piece is
`<wiki>/pages-articles-multistream.xml.bz2#<page id>` for the page's own
bytes and `<wiki>/page_props.sql.gz#<page id>` for its rows of the run's
page_props table, joined by `|` as before. `<wiki>` is the dump's name of
the wiki (`itwiki`). In run `R` a piece is read from Wikimedia's
`<wiki>/<R>/<wiki>-<R>-<file>` under the origin's base. The article's
stream is the run's multistream index line `offset:page_id:title` whose
second field is the page id; the stream runs to the next distinct offset,
or to the end of the file. The rows are the run's `pp_page` rows of the
page. A piece of the credited archive (a row range of a parquet at a pinned
revision) is stable already and keeps its form. The form is unambiguous
per wiki, because a page id is unique within one wiki only and the first
segment names it. It is unambiguous per unit, because the article and its
rows are named by their two files and by the key both are keyed on. The
page id is kept through a move, where the title is not. Parser 5's form,
`<wiki>/<R>/<wiki>-<R>-pages-articles-multistream.xml.bz2#<start>::<end>`,
has a run segment and a two-field member, so the two forms never collide,
and both resolve.

Wikidata's form, from parser 3 (*amended the same day*, operator: "Do the
wikidata step as well"), is `wikidatawiki/entities/all.json.bz2#<entity
id>` (`Q42`, `P31`). In run `R` it is read from Wikimedia's
`wikidatawiki/entities/<R>/wikidata-<R>-all.json.bz2`. The JSON dump has no
index, so the line is found through the run's ENTITY TABLE, which the node
builds in one pass and a verifier builds the same way. The table maps each
entity of the run to its line's ordinal in dump order (06 §6.4, "a unit
located by the origin's own key"). The entity id is the dump's own key and
an entity keeps it for its life; its ordinal moves with every entity
created or deleted before it. Parser 2's form,
`wikidatawiki/entities/<R>/wikidata-<R>-all.json.bz2#<ordinal>`, has a run
segment and a numeric member, so the two forms never collide, and both
resolve.

**content_hash** = BLAKE2b-128 of the canonical JSON of the array
`[title, [[heading, text], …]]` — the title and the sections exactly as
the chunker sees them, so the same hash means the same chunks and the
same vectors whatever the origin's own revision fields say. A pointer
record (below) carries the `content_hash` of the text it points at.

**A FIGURE IS NEVER IN `content_hash`.** `content_hash` is over exactly
what the chunker reads, and a plate is not read by a chunker: its caption
is, and the caption is in `sections` like any other text. Putting a
figure in would make a record `changed` in the delta (§9.4) the moment a
plate arrived, refuse that record's rows out of every bundle already
computed for it (§9.7's `possession.json`), and re-embed text that never
moved. The two senses of "changed" stay apart: `delta.changed` means
RE-EMBED, a moved part `root` means RE-FETCH, and a plate arriving means
neither for the text.

**figures.** A figure is a plate, a diagram or a drawing the origin
carries beside the text. It is a MEMBER, not text. Each entry is an
object with exactly these keys in this order:

| key | type | meaning |
|---|---|---|
| `hash` | id | `H` over the figure's bytes as the origin ships them |
| `media_type` | string | the type the origin gives the figure, whatever it is (*amended 2026-10-25, "Every plate"*: until then one of 08 §8.7's admitted types); DISPLAY compares it against what the bytes actually are and never trusts it (08 §8.7) |
| `bytes` | integer | the size of those bytes |
| `seq` | integer | this appearance's position in the record's text, from 0 |
| `carried` | boolean | whether this collection carries the bytes. `true` for every image the origin has, whatever its type or size (*amended 2026-10-25, operator: "Every plate"*: 08 §8.7's closed list and caps bind display, not storage). `false` only where the origin names an image whose bytes do not exist to carry, and on records written before the amendment, which set it for a type outside 08 §8.7's list or a figure over a cap; such an entry is still written, because a reader that meets the caption and no picture must be able to tell "not here yet" from "not here ever". Kept in the format because records already published carry it |

`hash` is `H` — SHA-256 — and not the BLAKE2b-128 of `content_hash` and
`origin_hash` beside it, which is the one place in a record line the two
functions differ and is worth the sentence. Those two fingerprint text
this peer already holds and can re-derive; a figure's hash stands alone
over bytes that arrive SEPARATELY, from a container, and is the whole of
what a peer checks them against before storing them. A producer chooses
the hash it publishes, so the attack is a collision rather than a second
preimage — 2^64 work against BLAKE2b-128 — and the prize is a plate a
human will look at. §9.1's other reason for BLAKE2b does not apply
either: figures number in the hundreds of thousands, not the thirty-six
million of PubMed's records, so neither the cost of the function nor the
width of the field is the constraint.

**`figures` LISTS APPEARANCES, NOT DISTINCT PLATES.** A plate used twice
is two entries with the same `hash` and different `seq`; the container
stores its bytes once, being addressed by hash. The reason is
alignment: the record's text carries one `[Illustration…]` marker per
appearance (06 §6.4), so THE Nth MARKER IS `figures[N]` and a reader
returning part of a record can say which plates belong to the part it
returned (05 §5.3). Deduplicating would break that alignment from the
first repeat onward, silently and for most books — measured over
Gutenberg, 39 % of illustrated books repeat a plate, one of them 703
times over 66 distinct images.

The alignment is a rule about the WRITER: whatever produces the text and
whatever produces this list walk one filtered sequence of images, so a
cover and a broken reference drop from both together or from neither,
and every other image stays in both whatever its type.

**The figures container.** `figures/<slice>/<NNNNN>.fig.zst`, one
container per record part of the same slice and number, holding every
figure that part's records name with `carried: true`, each stored once
and ordered by `hash`. It holds OPAQUE BYTES: an SVG, a GIF or a plate
over 08 §8.7's caps is stored exactly as the origin ships it, verified by
its hash and nothing else, and never decoded here — whether it may be
shown is decided at display (08 §8.7, *amended 2026-10-25, operator:
"Every plate"*). A figure is addressed BY HASH INSIDE the container and
never by a path of its own, so §9.1's "path segments from digests" rule
does not reach here — no directory is ever named after a figure. *Amended 2026-12-11* (Architecture, the louvre rework, A3): a collection whose Codex marks figures origin-only (§9.3 `license.origin_only`) PUBLISHES NO FIGURE CONTAINER: each node builds and holds its containers from its own fetch, exactly as above, and its snapshot lists no figures part (§9.4), so none is seeded or served.

One container per part, and not one file per plate, because §9.16 makes
every FILE of a member its own BitTorrent v2 torrent. A corpus of
275,000 plates over 1,591 record parts is two orders of magnitude more
swarm state under one file each, for the same bytes and the same
integrity — the per-figure hashes on the record lines are what verify a
plate either way.

The container is re-issued exactly when its record part is, because a
record gaining or losing a plate rewrites its line and so moves the
part's own `root`. Its layout is that of the record part above — zstd
frames, then one skippable frame carrying the index — with the magic
`LOUISE-FIGURES-1` and, per entry, the 32-byte `hash` and the offset and
length of its bytes, entries ordered by `hash`. *Amended 2026-12-12*
(RULE 1; the Met's weekly snapshot rewrote ~280 GB of containers to change
a few hundred records): its bytes are a pure function of the plates it
holds and of the writer that compressed them, so a build whose part holds
exactly the plates the producer's container of that part holds, each frame
the one its own writer makes of the plate's bytes, CARRIES that container
instead of writing it again — the same bytes, the same `root` — and
writes a container only where the plates or the writer changed (app/hold/
figures.py `differs`, app/pack/build.py `_figures_of_part`). No byte of the
container or of the snapshot moves.

**Chunks** are not stored: a record's chunks are recomputed from its
`sections` by its layer's chunker (06 §6.3), and a chunk id is
`<uid>:<seq>:<chunker version>`; the `chunks` check reproduces them and
the snapshot carries, per part, the count and the `chunks_root` (§9.4)
it reproduces against. Without a published root the check could compare
only a count, and a chunker that moved every boundary without changing
the number would pass — which 03 §3.4 leans on as half its proof that a
new platform image is equivalent.

**Claim records** (*amended 2026-10-09*; 02 §2.10). An annotations
collection's record is one CLAIM about records of the collection it
annotates, in the line above:

- `uid` is `annotations:<n>`. `native_id` `<n>` numbers the claims from 1
  in (`subject`, `object`, `type`) byte order, under `slicing.order`
  `numeric`, in the one slice `all` (`slicing` `{keys: [], unknown: "all",
  shard_records: 50000, order: "numeric"}`).
- `lang` is `"und"`. `title` is `""`. `creators`, `subjects` and `keys`
  are `[]`, `date` is null and `extra` is `{}`.
- `sections` is exactly one section, `["claim", <the claim's canonical JSON,
  §9.1>]`. The claim is there and not in `extra` so that `content_hash`,
  `records_root` and the `records` check cover all of it.
- `origin` is `claims.jsonl#<line>`: the claims file as the annotator
  submitted it, which the collection keeps beside its SHARD as its origin.
  `origin_hash` is BLAKE2b-128 of that line's bytes, without its line end.

The claim, an object with exactly these keys:

| key | type | meaning |
|---|---|---|
| `type` | `"same-work"` · `"translation-of"` · `"mention"` · `"relation"` · `"community"` · `"language-stage"` | `same-work`: the two records are versions of one work — editions in one language or in different languages (*amended 2026-11-16*: the collections always held both) — and neither is said to be the other's source; `translation-of`: the subject translates the object. *Amended 2026-10-20* (version 9; docs/notes/wiki-gutenberg-amendments.md A-K1): `mention`: a span of a chunk of the text target names an entity of the entity target; `relation`: an entity stands in a relation to another, read from a chunk; `community`: a set of entities the method groups, with its summary. *Amended 2026-11-16* (version 9; 02 §2.10, docs/notes/historical-languages.md): `language-stage`: the subject record is written in an older stage of its language |
| `subject`, `object` | uid, chunk or canonical id | for `same-work` and `translation-of`: two records of the annotated collection, different from each other. For `mention`: `subject` a CHUNK of the text target, `{uid, chunk_id, text_hash}` — `text_hash` the BLAKE2b-128 of the chunk's text as the target's chunker cut it (06 §6.3), the hash every stored chunk already carries — and `object` an entity as a canonical id `<namespace>:<id>` (`wikidata:Q42`). For `relation`: both ends entities as canonical ids. For `community`: `subject` `{id: <string the method mints>, level: integer}` and `object` null (A-K2). For `language-stage`: `subject` a record of the annotated collection (the whole work), `object` the stage's canonical id — `iso639-3:<three letters>` where ISO 639-3 has the stage, `wikidata:Q<n>` (the stage's item) otherwise, never a label of ours: an identifier of the stage; nothing is read from it — or null in a `human` claim alone, which says "not an older stage" |
| `subject_lang`, `object_lang` | string | ISO 639 or `"und"`: the languages of the two versions. For `translation-of`, `object_lang` is the source language and `subject_lang` the target language. REQUIRED for `same-work` and `translation-of`; ABSENT for the three types of 2026-10-20 and for `language-stage` (the record's `lang` is its own) — an entity has no one language, and a chunk's is its record's |
| `start`, `end`, `surface` | integer, integer, string | `mention` only: code-point offsets into the chunk's text, `end` exclusive, and the text between them, so a reader shows the mention without the chunk |
| `relation`, `evidence_chunk` | canonical id, chunk | `relation` only: the property as a canonical id (`wikidata:P50`), and the chunk `{uid, chunk_id, text_hash}` the relation was read from |
| `members`, `summary` | list of canonical ids, string | `community` only: the members, sorted, no duplicates, at least two; and the method's text about them |
| `method` | object | `{kind: "matcher", id: string, version: integer}`, `{kind: "wikidata"}` or `{kind: "human"}` — how the claim was made. *Amended 2026-10-20*: `{kind: "model", id: string, version: integer, model: <sha256 of the weights>, prompt: <sha256 of the prompt text>, temperature: "0"}` for a model whose output is not bit-exact — what a verifier re-runs (03 §3.2 `model-agreement`). *Amended 2026-12-12*: where the method sends several prompts, `prompt` is their digest, §9.3 `reliability` (`H` over the canonical JSON of `{name: "sha256:<hex of its text>"}`), the texts kept where a verifier reads them. A `language-stage` claim's method is `matcher` (`historical-markers`: the period's markers over the WHOLE record, never for a translation), `wikidata` (the work's P407 names the stage) or `human`: the matcher reads the annotated record alone, a collection having only the information its corpus contains; an annotations collection may take claims from an outside source, each labelled with its method (operator, 2026-11-16) |
| `evidence` | object | what the method matched on; method-defined, no floats |
| `confidence` | decimal | its maker's confidence, `0` to `1`. *Amended 2026-12-12* (the operator's design rule, 02 §2.10): the maker's own figure, kept in the claim's bytes as written. It is not the claim's reliability: no page shows it and no reader orders or picks claims by it. A claim's R is its method's measured index (§9.3 `reliability`), "not measured" without one |
| `contributor` | string | who makes the claim |
| `subject_hash`, `object_hash` | BLAKE2b-128 | the two records' `content_hash` in `target_snapshot`, read from the parts that snapshot lists when the claim is written. A claim about a record that snapshot does not hold is refused. For a chunk end, the hash of the chunk's RECORD; the chunk's own `text_hash` is in the end itself. For a `community` BOTH are null — it has no record at either end; its members are checked held when it is written and not pinned. For a `language-stage` `object_hash` is null: its object is a stage, not a record |
| `target_snapshot` | snapshot id | the annotated collection's snapshot the claim was checked against; the first is the Codex's `annotates.from_snapshot`. With several targets (version 9) the snapshot of the target the SUBJECT belongs to; the object's target snapshot is the Codex's `annotates` entry for it |

One claim per pair and type. A `same-work` pair is the same claim either
way round. For the types of 2026-10-20 the claim is identified by its ends
and its own keys: (`type`, `subject`, `object`, `start`, `end`) for a
mention, (`type`, `subject`, `object`, `relation`) for a relation,
(`type`, `id`, `level`) for a community, (`type`, `subject`, the method's `kind`) for a language-stage claim (*amended 2026-11-16*) — so a person's claim, Wikidata's and a matcher's about one record coexist, and where several are read the `human` one wins, then `wikidata`; at version 9 the claims are
numbered from 1 in the byte order of that identifying tuple's canonical
JSON (§9.1), and the two older types' tuple is (`subject`, `object`,
`type`) as before. Rules carried over: no floats anywhere (`confidence`
and any score a method states are decimal strings); strings NFC;
`edge_type` is `annotations:<type>`.

**Pointer records.** A red-class collection's records member is the same
line with `sections: []` and `extra.origin_url` set; every other field,
`content_hash` and `origin_hash` included, is that of the full record.
The text lives in the state directory of each peer that fetched it from
the origin (04 §4.4) and is never a member. The `records` check
recomputes `content_hash` only where the text is; on a pointer part it
checks the presence and form of the two hashes and nothing else.

**The file (A): zstd frames**, every collection so far, and every Codex
below version 9. The lines are concatenated in record order and compressed
as independent zstd frames of 1,000 records each (the last frame
shorter), zstd 1.5.x at level 9 as pinned by the platform image, no
dictionary, no checksum flag, content size written in each frame header.
After the last data frame comes one zstd skippable frame carrying the
seek index; standard zstd tooling ignores it, so `zstd -d
00001.jsonl.zst` prints the lines. All integers little-endian:

```
skippable frame = magic u32 (0x184D2A5E) ‖ size u32 ‖ payload
payload         = "LOUISE-PACK-IDX1" (16 bytes) ‖ raw_len u32 ‖ zstd(index JSON) ‖ frame_len u32 ‖ "LPK1"
```

The magic is `LOUISE-PACK-IDX1` and not the format's name: it was
written into every part built before the format was named, changing it
would make those parts unreadable for nothing, and no reader chooses
its behaviour from it.

`frame_len` is the length of the whole skippable frame (its 8-byte
header included), so a reader takes the last 8 bytes, seeks back
`frame_len`, and decodes. The index JSON, compact, keys in this order:

```
{"records": N, "chunks": C,
 "frames": [[offset, csize, rsize, n, first_uid], …],     -- absolute file offset, compressed and raw sizes, lines, first uid
 "uids": {uid: [frame, line], …}}                          -- in record order
```

**The file (B): Parquet** (*amended 2026-10-20*, operator's decision A-K4,
docs/notes/wiki-gutenberg-amendments.md; a Codex whose
`slicing.container` is `"parquet"`, version 9, §9.3). At 10⁸–10⁹ claims a
JSONL part of 50,000 records is tens of thousands of parts, and the
snapshot's `shards` list alone is hundreds of megabytes every peer reads.
A Parquet part is `<NNNNN>.parquet` beside the record parts' path rule
above: one row per record in record order, one column per key of the
record line in the line's key order, every nested value (`creators`,
`subjects`, `keys`, `extra`, `sections`) as its canonical JSON text (§9.1)
in a string column, so that the LINE is a pure function of the row;
zstd-compressed columns; row groups of 1,000 records; the row group
metadata (its first row's `uid`) is the seek index, so there is no
skippable frame. `records_root` is computed exactly as for a JSONL part —
over the records' `content_hash` values (*Roots*, below) — so a Parquet
part and a JSONL part of the same records have the same `records_root`:
the record hashes never depended on the container. `root` is the pieces
root of the Parquet file's bytes, as of any stored file. The `records`
check reads either container; `hold records show` renders the §9.5 line
from a row. Offered to every collection kind, chosen per collection in its
Codex and fixed for its life.

**Roots.** `root` is the BitTorrent v2 pieces root of the stored file
(BEP 52): leaves are SHA-256 of consecutive 16 KiB blocks of the file,
the last block as long as it is; the leaf count is padded to the next
power of two with leaves of 32 zero bytes; each parent node is SHA-256 of its
two children concatenated; a file of at most one block has its single
leaf as root. `records_root` is SHA-256 over the raw 16-byte
`content_hash` digests concatenated in record order. Transport, `roots`
and the promotion gate compare `root`; equivalence (03 §3.4),
inheritance (02 §2.7) and `records-vs-origin` compare `records_root`,
which does not depend on the compressor; because the platform image pins
the compressor and its level, honest peers agree on `root` as well.

**Worked example.** Two lines. A Gutenberg record (green, text travels):

```
{"uid":"gutenberg:1342","native_id":"1342","lang":"en","title":"Pride and Prejudice","creators":["Austen, Jane"],"date":"1813","subjects":["Courtship -- Fiction","England -- Fiction"],"keys":[],"sections":[["Chapter 1","It is a truth universally acknowledged, …"],["Chapter 2","Mr. Bennet was among the earliest …"],…],"extra":{"loc_class":"PR","date_source":"marc906","issued":"1998-06-01"},"origin":"1/3/4/1342/1342-0.txt","content_hash":"2c9e6f0b1a8d4e7f3b5c0a9d8e7f6a1b","origin_hash":"f1e2d3c4b5a69788796a5b4c3d2e1f00"}
```

A PubMed pointer record (red, text stays where it was fetched):

```
{"uid":"pubmed:38112034","native_id":"38112034","lang":"en","title":"","creators":["Rossi M","Bianchi L"],"date":"2023-12-19","subjects":["Humans","Neoplasms/genetics"],"keys":["pmid:38112034"],"sections":[],"extra":{"origin_url":"https://pubmed.ncbi.nlm.nih.gov/38112034/","revised":"2024-01-08"},"origin":"updatefiles/pubmed24n1220.xml.gz#5117","content_hash":"a3f0c1d2e3f4a5b6c7d8e9f0a1b2c3d4","origin_hash":"5e21f0a9b8c7d6e5f4a3b2c1d0e9f8a7"}
```

The pointer record's `title` is empty because a title is text; the full
record on a text-holding peer has the title and the abstract in
`sections`, and the same `content_hash`.

## 9.6 Vectors, centres and buckets

A peer's vectors rest in its own LanceDB table, one per space: assembled
from accepted bundles (§9.7), never a member's bytes, never fetched as
such — vectors travel only as bundles (04 §4.3). *Amended 2026-11-01*
(operator: "Different tables, make it a standard practice when separated
searches might be done"): where the collection's plugin declares a TABLE
KEY — one of its slice keys a search narrows by (`slicing.TABLE_KEYS`) —
the space rests in one table per value of the key:
`<lance>/layout.json` (`{"format": 1, "table_key": "<key>"}`) and
`<lance>/<key>=<value>/chunks.lance`, the value percent-encoded, each
table of the one schema. A document's table is its slice's value for the
key. This is the rest form only: nothing hashed, signed or moved changes,
and a peer holding one table and a peer holding several exchange the same
bundles (docs/notes/vector-tables-split.md). *Amended 2026-10-12*
(operator): a per-part file `vectors/<space>/<slice>/<NNNNN>.safetensors`
was specified here and never built; nothing reads or exchanges it, so it
is removed. The files below are under `vectors/<space>/`, `<space>` the
16-digit segment of §9.3; each is safetensors, tensor bytes
little-endian, row-major, header metadata values strings.

The row for a chunk is the vector from the first bundle accepted for it
(04 §4.5); a later bundle for the same chunk is compared and not
stored, unless the first is flagged. A row carries `source_hash`, the
§9.5 `content_hash` of the record its vector was computed or admitted for
(16 bytes; NULL where the writer could not know it), a LOCAL column
outside every digest, root, signature, attestation and bundle — the
bundle's `possession.json` already says the same per record — by which a
pair layer's vector is kept for a record whose title and sections did not
change (*amended 2026-11-07*, operator: A; docs/notes/pubmed-updatefiles.md
§10; a table written before it is read and written without it, `hold
vectors source-hashes` adds it, 07 §7.3). A table of Lance's legacy file
format stores a NULL of it as 16 zero bytes, which read as NULL. Labels are computed by the
importer against the centres it holds, never read from a bundle.

*Amended 2026-12-20* (operator: sisters share everything they can, choice A;
docs/notes/sisters-share-the-work.md B2). Sisters whose layers cut a record
alike hold the same text under the same chunk id, so the text rests ONCE: in
the writing sister's table, which keeps it. A reading sister's row of such a
chunk has a NULL `text`, written only where her writer's table holds that id
with the same `source_hash`; her `state/chunk-text.json` names the writer (and
the places in the writer's folder she reads), her table's schema metadata
says `louise.chunk_text` while it holds such a NULL, and her manifest's
`chunk_hashes` (06 §6.3) names the text hash of each, so her next version of
a record carries those vectors whatever her writer holds by then. Every read
of the column takes the text from the writer's row by chunk id
(app/engines/chunk_text.py): STRICT where a vector is kept, compared or
checked (only the text her vector was made for, else none: the document is
embedded again, written again, or left unchecked), LENIENT where it is shown
(another version's text is marked `text_version_differs`). This is the rest
form only: nothing hashed, signed or moved changes — a bundle carries ids and
vectors and a SHARD its records, as before, and neither reads this column.

**The figures table** (*amended 2026-12-13*, the operator's figure
embeddings; docs/notes/figure-embeddings.md D3). A space that declares
`figures` (§9.3) rests its figure vectors in a second table of the same
LanceDB, `<lance>/figures.lance`, beside `chunks` and never split by a
table key: one row per carried figure a record names (renditions of one
picture once), `id` = `<uid>:f<seq>`, `book_id` (int64, the record's
native id as its chunks carry it), `seq` (int64, the figure's §9.5
`seq`), `figure` (string, the figure's sha256 in bare hex: the bytes
embedded), `chunk` (string, the id of the record's chunk that places the
figure — the chunk carrying its `[Illustration…]` marker, by the rule that
places a result's plates (05 §5.3), else the record's first chunk: what a
hit of the figure leg reads), `vector` (the space's dim and dtype) and
`source_hash` (as above). Its rows are written delete-then-insert on `id`,
each from an answer of a run the gate validated for the figures role (03
§3.3); a row whose figure is the same bytes and whose record changed is
placed again and rewritten with the vector it holds. This
is a REST FORM only, like the table key's split: no bundle carries a
figure vector yet and nothing hashed, signed or moved changes; a peer
embeds its own until bundles are amended to carry them.

**The quantised types.** `i8`, `i5` and `i4` are symmetric absmax
quantisations of a unit vector, with a per-vector scale. A vector
tensor in one of them comes with a third tensor:

| tensor | type | required | meaning |
|---|---|---|---|
| `scales` | `[n]` f32 | for `i8`, `i5`, `i4` | row `r`'s scale; `0.0` for a row with no vector |

With `Q = 2^(bits-1) - 1` — 127, 15 and 7 — one vector `v` becomes

```
scale = max over d of |v[d]|
q[d]  = clamp(round_half_even(v[d] / scale * Q), -Q, +Q)
```

and is read back as `v'[d] = q[d] * scale / Q`. The negative extreme of
the two's-complement range (-128, -16, -8) is therefore NEVER WRITTEN,
and a reader that meets one refuses the file: the range is symmetric so
that negating a vector is exact, and a value outside it is a writer that
used a different rule.

Packing is little-endian by bit, element `d` occupying bits `[bd, bd+b)`
of the row's bit stream for `b` bits: `i8` is one byte per element,
two's complement; `i4` packs two elements per byte, element 0 in the LOW
nibble; `i5` packs eight elements per five bytes. A row occupies
`ceil(dim * b / 8)` bytes and any trailing bits are zero.

Quantisation is applied to the NORMALISED vector where `space.normalise`
is true, and the scale is then close to but not exactly `1/sqrt(dim)`'s
neighbourhood — it is stored rather than derived because a vector whose
largest component is unusual is exactly the vector that would suffer.

**Index metadata.** `vectors/<space>/index.json`, canonical JSON, a
member (`index-<space>`, §9.16) shipped by whoever trains first:

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-index"` | yes | |
| `version` | integer | yes | the current index version; additive (02 §2.4) |
| `space_id` | id | yes | |
| `group_size` | integer | yes | labels per bucket group: `group = label // group_size` |
| `centres` | list | yes | one entry per version, ascending: `{version, k, root, bytes, additive_to: version or null, trained: {snapshot: hash, sample: integer, seed: hash, iterations: 25, init: "kmeans++", dtype: "f32", by: key, time}}` |

The training record is the rule of 02 §2.4 made exact: `k = min(⌈√n⌉,
65536)` over the `n` chunks of the snapshot; the sample is
`sample(seed, min(200000, n), all chunk ids)` (§9.1) with `seed` = the
32 raw bytes of the snapshot hash; k-means++ initialisation drawn from
the same seed; 25 Lloyd iterations in f32; a vector's label is the index
of the centre with the greatest dot product with the vector (unit
vectors), ties to the lower index. Version `v+1` keeps every centre of
`v` unchanged, in place, and appends. The `centres` check recomputes a
version from its record and compares; `labels` checks a row's label
against the centres of the version its file names.

**Centres.** `vectors/<space>/centres/v<n>.safetensors`: tensor
`centres` `[k, dim]` f32; header `index_version`, `space_id`,
`centres_sha256` = `H` over the tensor bytes. Its `root` and `bytes` are
in `index.json`.

**Bucket groups.** `vectors/<space>/buckets/v<n>/g<k>.safetensors`
(`k` zero-padded to two digits): the vectors of every chunk whose label
is in group `k` under version `n`, sorted by (label, chunk id bytes);
tensors `vectors` and `labels` as above; beside it `g<k>.ids`, the chunk
ids one per line, `\n`-terminated, zstd-compressed with the framing of
§9.5, and the header `chunk_ids_sha256` over them in row order (`vectors`
`[n, dim]` in `space.dtype`, `labels` `[n]` u32). Local
and optional; a request for a bucket group resolves to bundles (04
§4.3).

**The text index** is not a member (*amended 2026-10-08*; it was the cache
`index-<slice>`): each peer builds its own from the records it holds, and
nothing of it travels. The index is one per collection and language group,
not per part, so there was no per-slice unit to publish; the library has
no way to take in another peer's segments; and a peer rebuilds it at about
1,200 chunks a second, once per snapshot.

## 9.7 The bundle

A bundle is a directory of four files, the unit in which embedding work
travels (03 §3.5; 08's signed block):

```
<bundle_id hex>/
  header.json        metadata; never text, titles or authors
  vectors.parquet    chunk_id, vector[dim]; never text
  possession.json    uid → content_hash of the record the vectors were computed from
  MANIFEST.sig       exactly 64 raw bytes, Ed25519
```

On a peer, accepted bundles live at
`collections/<name>/state/bundles/<space>/<slice>/<NNNNN>/<bundle_id hex>/`
— under `state/`, never in the SHARD: a bundle is neither named by the
Codex nor listed by a snapshot, so `share` would refuse a SHARD holding one
(07 §7.8), and §9.16 serves it from `state/bundles/`. Its four files take
their torrent paths relative to the bundle directory, which makes the
member root a function of the bundle alone; a bundle is a member
named `bundle-<space>-<bundle_id hex>` (§9.16); `hold vectors export`
writes the same directory anywhere, `hold vectors import` reads it.

**header.json.** Written by the producer as JSON with sorted keys, no
whitespace, ASCII only (every non-ASCII character escaped), so the file
is byte-stable across re-exports; verified as the bytes received. Every
key below is present and no other is; strings are NFC and bounded
(header at most 1 MiB, a string at most 4,096 characters, at most 10⁶
uids); no floats anywhere.

| key | type | required | meaning |
|---|---|---|---|
| `version` | `2` | yes | version 1 is this header with `encoder_image`, the engine's image digest alone, in place of `encoder_engine` |
| `collection` | id | yes | the collection the producer embedded for. Provenance, never a gate: a bundle is admissible in any collection whose `space_id` it matches (03 §3.5) |
| `space_id` | id | yes | the space, and the gate: a bundle whose `space_id` is not the importing collection's is refused at T0, before any tier runs |
| `snapshot_id` | a snapshot id (§9.4) | yes | the snapshot whose records were embedded. Provenance, never a gate: an unchanged record keeps its vectors across snapshots (02 §2.2), and `possession.json` — not this field — decides whether a row still matches the text |
| `shard` | string | yes | `"<slice>/<n>"` — the record part the chunks come from; one part per bundle. The key keeps the old word |
| `uids` | list of strings | yes | the uids whose chunks the bundle covers, every chunk of each, sorted by bytes, no duplicates: the bundle's chunk range |
| `chunk_count` | integer | yes | rows in `vectors.parquet` after the challenge rows |
| `dim` | integer | yes | |
| `dtype` | `"f16"` · `"f32"` · `"i8"` · `"i5"` · `"i4"` | yes | the parquet element type; an integer type adds the `scale` column below |
| `producer_pubkey` | key | yes | the signer; `ed25519:…` |
| `encoder_engine`, `encoder_weights` | id | yes | the producer's engine (`engine_id`, §9.3) and weights; the Codex's, or a pair this producer's calibration statement admits (03 §3.3, §9.12) |
| `content_digest` | id | yes | the container-independent digest of the rows, below |
| `parquet_bytes`, `possession_bytes` | integer | yes | sizes of the two files |
| `created_at` | integer | yes | Unix seconds |
| `digest_alg` | `"sha256"` | yes | compared against the literal; never dispatched |
| `sig_alg` | `"ed25519"` | yes | likewise |
| `challenge` | object | yes | `{set: id, n: 16}` — the T2 challenge: the first `n` rows of `vectors.parquet` are the calibration set's first `n` texts (§9.12) embedded by the producer, with `chunk_id` `"calibration:<i>"`, `i` from 0 |

**vectors.parquet.** Two columns, `chunk_id` (string) and `vector`
(fixed-size list of `dim` elements of `dtype`) — and, where `dtype` is
an integer type, a third, `scale` (f32), carrying that row's absmax
scale (§9.6). The packing of a quantised row is §9.6's, byte for byte.
The challenge rows come first
in index order, then the chunk rows sorted by (uid UTF-8 bytes, `seq` as
an integer) — a tuple sort, under which `:10:` follows `:2:`. Parquet
bytes are not stable across writers, so the signature covers the file's
SHA-256 (this file, as received) and the header's `content_digest`
covers the content:

```
content_digest = sha256( "louise-rag/vectors/v1" ‖ 0x00
                         ‖ u32be(dim) ‖ u32be(rows)
                         ‖ for each row in file order: u32be(len(chunk_id)) ‖ chunk_id ‖ vector as big-endian dtype bytes )
```

written `sha256:…`. For an integer `dtype` a row's contribution is its
PACKED bytes as §9.6 lays them out — which are already byte-ordered by
that packing, so "big-endian" does not arise — followed by `u32be(4)`
and its `scale` as big-endian f32. The scale is inside the digest
because a vector and its scale are one value: two bundles agreeing on
every quantised integer and differing in one scale describe different
vectors, and a digest that missed it would call them the same.

**possession.json.** A JSON object, sorted keys, ASCII, mapping each uid
in `uids` to the `content_hash` of the record whose text the producer
embedded. The importer compares every entry with its own record. A uid whose
`content_hash` differs from this peer's copy has THAT RECORD'S ROWS
refused and the refusal recorded; the rest of the bundle is imported and
the import exits 0 (03 §3.5, 07 §7.3). A mismatch is the ordinary case of
a record re-issued since the producer embedded it, not a bad bundle —
vectors of another revision never attach to this text, and nothing else
in the bundle is implicated. A uid in `uids` with NO entry here is a
different thing: the bundle is malformed and is refused whole at T0.
Read only after the signature verifies; its digest is inside the signed
payload.

**The signed payload and the id.**

```
payload   = "louise-rag/bundle-sig/v1" ‖ 0x00
            ‖ u32be(len(header_bytes)) ‖ header_bytes
            ‖ u32be(32) ‖ sha256(vectors.parquet bytes)
            ‖ u32be(32) ‖ sha256(possession.json bytes)
MANIFEST.sig = Ed25519(producer key, payload)          -- 64 raw bytes
bundle_id    = "sha256:" ‖ hex(sha256(payload))
```

The id is derived from the signed bytes, so it cannot disagree with
what was signed and is not a header field; a producer that re-emits the
same bundle produces the same id. `verify` proves that whoever holds
`producer_pubkey` signed exactly these bytes; whether the vectors are
any good is the ladder's question (03 §3.5), and whether the key may be
counted is the trust file's (§9.2).

**The bundle event** that announces it names `collection`, `space_id`,
`snapshot_id`, `shard`, `uids` range as `[first, last]`, `bundle_id`,
`root` and `bytes` (§9.9). A `withdraw` attestation by the producer
(§9.8) names bundle ids the producer retracts; peers drop them, no key
is burned.

**Worked example.** A Gutenberg bundle, slice `lang=it`, part
`00007`, the first 300 chunks a contributor embedded before its first
partial publication:

```
header.json:
{"challenge":{"n":16,"set":"sha256:6b1a…"},"chunk_count":300,"collection":"sha256:e5c2…","content_digest":"sha256:0f7b…","created_at":1756713600,"digest_alg":"sha256","dim":1024,"dtype":"f16","encoder_engine":"sha256:5a…","encoder_weights":"sha256:e2…","parquet_bytes":662148,"possession_bytes":1417,"producer_pubkey":"ed25519:19…","shard":"lang=it/00007","sig_alg":"ed25519","snapshot_id":"2026-08","space_id":"sha256:41844ebb…","uids":["gutenberg:10102","gutenberg:1012","gutenberg:10125","gutenberg:10131",…],"version":2}
possession.json:
{"gutenberg:10102":"bb02…","gutenberg:1012":"7a1c…",…}
```

`uids` is sorted by bytes, which is why `gutenberg:1012` follows
`gutenberg:10102` — they agree through `gutenberg:101` and `0` precedes
`2` — while a uid that is a PREFIX of another precedes it, so
`gutenberg:1012` comes before `gutenberg:10125`. `possession.json`'s keys
are sorted the same way; the parquet's first sixteen rows are
`calibration:0` … `calibration:15`, then `gutenberg:1012:0:1`,
`gutenberg:1012:1:1`, ….

## 9.8 Attestations

An attestation is the signed result of one completed check (03 §3.6),
stored at `state/attestations/<collection_id hex>/<attestation id
hex>.json` as an envelope (§9.2) and carried by an `attestation` event
(§9.9). Its id is `H(canonical JSON of body)`. A check that could not
run — *inconclusive* (03 §3.1) — produces no attestation.

**The body.**

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-attestation"` | yes | |
| `version` | `4` | yes | version 3 is this body without the `reliability` check and the `declares` result (*amended 2026-12-07*); version 2 is this body with `encoder_image`, the engine's image digest alone, in place of `encoder_engine`; version 1 is version 2 without the `figures` check |
| `collection_id` | id | yes | |
| `snapshot_id` | a snapshot id (§9.4) | yes | |
| `snapshot_hash` | id | yes | which of two snapshots under one id was checked |
| `check` | string | yes | the check, below |
| `seed` | 64 hex or null | yes | the 32-byte seed of §9.1's sampler; `null` for an exhaustive or deterministic check |
| `shards` | list of strings | yes | the parts the check ran on, as `"<collection_id>/<space>/<slice>/<n>"` for a vector check and `"<collection_id>/<slice>/<n>"` for a record check, sorted; `[]` for a check without parts; the key keeps the old word |
| `result` | `"pass"` · `"fail"` · `"forgery"` · `"withdraw"` · `"deprecate"` · `"supersedes"` · `"declares"` | yes | |
| `detail` | object | yes | per check, below; `{}` when the check has none |
| `platform_image` | id | yes | the image the verifier ran; when it differs from the Codex's and `check` is `records-vs-origin` with `result: "pass"`, the attestation is the equivalence proof of 03 §3.4 |
| `encoder_engine`, `encoder_weights` | id or null | yes | the engine (`engine_id`, §9.3) and weights used, for a statistical check and for a `forgery` proof (03 §3.5 has the proof carry the encoder: the recomputed hash means nothing without the encoder that made it; *amended 2026-10-07*); `null` otherwise |
| `key` | key | yes | the verifier |
| `time` | time | yes | |

**Checks and their detail.**

| check | kind | detail |
|---|---|---|
| `roots` | exact | `{failed: [part…]}` |
| `records` | exact | `{records: n, failed: [uid…]}` — content and origin hashes present and, where the text is, reproduced |
| `chunks` | exact | `{records: n, failed: [uid…]}` |
| `records-vs-origin` | exact | `{records: n, compared: m, origin_units: k, origin_units_sampled: K, origin_bytes: b, origin_bytes_bound: B, failed: [uid…], moved: [uid…], origin: "reachable"}` — `records` the sampled parts hold, `compared` those of the `k` origin units read out of the `K` the sampled parts reach into, `b` bytes read within the bound `B` (03 §3.2); a failing entry names the first differing record; `moved` names records whose line differs in `origin_hash` alone, which do not fail the check (03 §3.2, amended 2026-10-07; a reader of an older detail treats it as absent); `origin_units_in_part: [{unit, weight, sampled, compared}…]` names each unit heavier than the bound and the seeded share of its sampled records compared (03 §3.2, amended 2026-11-01; absent when none). *Amended 2026-11-17 (03 §3.2):* a unit is what a verifier reads — a Range-readable origin's range (a multistream stream, an archive's row groups), else its files — `b` counts each piece several units share (a wiki's page_props and index, a parquet's footer) once, and a unit's `weight` counts its shared pieces; no key changes |
| `image-equivalence` | exact | `{against: "reference-image", reference_image: id, records: n, compared: m, failed: [uid…], errored: k, reference_errored: j}` — `records` the reference re-parsed, `compared` those this image re-parsed, `failed` those whose line differs (03 §3.4, added 2026-10-07); never counted toward a trust level |
| `vectors-sample` | statistical | `{chunks: n, passed: n, median: decimal, failed: [chunk id…], producers: [key…]}` — the producers whose bundles supplied the sampled vectors; two producers when the attestation compares duplicate bundles (04 §4.5) |
| `calibration` | statistical | `{n: 16, passed: n, median: decimal}` |
| `centres` | exact | `{index_version: n}` |
| `labels` | exact | `{index_version: n, failed: [chunk id…]}` |
| `figures` | sampled | `{shards: n, named: n, held: n, failed: [hash…]}` — `named` counts the plates the sampled parts' records name and `held` those this peer has; `named - held` is not a failure, and `failed` names only plates whose bytes disagree with their hash |
| `license` | exact | `{}` |
| `signature` | exact | `{keys: [key…]}` — the sidecar signatures that verified |
| `anchor` | exact | `{state: "anchored" · "stale" · "mismatch"}` |
| `origin-seal` | exact | `{mode: "live" · "archival", entries: n, failed: [file_hash…]}` |
| `evaluation` | statistical | `{suite: {name, version, sha256}, metric, expected: decimal, observed: decimal, targets: n, resolved: n}` — the score `space.evaluation` claims, re-run on this copy; `resolved` is how many of the suite's targets this copy holds, and a run below the suite's own coverage floor is `result: "fail"` with `observed: null` |
| `merge` | exact | `{other: collection_id}` — two daughters' snapshots have one hash (04 §4.6); `snapshot_hash` is that hash |
| `forgery` | proof | `{chunk_id, producer: key, bundle: id, claimed: id, recomputed: id, text: string or null, content_hash: BLAKE2b-128}` — `claimed` and `recomputed` are `H` over the vector as big-endian `space.dtype` bytes; `text` is the chunk's text, or `null` on a red-class collection, whose `content_hash` stands in for it |
| `withdraw` | producer's own | `{bundles: [id…]}` — the signer retracts its own bundles; `result: "withdraw"` |
| `deprecate` | producer's own | `{bundles: {deprecated_id: current_id, …}}` — the signer marks copies of its own REDUNDANT beside an equivalent one it keeps (one `content_digest`, §9.7); `result: "deprecate"`. Unlike `withdraw` the copies are valid: peers keep serving them a day longer (07 §7.3) and list them under `deprecated_members` (§9.9), never start a fetch of one, finish a fetch in flight past half its bytes, fall back to one when the current copy is offered by nobody, and count two equivalent copies held together once (04 §4.5). Only the producer's own signature deprecates its bundle; the current copy may be another producer's (a peer that re-signed rows it landed defers to the original). *Added 2026-10-19, operator* |
| `supersedes` | claim | `{superseded: collection_id, evaluation: <the Codex's evaluation block>}` — a sister claims a better score; `result: "supersedes"` |
| `reliability` | review | `{method: "sha256:…", stratum: {…}, units: [[good, wrong, unsure], …], sample: {id, seed}, rubric: {sha256}}` — the signer's own scoring of a method's claims in this collection, in the shape of the Codex's `reliability` entry (§9.3), whose DEFAULT it never replaces; `result: "declares"`; `shards` the parts the scored claims came from. Shown beside the default, labelled with the signer, its units and its date; never counted toward a trust level, never an order (*amended 2026-12-07*, operator: "any peer can declare a different score after a review"; docs/notes/reliability-index.md §6) |

A failing statistical attestation lists the failing chunk ids in
`detail.failed`; a second key that re-embeds exactly those ids and fails
flags the collection (03 §3.6). Attestations older than two cadences do
not count toward a level.

**What `hold check --json` prints.** `{collection_id, snapshot_id,
snapshot_hash, checks: [{check, result: "pass" · "fail" ·
"inconclusive", detail, attestation: id or null, secs}]}`; `attestation` is
the id of the attestation the run produced, `null` when inconclusive.
`secs` (*added 2026-11-28*) is how long the check took, wall clock, to a
tenth of a second: the report's and the log line's, never the
attestation's.

**Worked example.** A peer re-embeds sixteen chunks of one PubMed part
and finds a second producer's bundle compliant with the first:

```
{"body":{"check":"vectors-sample","collection_id":"sha256:9d3e…41ab",
         "detail":{"chunks":16,"failed":[],"median":"0.9987","passed":16,"producers":["ed25519:19…","ed25519:77…"]},
         "encoder_engine":"sha256:5a…","encoder_weights":"sha256:e2…","key":"ed25519:c3…","kind":"louise-attestation",
         "platform_image":"sha256:1f…","result":"pass","seed":"9b4e…d201",
         "shards":["sha256:9d3e…41ab/41844ebbc0d19f2e/year=2023/00011"],
         "snapshot_hash":"sha256:c07d…","snapshot_id":"2026-08","time":"2026-09-04T22:15:09Z","version":3},
 "sig":"…"}
```

## 9.9 Digests, events and peer messages

Peers speak five messages, every one a signed envelope (§9.2) carried
as the body of an HTTP `POST` under `/api/share/` (07 §7.4): the sender
is identified by `body.key` and nothing else. A receiver checks the
signature before reading a field, drops a message whose `time` is more
than one interval in the future, and answers a pull with self-verifying
objects, which are therefore not signed again.

| message | route | body kind | domain |
|---|---|---|---|
| digest | `POST /api/share/digest/share` | `louise-digest` | `louise/digest/v1` |
| event | `POST /api/share/event/share` | `louise-event` | `louise/event/v1` |
| pull codex | `POST /api/share/codex/fetch` | `louise-pull` | `louise/event/v1` |
| pull snapshot | `POST /api/share/snapshot/fetch` | `louise-pull` | `louise/event/v1` |
| pull attestations | `POST /api/share/attestations/fetch` | `louise-pull` | `louise/event/v1` |
| pull patch | `POST /api/share/patch/fetch` | `louise-pull` | `louise/event/v1` |

**The digest.** Sent hourly to every neighbour and to every address in
the peer list (04 §4.2).

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-digest"` | yes | |
| `version` | `2` | yes | version 1 is this object with `encoder_image`, the engine's image digest alone, in place of `encoder_engine` in `benchmarks` |
| `key` | key | yes | the sender |
| `time` | time | yes | |
| `address` | string | yes | where the sender answers pulls: `https://host:port`. A receiver whose `[peers.pins]` binds an address to the sender's key records the sender at THAT address and uses it for digests, events, pulls and swarm dials; the declared one is kept only as what the digest said (04 §4.2, amended 2026-10-19) |
| `neighbours` | list of `{key, address}` | yes | up to sixteen live neighbours |
| `benchmarks` | list | yes | `{space_id, encoder_engine, encoder_weights, tokens_per_s: integer}`, one per space, for the validated run this peer contributes with (03 §3.3, §9.12) — for the spaces of the collections it embeds under rendezvous and shares (`embed` p2p or all, `share` on; 04 §4.5, *amended 2026-10-20*): a peer that embeds nothing of a collection carries no row for its space and leads none of its parts; nor does a collection it froze (04 §4.3, §4.5, *amended 2026-11-07*). Keyed by space because that is how 04 §4.5 reads it: a peer with no entry for a collection's space is unscored for that collection. For a space whose collections are Codex version 2, whose one statement names the encoder's image and no run (§9.12, body version 1), the row carries `encoder_image` in place of `encoder_engine` — amended 2026-10-07, so that version-2 collections can be led under rendezvous at all; a receiver reads `space_id` and `tokens_per_s` either way |
| `collections` | list | yes | one entry per collection this peer SERVES a snapshot of — shared and with a snapshot built, below. A collection that cannot be taken from this peer is not announced: held but not shared, or created and never built, it is in no entry (*amended 2026-10-21, operator*: the node's wikipedia, a Codex and no records build, showed in every peer's Library as "still being built" with no take) |
| `peer_port` | integer | no | the port the sender's swarm listens on, as peers reach it (07 §7.8 `[node] peer_port`), so a fetcher with the DHT off reaches the members' swarms from the address alone (04 §4.3); absent when the sender names none. *Added 2026-10-06, migration step 9d; a version-2 digest without it is read as before* |

A collection entry:

| field | type | required | meaning |
|---|---|---|---|
| `collection_id`, `lineage_id` | id | yes | |
| `title` | string | yes | the `descriptive.title` of the Codex this peer holds, so a receiver can name a collection it has not fetched; untrusted, never used to sort, merge or resolve (08 §8.2) |
| `snapshot_id`, `snapshot_hash` | | yes | the latest snapshot held, and its hash |
| `codex_hash` | id | yes | `H` of the bytes of the `codex.json` THIS peer holds (§9.3). A `codex.json` pulled from this peer whose bytes hash otherwise is dropped: the pull path answers with stored bytes and no signature (below), so this is what makes it self-verifying. It is per-peer and not an identity — two honest peers may hold the same `collection_id` under different titles, hence different `codex_hash` (02 §2.1) — so it is compared only against the digest that advertised it |
| `license`, `privacy` | string | yes | the Codex's classes, so a receiver can skip what it may not take |
| `members` | list of `{name, root, bytes}` | yes | every member offered — what this peer SERVES, the narrowing of `share --slices/--kinds` applied, so a fetcher defers what no digest offers (04 §4.3, amended 2026-10-19), and for a collection it froze only the members whose every file is aligned (04 §4.3, amended 2026-11-07) — by name (§9.16); a record part's root is the snapshot's, a bundle's root is its member root. A member no snapshot lists — a bundle (the text index is no member: each peer builds its own, *amended 2026-10-08*) — carries `files: [[path, root, bytes], …]` in path byte order as well, from which a fetcher computes each file's torrent (§9.16); the member root is `H` over that list. *Added 2026-10-07, migration step 9e: without it a bundle's four infohashes do not follow from the event or the entry* |
| `coverage` | list of `{shard, bundles: [id…]}` | yes | per part `"<collection_id>/<space>/<slice>/<n>"`, the bundle ids this peer has accepted through T0–T3, sorted — a deprecated copy held is among them (it is this peer's coverage of the part) |
| `deprecated_members` | list, as `members` | no | bundles their producer deprecated (§9.8 `deprecate`) that this peer still serves: listed apart so that nobody starts a fetch of one, present only when there are any — a reader that does not know the key sees the entry it always saw, and simply never falls back to one. *Added 2026-10-19, operator* |

A `restricted` collection appears only in digests sent to keys on the
sender's allow list; a `never-share` collection appears in none.

**The event.** Forwarded once; the hop count sits outside the signed
body:

```
{"body": {…}, "sig": "…", "hops": 8}
```

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-event"` | yes | |
| `version` | `1` | yes | |
| `key` | key | yes | the originator |
| `time` | time | yes | |
| `type` | `"snapshot"` · `"codex"` · `"attestation"` · `"flag"` · `"bundle"` | yes | |
| `payload` | object | yes | by type, below |

| type | payload |
|---|---|
| `snapshot` | `{collection_id, snapshot_id, snapshot_hash, sig: {key, time, sig}}` — the announcer's own sidecar entry |
| `codex` | `{collection_id, chain: [<Codex object>…]}` — the new Codex first, then the Codexes it comes from along `continues`, `derived_from` and `replaces` back to the root: a daughter, a sister or a corrective sister announced |
| `attestation` | the attestation envelope (§9.8) |
| `flag` | `{collection_id, snapshot_hash, check, attestations: [id…]}` — the failing attestations that together flag it (03 §3.6) |
| `bundle` | `{collection, space_id, snapshot_id, shard, uids: [first, last], bundle_id, root, bytes, files}` — `files` the four files as `[path, root, bytes]` in path order (§9.16), `root` the member root over them. *`files` added 2026-10-07, migration step 9e; a receiver leaves an event without it alone* |

The event id is `H(canonical JSON of body)`, computed by the receiver;
an event carries no id field, so none can be forged. The receiver keeps
ids seen for seven days, drops an event older than that or already
seen, decrements `hops` and forwards to its neighbours while `hops > 0`.

**The pull.**

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-pull"` | yes | |
| `version` | `1` | yes | |
| `key`, `time` | | yes | |
| `what` | `"codex"` · `"snapshot"` · `"attestations"` · `"patch"` | yes | |
| `collection_id` | id | yes | |
| `snapshot_id` | a snapshot id (§9.4), or null | yes | for `snapshot`; `null` means the latest the responder holds |
| `since` | time or null | yes | for `attestations`: only those with `time` after it |
| `part` | string | for `patch` | the record part, `<slice>/<NNNNN>` |
| `have` | list of hex | for `patch` | SHA-256 of each line (without its newline) of the version the asker holds — for a plates container, the plate hashes it holds — at most 200,000 |
| `part_kind` | `"figures"` | no | the part's plates container (§9.5) instead of its records; absent for a record part |

The response is one JSON object `{"items": [{"path": string, "sha256":
id, "b64": string}…]}` — each item the exact stored bytes, base64 —
never a re-serialisation: `codex.json` for the collection and for every
Codex in its chain (`path` is `codex/<collection_id hex>.json`);
`snapshots/<snapshot_id>.json` and `snapshots/<snapshot_id>.sig.json`;
attestation
envelopes as `attestations/<id hex>.json`. The receiver hashes each
item's bytes, compares with `sha256` and with what a digest advertised,
and treats a mismatch as 04 §4.2 says.

**The patch** (amended 2026-10-12, operator; docs/notes/part-deltas.md).
A `patch` pull asks a peer holding a part as `snapshot_id` lists it for the
lines the asker's version lacks. The answer is one item,
`patch/<slice>/<NNNNN>.json.gz`: gzip (no time) of canonical JSON
`{"version": 1, "records": N, "chunks": C, "frames": [lines per frame…],
"order": [ …a line hash the asker sent, or an index into "new"… ],
"new": [ …line text… ]}`, or no item when the responder does not hold that
version. The asker rebuilds the part with §9.5's writer — the lines in
`order`, cut into frames of `frames`, `chunks` in the index — and promotes
it only when it hashes to the root the snapshot lists; a rebuild that
misses is set aside and the part is fetched whole (04 §4.3). A miss is
never by itself a lie: a writer built against another zstd gives other
bytes, so a part entry names its `writer` (§9.4) and a peer under another
does not ask. A responder keeps each patch for `[share] patch_cache_s`
(07 §7.8), keyed by the new root and the asker's set of lines.

A plates container (`part_kind: "figures"`; amended 2026-10-12, operator)
is answered as `patch/figures/<slice>/<NNNNN>.patch`: one line of canonical
JSON `{"version": 1, "kind": "figures", "plates": [[hash hex, length,
frame bytes]…]}` in hash order, `frame bytes` 0 for a plate the asker
named, then those frames, verbatim and in that order. The asker lays the
container out again from its own frames and these (§9.5's layout); nothing
is recompressed, so no writer condition applies.

**Worked example.** A digest entry for the Gutenberg collection held by
a peer that serves Italian and English and has accepted one bundle on
part 7:

```
{"collection_id":"sha256:e5c2…","lineage_id":"sha256:e5c2…","snapshot_id":"2026-08","snapshot_hash":"sha256:70a1…",
 "license":"green","privacy":"public",
 "members":[{"name":"records-lang=it","root":"sha256:…","bytes":…},{"name":"records-lang=en","root":"sha256:…","bytes":…},
            {"name":"bundle-41844ebbc0d19f2e-2f0c…","root":"sha256:…","bytes":663629},
            {"name":"index-41844ebbc0d19f2e","root":"sha256:…","bytes":2211}],
 "coverage":[{"shard":"sha256:e5c2…/41844ebbc0d19f2e/lang=it/00007","bundles":["sha256:2f0c…"]}]}
```

## 9.10 The coverage map (local)

The coverage map is each peer's own view (02 §2.5): never a member,
never signed, never the same on two peers. It lives in the state
database (`state/manifest.sqlite`, 07 §7.8) as one row per accepted
bundle and is printed by `hold vectors show --json`.

| field | type | meaning |
|---|---|---|
| `shard` | string | `"<collection_id>/<space>/<slice>/<n>"` — the part, by its rendezvous `shard_id` (04 §4.5) |
| `bundle_id` | id | |
| `producer` | key | |
| `uids` | `[first, last]` | the bundle's chunk range |
| `chunks` | integer | rows merged from it |
| `tiers` | object | `{T0, T1, T2, T3}` each `"pass"` · `"fail"` · `"skipped"`; T1 is skipped on a non-`fixed` layer, T1, T3 on a peer without the text |
| `accepted_at` | time | when it passed this peer's ladder; `null` while it has not |
| `source` | `"local"` · `"fetched"` · `"archive"` | who produced the vectors from this peer's view |
| `verified_on_use` | integer | chunks of it T4 has re-embedded and confirmed |

Derived from the rows, per part: `covered` — the chunks the accepted
bundles' chunk ids cover TOGETHER, the union read from the held
`vectors.parquet` files where a part has more than one accepted bundle
and the row's `chunks` where it has one (04 §4.5, amended 2026-10-19: a
sum closed a part over a gap); `open` — the part has any chunk without one; `leader` — the
first peer of the part's rendezvous ordering, information and not a right (04 §4.5, *amended
2026-10-20*: the open parts are a bounty list any peer may embed; `window_ends` is null
since no grace window gates embedding). A coverage claim in a neighbour's digest is
recorded beside these as `claimed_by: [key…]` per bundle and counts for
nothing until the bundle is fetched and accepted here.

**What `hold vectors show --json` prints.** `{collection_id, space_id,
snapshot_id, chunks, covered, shards: [{shard, chunks, covered, open,
leader: key or null, window_ends: time or null, bundles: [<rows as
above>]}], producers: [{key, chunks, bundles, tokens_per: {per: duration,
tokens: integer}}], vitality: "actively-held" · "dormant"}` — the
last two are the computation of 04 §4.7, which reads this map for
bundles and the
attestations this peer holds (§9.8) for checks, since signed work of
either kind counts and only one of the two is recorded here.

**Worked example.** PubMed, `year=2023`, part 11, on a peer that
embedded half of it before its successor took over:

```
{"shard":"sha256:9d3e…41ab/41844ebbc0d19f2e/year=2023/00011","chunks":30000,"covered":30000,"open":false,
 "leader":null,"window_ends":null,
 "bundles":[{"bundle_id":"sha256:2f0c…","producer":"ed25519:19…","uids":["pubmed:37000021","pubmed:37019994"],"chunks":14800,
             "tiers":{"T0":"pass","T1":"skipped","T2":"pass","T3":"pass"},"accepted_at":"2026-09-02T09:11:03Z","source":"local","verified_on_use":211},
            {"bundle_id":"sha256:9a41…","producer":"ed25519:77…","uids":["pubmed:37020007","pubmed:37041560"],"chunks":15200,
             "tiers":{"T0":"pass","T1":"skipped","T2":"pass","T3":"pass"},"accepted_at":"2026-09-05T17:48:30Z","source":"fetched","verified_on_use":48}]}
```

T1 is skipped because PubMed's layer is `abstract`, not `fixed`.

## 9.11 The certifier's pointer and anchor document

**The anchor document.** `https://<domain>/.well-known/louise-certifier.json`,
fetched over TLS; the domain's TLS chain is the anchor and the document
carries no signature of its own.

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-certifier"` | yes | |
| `version` | `1` | yes | |
| `keys` | list of `{key, valid_from: time, revoked_at: time or null}` | yes | every key the certifier has used, oldest first |
| `collections` | list of ids | yes | the certified collections this certifier stands behind |

A peer fetches it at adoption and every 24 hours with a jitter of up to
four hours; unreachable → the last state is kept and shown as `stale`
after 30 days; a Codex `certifier.key` not in `keys`, or a
`collection_id` not in `collections` → `mismatch`, and the collection is
shown as open, published by a key that claims to be the certifier
(03 §3.7). A key certifies snapshots whose sidecar time is at or after
its `valid_from`; a `revoked_at` invalidates the signatures dated after
it that no other valid key also made.

**The pointer.** Body signed under `louise/pointer/v1`:

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-pointer"` | yes | |
| `version` | `1` | yes | |
| `collection_id` | id | yes | |
| `snapshot_id` | a snapshot id (§9.4) | yes | the current certified snapshot |
| `snapshot_hash` | id | yes | |
| `seq` | integer | yes | strictly increasing per collection; a peer keeps the highest verified `seq` and discards lower ones. The BEP 44 item's own `seq` is the DHT's: the libtorrent binding manages it (*amended 2026-10-07*: `dht_put_mutable_item` takes none and increments the stored one), so a peer judges by this field, which the certifier signed, and the DHT's only keeps the newest put winning |
| `key` | key | yes | the certifier's key |
| `time` | time | yes | |

It is published twice with the same bytes: as a BEP 44 mutable item
under the certifier's Ed25519 key with `salt` = the 32 raw bytes of
`collection_id`, `seq` = `seq`, and `v` = the envelope's canonical
bytes; and at
`https://<domain>/.well-known/louise-pointer/<collection_id hex>.json`,
the fallback when the DHT is unreachable. The BEP 44 signature is the
DHT's own, over its `salt ‖ seq ‖ v`; the envelope's `sig` is the one a
peer verifies against the Codex.

**Worked example.** The Gazzetta Ufficiale's anchor at
`https://www.gazzettaufficiale.it/.well-known/louise-certifier.json`
lists `{key: "ed25519:4a…", valid_from: "2026-01-01T00:00:00Z",
revoked_at: null}` and the collection `sha256:0c8f…`; its pointer for
the August snapshot is `{body: {kind: "louise-pointer", version: 1,
collection_id: "sha256:0c8f…", snapshot_id: "2026-08", snapshot_hash:
"sha256:c07d…", seq: 20, key: "ed25519:4a…", time:
"2026-09-01T06:13:00Z"}, sig: "…"}`, stored in the DHT under
`sha1(pubkey ‖ salt)` as BEP 44 defines and served at
`/.well-known/louise-pointer/0c8f….json`.

## 9.12 The calibration member

**The set.** A calibration set is a corpus-independent file of 512
texts shipped with the platform, `calibration/<set>.jsonl` in
the platform image — one line per text, `{"i": <0…511>, "text": "…"}`,
compact, `\n`-terminated. Its id is `H(bytes of the file)`; `<set>` in
a path is the id's 16-digit segment. The platform ships one set per
modality; the Codex names the one it uses in `space.calibration.set`.

**A pair space's set** (*amended 2026-10-08*, docs/notes/input-forms.md).
A space whose layers feed the encoder text pairs (§9.3's `pair` form) is
calibrated in that form, because a gate over plain texts would pass a
backend that flattens pairs — the defect the form exists to keep out. Its
set is 512 title-and-abstract PAIRS drawn from the collection's own
records: a file of lines `{"i": <0…511>, "pair": ["<first>", "<second>"]}`,
compact, `\n`-terminated, each pair's two segments non-empty, NFC, and
free of control characters but the line feed that joins an abstract's
sections. Its id is `H(bytes of the file)`, named by
`space.calibration.set` like any set's. The draw is fixed by a snapshot
of the collection alone: its parts `sample(<the snapshot hash's 32
bytes>, 16, <the part names "<slice>/<NNNNN>">)` (§9.1), walked in
snapshot order; each of
their records cut in the pair form of its layer — the first section's body
and the rest joined by `"\n\n"`, as §9.3 states it — the first of any
identical pairs kept; the candidates ordered by the UTF-8 byte length of
the two segments together, ties by the uid's bytes; and those at ranks
⌊k × (N − 1) / 511⌋ for k = 0 … 511 taken, in that order — the shortest,
the longest and the rest spaced between (`tools/build_pair_calibration_set.py`).
It is not shipped with the platform, since those records are the
collection's and under its licence: it travels inside the member, as
`pairs` below, so it is fetched after the acknowledgement like every
member but the three of 04 §4.4. Every use of the set embeds a pair as a
pair on the document side; the query side, whose input is one text in
every space, embeds each pair as `<first>\n\n<second>`, with
`space.query.instruction` prefixed. A space whose layers feed both forms
has no one set and is refused.

**The figure set** (*amended 2026-12-13*, operator: "adapt VeGa to certify
the image embedding"; docs/notes/figure-embeddings.md D5). A space that
embeds figures (`space.figures`, §9.3) calibrates them on a set of its own,
shipped with the platform like the text set and corpus-independent like it:
`calibration/image.jsonl`, one line per figure, `{"i": <0…31>, "image":
"<sha256 hex>.<png|jpg|gif>"}`, compact, `\n`-terminated, and beside it
`calibration/image/<sha256 hex>.<ext>`, each figure's bytes exactly as its
origin published them, named by their SHA-256. Its id is `H(bytes of the
file)`, named by `space.figures.calibration.set`; since each line names a
figure by the hash of its bytes, the id binds the figures too, and a figure
that does not hash to its name is refused. Thirty-two figures, every one
distinct, because an image costs hundreds of tokens where a text costs
tens; each is prepared by the space's `figures.input` (§9.3) at every use,
so one set serves every size a space may declare. The figures are
public-domain plates of eight illustrated Gutenberg books — engravings,
line art, halftone photographs, maps, colour plates — four per book: its
distinct plates ordered by pixel count, ties by SHA-256, those at ranks
⌊k × (n − 1) / 3⌋ for k = 0 … 3 (`tools/build_image_calibration_set.py`;
`calibration/image.sources.json` says which plate each is). So the set
reaches from an 18-pixel icon to a figure the 1,120-pixel rule scales down,
in palette, greyscale and RGB, as the text set reaches from a word to a
full window.

**A set spans the encoder's whole input range, and that is a
requirement.** It read "512 short texts" until 2026-09-09, and short
texts alone cannot see the failure this gate exists to catch: a build
correct on a sentence and wrong on a full context window passes every
check while the corpus takes damage — which is not hypothetical, it is
what happened here, and the trial that missed it used sixteen short
texts. So a set carries texts at every length up to the largest `ctx`
any space it serves declares. A text longer than a given `ctx` is
truncated deterministically, so ONE long text is a full-window probe for
a small-`ctx` encoder and a genuinely long input for a large one, and a
single set therefore serves every space: it needs to reach the largest
window, and the smaller ones come free. It keeps the short end too —
degenerate inputs, tokeniser edges, near-duplicate pairs differing in
one controlled way, and every script the corpora use — because those are
the regimes a hash cannot check and length is not the only one.

None of this is hashed: the set's id is its bytes, so a set that does
none of it is still a valid set, and the requirement binds whoever
composes one rather than whoever reads it. What a peer checks is that
the id matches; what this paragraph fixes is what a set is FOR.

**The member.** `calibration/<set>.safetensors` at the SHARD's root,
written by `hold collection create` (06 §6.6) and a member of every
snapshot (`files`, §9.4):

| tensor / header | type | required | meaning |
|---|---|---|---|
| `vectors` | `[512, dim]` f32 | yes | the reference vectors, in set order, as the creator's encoder produced them, `space.document.instruction` prefixed where the space declares one (*amended 2026-11-02*), unit-normalised when `space.normalise` |
| `query_vectors` | `[512, dim]` f32 | when `space.query.encoder` is not null | the query encoder's reference vectors for the same texts, `space.query.instruction` prefixed — a pair set's as `<first>\n\n<second>` (*amended 2026-10-08*): what an asymmetric space's query runs are validated against (03 §3.3) |
| `envelope` | `[2, dim]` f32 | yes | row 0 the per-dimension mean of `vectors`, row 1 the per-dimension standard deviation |
| `pairs` | `[bytes]` u8 | exactly when the space's layers feed pairs | the pair set, the bytes of its file (above) (*amended 2026-10-08*) |
| `figure_vectors` | `[32, dim]` f32 | exactly when the space declares `figures` (§9.3) | the figure reference vectors, the figure set (above) in set order, each figure prepared by `space.figures.input` and embedded by the figure load, `space.document.instruction` before it where declared, unit-normalised when `space.normalise` (*amended 2026-12-13*): what the space's figure runs are validated against (03 §3.3) |
| `figures_set`, `figures_engine`, `figures_weights` | header | with `figure_vectors` | the figure set's id, the `engine_id` of `space.figures.engine`, and the figure load's weights digest (§9.3) |
| `set` | header | yes | the set's id |
| `encoder_engine`, `encoder_weights` | header | yes | the run the vectors came from: `engine_id` of `space.encoder.engine` (§9.3), and the weights |
| `key` | header | yes | the creator's key |

`space.calibration.vectors` = `H` over the bytes of the `vectors`
tensor; `space.calibration.query_vectors` = `H` over the bytes of the
`query_vectors` tensor, `null` in a symmetric space; `space.envelope` =
`H` over the bytes of the `envelope` tensor; `space.calibration.set` =
`H` over the bytes of the `pairs` tensor, in a pair space;
`space.figures.calibration.vectors` = `H` over the bytes of the
`figure_vectors` tensor, in a space that embeds figures; a member whose
tensors hash otherwise is refused. Beside it,
`calibration/<set>.sig.json` is an envelope signed under
`louise/calibration/v1` with body `{kind: "louise-calibration", version:
2, set, space_id, vectors: id, envelope: id, encoder_engine,
encoder_weights, key, time}` — who produced the reference, for
provenance; the Codex's hashes, not the signature, are what bind it.
Version 1 of that body carried `encoder_image`, the engine's image
digest alone, in place of `encoder_engine`. Version 3 is the same body
signing a member that carries `pairs`, and is written for such a member
alone: a text space's member and body are what they were, at version 2,
so no text space's calibration moves (*amended 2026-10-08*). Version 4 is
the body signing a member that carries `figure_vectors`, with `figures:
{set, vectors, engine, weights}` more — the figure set's id, the
`figure_vectors` hash, the figure engine's `engine_id` and the figure
load's weights digest — and is written for such a member alone, with or
without `pairs` (*amended 2026-12-13*).

**Three uses, one file.** `hold embedder check` embeds the 512 texts
(on a node whose exact run another collection's gate already asked, the
run's kept answers to the same requests: the gate is per embedder, 03
§3.3, *2026-12-06*; no byte here changes), draws `quorum.n` of them by `sample(seed, n, {"0"…"511"})` with the
peer's own seed, and passes when at least `quorum.min_pass` reach cosine
≥ `tolerance` against `vectors` and the median does; the same run
measures the benchmark in tokens per second (03 §3.3). T1's probe set is
`vectors`; T0's envelope is `envelope`; T2's golden pairs are texts
0–15 with their rows (§9.7) — in a pair space items 0–15, embedded as
pairs (*amended 2026-10-08*). Two sisters on one encoder share one
calibration member byte for byte (08 §8.3). Cosines are computed in f32
after upcasting.

**The run identity** (03 §3.3). What the platform states for every
answer of every engine the node's model runner launched:

```
run_id = H( canonical JSON of
  {"driver":  "<the device's kernel driver and compute runtime, with versions, as the platform reads them; \"cpu\" on a CPU>",
   "engine":  <the engine object of §9.3, as LAUNCHED: `image` the digest of the image actually running, or of a backend's installed files>,
   "weights": "<the weights digest of §9.3, of the file or the directory actually loaded>"} )
```

The platform computes it from what it launched, never from a
declaration, and states it in one of two ways (*amended 2026-10-08*,
docs/notes/vega.md): VeGa by a **receipt** for every input (below);
a **front** — an endpoint not behind VeGa — in the response header
`Louise-Run` of every answer, which counts for nothing on an answer
through VeGa. Each describes a run on
request — VeGa at `GET /vega/runs/<run_id>`, a front at
`GET /louise/runs/<run_id>` — answering with that same object, which is
where a statement's `engine`, `weights` and `driver` come from.

Five things make "what it launched" computable, and a platform that
states a run follows all five:
- **`image`.** Behind a front: a process cannot see the digest of the image
  it runs in; only the container runtime knows it. A front therefore learns
  its `image` from a deployment pinned by digest and refuses to start
  otherwise: a tag is not an image. A digest-pinned deployment IS the
  observation, since the runtime runs nothing else. An engine the
  runner installed after the image was built — a backend fetched at
  run time — is not in that image, and a front states no run for it.
  Behind VeGa every engine is such a backend, and its `image` is the
  tree digest of its installed files (§9.3), which the wrapper computes
  at every load while the backend loads, reading again only a file whose
  device, inode, size, modification or change time at its physical path
  moved since it was last read.
- **`args` and `env`.** They are the engine's as §9.3 writes them —
  `${WEIGHTS}`, `${PORT}` and `${BACKEND}` unsubstituted, and only the
  variables set for the engine — never the process's raw argument vector
  and environment, which carry a port, a path and a container's host
  name that change at every start and would make every restart another
  run. A front checks that the process serving the answer is the one it
  read them for — by pid and start time, before and after the answer —
  and that it matches them; a process that does not match states none.
  VeGa's wrapper is the backend's parent: the vector is the one it
  passed and the variables the ones it gave, and a load whose variables
  are not in the environment the backend was started with states no run; an
  answer given while the backend was reloaded or had exited gets no
  receipt.
- **`options`.** For an engine that receives its load options over its
  own protocol, the options as the runner sent them (§9.3) — behind
  a front, read at every launch from the runner's record of that load, never
  from its configuration, which the runner completes with defaults of
  its own; behind VeGa the load call itself, which the wrapper receives.
  The environment the runner sets for it is its `env`, not an option.
  Absent for an engine started by its argument vector alone.
- **`weights`.** Hashed at every launch, from the bytes on disk; behind
  VeGa while the backend reads them, and a load whose weights are not
  hashed within half an hour states no run.
- **`driver`.** The kernel's release and the kernel module the card is
  bound to, with its version, as the platform reads them, then the
  compute runtime. Behind VeGa the runtime is the driver library the
  backend loads (*amended 2026-10-08*): the one its processes' own
  environment directs the compute runtime to (on the reference node
  Level Zero's `ZE_ENABLE_ALT_DRIVERS`, which LocalAI's `run.sh` exports;
  the environment the wrapper gave, where none can be read), else the
  one its own `lib/` carries; each written `<file name> sha256:<hex>`,
  the file a link names, so its version is in the name and its bytes in
  the digest. Processes naming two drivers, or a `lib/` carrying two,
  state no run. A backend that loads no driver of its own is read as
  before, from the runner's image's package database. Never the runner
  image's driver for a backend that loads its own: that is a driver the
  backend does not run.

So the same engine relaunched unchanged states the same run, and a
changed flag, a changed load option, a changed weights file, a changed
image or backend file or a changed driver each states another.

**The tag, the receipt and the receipts route** (*amended 2026-10-08*,
docs/notes/vega.md; operator's proposal, approved in principle, its
bytes under review). How VeGa states the run of each answer, and how
Louise reads it. The tag, the two digests and the receipts route are a
**wire format**: what Louise sends through the runner, what the wrapper
digests, and what VeGa answers. The intake between the wrapper and VeGa
is not: both ends are this platform on one node, and it is fixed here
so that two programs agree. The runner's own API — LocalAI's
`/v1/embeddings` — is the runner's, and Louise fixes only the two things
below in it.

*The request.* Louise sends an embedding request to the runner, naming
the encoder's `vega-` model, with every input TAGGED and
`"encoding_format": "base64"`, so that the vectors come back as the
float32 bytes the backend produced and no decimal is read at all. A
text-pair input is sent as a tagged pair, never in another field.

*The tag.* Every input is one string:

```
"\x1eVEGA/1\x1e" + canonical JSON (§9.1) of
      {"form": "text", "id": "<id>", "text": "<the text>"}
   or {"form": "pair", "id": "<id>", "pair": ["<first>", "<second>"]}
   or {"form": "image", "id": "<id>",
       "image": {"png": "<the PNG, base64>", "sha256": "sha256:<hex of the PNG>"},
       "text": "<what goes before the image>"}
```

The marker is the eight characters U+001E, `VEGA/1`, U+001E — bytes
`1e 56 45 47 41 2f 31 1e` — which canonical JSON never contains raw. `id`
is 128 random bits as 32 lowercase hexadecimal digits, fresh for every
input and never reused. A pair is the layer's `pair` form (§9.3). The
wrapper refuses, and answers nothing for, an input that does not start
with the marker or carries it elsewhere, a body that is not exactly one
of the two objects — another key, a missing one, an id of another form,
a number, a duplicate key, any byte the canonical form would write
otherwise — a text carrying the pair marker of the backend's own pair
form, which only the wrapper writes, a pair sent to a backend loaded
without `pairs:true`, and a request that carries token ids, which no
tag can bind. It strips the tag and forwards the bare text, or the pair
in the form the backend reads.

*The image form* (*amended 2026-12-13*, operator: "adapt VeGa to certify
the image embedding"; docs/notes/figure-embeddings.md D4) carries a figure
as §9.3's `space.figures.input` prepares it, a PNG — base64 in the canonical
alphabet with its padding (RFC 4648 §4), at most 16 MiB of PNG — and its
SHA-256, and `text`, the space's `document.instruction` or `""`. It has no
`window`: an image's tokens are fixed by its size. The wrapper refuses an
image whose bytes are not the SHA-256 its tag names, or not a PNG, an image
to a backend whose load names no projector (`MMProj`, a second file of its
weights, below), and media in a request's own fields (`Images`, `Videos`,
`Audios`) beside a tag, which no tag binds; it forwards `text` as the input
and the PNG as the request's one image, which the engine places after the
text as llama.cpp's server places an OAI content array `[text, image]`. A
wrapper that predates the form refuses it as an unknown form, never misreads
it, so the form joins `VEGA/1` as `window` did. `VEGA/1` is the version of this protocol
— the tag, the receipt and the routes together — and a change to any of
them is `VEGA/2`.

*The batch* (*amended 2026-11-16*, operator's "W", docs/notes/vega-batch.md:
`VEGA/2`). One input may carry a whole request's inputs, so the runner calls
the wrapper once per request instead of once per input:

```
"\x1eVEGA/2\x1e" + canonical JSON (§9.1) of {"form": "batch", "items": [<item>, …]}
```

where every item is exactly a `VEGA/1` tag's object — its `id`, its form, its
content, its `window` where cut — 1 to 1,024 of them, every `id` distinct.
An item's input digest and receipt are therefore those of the same input
sent alone. The wrapper embeds the items in order, one backend call each,
exactly as it embeds a `VEGA/1` input, and answers ONE final vector: the
items' vectors concatenated in item order, each the same length. One item
refused refuses the batch. The wrapper refuses a batch that is not exactly
this, as it refuses a tag; it still accepts `VEGA/1` inputs.

*The two digests.* The **input digest** is `H` of the canonical JSON of
the tag's object without its `id` — `{"form": "text", "text": "…"}` or
`{"form": "pair", "pair": ["…", "…"]}`, or for an image
`{"form": "image", "image": {"sha256": "…"}, "text": "…"}`, the PNG named by
its SHA-256 alone — what was asked, independent of who asked. The **vector digest** is `H` over the vector as IEEE-754
binary32, little-endian, its components concatenated in order: the bytes
the backend produced. Both are written `sha256:<hex>`.

*The receipt.* For every input it answers, the wrapper sends VeGa

```
{"id": "<the tag's id>", "run_id": "sha256:…", "input_digest": "sha256:…", "vector_digest": "sha256:…"}
```

and returns the vector only after VeGa acknowledges holding it. With no
acknowledgement within two seconds it fails the call with the gRPC status
UNAVAILABLE and a message containing `VeGa unavailable`, which the runner
passes on and Louise reads as a deferral: never a vector without its
receipt. An answer the runner would transform before returning it —
per-token vectors it pools itself — gets no receipt: the wrapper refuses
it, since no receipt could name the vector Louise would receive. The
receipt is not signed and has no id of its own: it is read once, from
this node's VeGa, by this node's writer.

*The routes*, read-only HTTP at `VEGA_URL` (07 §7.8):

| route | answer |
|---|---|
| `GET /vega/receipts?ids=<id>,<id>,…` | `200 {"receipts": [<receipt>, …]}` — one per id VeGa holds; an id it does not hold is simply absent. 1 to 1,024 ids, comma-separated; any other request, or an id of another form, is `400` |
| `GET /vega/runs/<run_id>` | `200` the run object above, `{"driver", "engine", "weights"}`; `404` for a run VeGa was never told |
| `GET /vega/loads?model=<name>` | `200 {"model", "run_id", "pid", "since"}`, the model's load in force (*the loads*, below); `404` when no load of it was told in the last 15 s; `400` without a name |

VeGa keeps a receipt a bounded time — ten minutes, at most 100,000 —
since it is read seconds after its answer; one gone when Louise asks is
a deferral, and she embeds again. It keeps runs across restarts, since a
statement may be written long after the answer that named its run. An
id is one-time: the first receipt for it stands, the same receipt again
is acknowledged, and another one for that id is refused.

*The intake* (platform-internal). A unix socket on a dataset the
runner's container and VeGa's both mount; one canonical-JSON line each
way. The wrapper sends `{"kind": "run", "run_id", "run"}`, accepted only
when `run_id` is `H` of `run`'s canonical JSON, and
`{"kind": "receipt", "id", "run_id", "input_digest", "vector_digest"}`,
refused with `unknown-run` when it names a run VeGa was never told; each
connection is told its run before its first receipt. A batch's receipts go
in ONE line, `{"kind": "receipts", "run_id", "receipts": [{"id",
"input_digest", "vector_digest"}, …]}` (1 to 1,024), held all or none and
acknowledged once, before the batch's vector goes back (*amended
2026-11-16*); a service that does not take that line is sent the receipts
one line each. The answer is
`{"ok": true}` or `{"ok": false, "code": "unknown-run" · "conflict" ·
"invalid", "error": "<why>"}`. A line is at most 1 MiB.

*The loads* (*amended 2026-11-29*, architecture, docs/notes/vega.md: what
answers a model NOW, so that a record built from a model's answers names
the engine that gave them). A Codex or a step's method names a model by
its configuration, which an engine swap leaves unchanged: batches written
after it would carry the old engine while another wrote them, every check
passing. So the wrapper tells VeGa each load in force:

```
{"kind": "load", "model": "<name>", "run_id": "sha256:…", "pid": <n>, "since": <ms>}
```

- `model` is the model's NAME, its configuration's `name:`: unique on the
  node, and the name requests are routed by. LocalAI's server gives it to
  every backend it starts, in `LOCALAI_MODEL_NAME`, after the model's own
  environment, so that no model's file names it otherwise. It is not the
  model's file: two models with other options can share one `.gguf`.
- `run_id` is the run the load was stated under; it must be a run VeGa was
  told (`unknown-run` otherwise).
- `pid` is the backend's process; `since` is when the load was stated, in
  milliseconds since the epoch, by the wrapper's clock.

It is told before the load answers, where VeGa is reachable, so a request that
woke the model finds its load at once. It is told again every 5 seconds while
the load is in force, idle or parked alike: a park leaves the process and its
run.
A load in force asked again, one the backend answers "already loaded" (a
parked model coming back), is the same load: the same `since`. A load whose
run cannot be stated tells nothing. A backend not given its name tells
nothing either.

VeGa serves a load ONLY WHILE FRESH: told within the last 15 seconds. So a
wrapper gone, or one that cannot reach VeGa, leaves no load standing, and a
restarted VeGa knows every load again within 5 seconds. It holds loads in
memory only.

A reader that finds the same `run_id` before and after a batch knows the batch
ran under that run. A `404` at either read is a deferral. A `run_id` that
differs means a load came between the two reads, and the batch is not that
run's.

*Reading the answer.* A base64 vector is its float32 bytes, a whole
number of four-byte components, as they are. A vector the runner writes
as JSON numbers is read only by the exact parser (`app/vega/client.py`,
`parse_response`), never by a general JSON reader: each number is the
binary32 nearest its decimal, rounded directly to binary32 and never
through a binary64 — through one, `7.038531e-26` and `-7.038531e-26`
land on their even neighbour, and of the shortest decimals that read
back to each finite binary32, which is what the runner (Go) writes,
these two are the only ones that do (exhaustive over all 4,278,190,080,
`tools/vega_f32_json.go`) — and `-0` is negative zero, which a general
reader takes for the integer 0. The vector of a `VEGA/2` input is split into
its items' vectors, equal parts in item order; one that does not split
evenly is a refusal. A vector that is not finite is not verified: it is the
engine's numeric failure, which the client asks again for. Louise then
reads the receipts of the batch and takes its vectors only when every
input has one, every input digest is the one she computed for what she
sent, and every vector digest is `H` of the bytes she received; the
receipts' run is the answer's run, held to 03 §3.3 before a write or a
query (two runs in one batch: each held to it). No receipt, VeGa
unreachable or the wrapper's `VeGa unavailable` is a deferral; a digest
that does not match, or a receipt or body that is not well formed, is a
refusal.

**The request's level.** Every request a node makes to a model endpoint
— an encoder, a reranker, the chat model, the translation model —
carries the request header `Louise-Level`, one of `corpus` · `ahead` ·
`translate` · `query` · `rerank` · `chat`, lowest first: the node's own
order of model work — corpus embedding, then work done for a question no one
has asked yet, then a query's steps in their order, so a query further along
goes first (*amended 2026-10-25, operator*: the same five values; the order
was corpus · translate · chat · rerank · query. *Amended 2026-12-09,
operator, Q1 A*: `ahead` added, the level of every step of a suggested
follow-up searched before a reader picks it, docs/notes/hands-free-voice.md
§10.2 — below every person's step, above the corpus; a picked one's steps
not yet begun go at their own level).
It is advisory. A model platform may use it to hold the device's
clock while a person waits, and for nothing an answer
depends on: the same request gives the same answer at every level, and
an endpoint that ignores the header loses nothing but speed.

**The fingerprint.** Its sixteen texts are fixed by the set's bytes
alone. The set is ordered by the UTF-8 byte length of `text` — a pair
set's by its two segments' together, and its sixteen are embedded as
pairs (*amended 2026-10-08*) — ties
broken by `i`, and the texts at ranks ⌊k × 511 / 15⌋ for k = 0 … 15 are
taken: the shortest, the longest and fourteen spaced between. They are
embedded one at a time, truncated as a chunk is. A run's fingerprint is
`H` over the sixteen vectors, in that order, each as the endpoint
returned it, converted to little-endian f32 and concatenated. The gate
embeds the same sixteen a second time as the peer contributes, with its
batching and concurrency. The run is batch-invariant at those settings
when the bytes are equal (03 §3.3, *amended 2026-10-25*; the band of
2026-10-12 is gone). Before that the gate embeds the sixteen one at a
time a second time, in reverse order; bytes that differ fail the run
(invariant 12). An asymmetric space's query run has its own
fingerprint, over the same texts with `space.query.instruction`
prefixed. A figure run's (*amended 2026-12-13*) is over the figure set's
32, each prepared by `space.figures.input`, ordered by its pixels after
that rule (width × height), ties broken by `i`, the figures at ranks
⌊k × 31 / 15⌋ for k = 0 … 15 taken; its batches carry the largest
figures as a text run's carry the longest texts.

**The peer's calibration statement.** The member above is the space
author's reference. What a contributing peer produces when it passes
the gate (03 §3.3) is a different object, and the one every other
document means by "a compliant encoder": an envelope (§9.2) under the
domain `louise/calibration/v1`, kept in `state/` and published in this
peer's digest (§9.9), with body

```
{kind: "louise-calibration-run", version: 3 · 4,
 space_id, collection_id, set, role: "document" | "query" | "figures",
 run: <run_id>, engine: <engine, §9.3>, encoder_weights, driver: <string>,
 fingerprint: <id>, batch_invariant: <boolean>,
 seed, sampled: [<integer 0…511>…], passed: <integer>,
 worst: <decimal>, median: <decimal>,
 max_input_tokens: <integer>, tokens_per_s: <integer>,
 key, time}
```

`sampled` is the `quorum.n` texts the sampler of §9.1 drew with `seed`;
`passed` is how many reached `tolerance`; `worst` and `median` are the
cosines over them. `max_input_tokens` is what the endpoint accepted, so
a verifier knows not to sample a chunk this peer could not have
embedded whole, and `tokens_per_s` is the benchmark §4.5 weights
rendezvous by.

`run` is the run identity the platform stated. `engine`, `encoder_weights`
and `driver` are what it stands for, written out as the Codex writes its
own engine (§9.3). The engine's `engine_id` is what the peer's bundles,
attestations and benchmarks carry. `role` says whether the run embedded
documents (against `vectors`), queries (against `query_vectors`) or
figures (against `figure_vectors`, *amended 2026-12-13*: `set` is then
the figure set's id, `sampled` indexes it, 0…31, and `encoder_weights`
is the figure load's weights digest, §9.3).
`fingerprint` and `batch_invariant` are the gate's own measurements
(03 §3.3); a run that is not batch-invariant is validated for
single-text, one-at-a-time work only.

**Version 5** (*amended 2026-10-31*, operator's choice C;
docs/notes/near-exact-runs.md) is every run's statement from then on:
the body above with four keys more:
- `exactness`: `"exact"` or `"near"`;
- `loads`: the fresh loads the gate measured;
- `load_variation`: the worst cosine between two answers of one text, as
  a decimal; `"1"` when they were byte-equal;
- `cpu_reference`: `{run, worst, median}` against the stored CPU reference
  (the CPU twin's run, and its 512 answers' worst and median cosine), or
  `null` where none is stored.

They are part of the verdict a write is admitted by:
- an exact run's `load_variation` is `"1"`;
- a near-exact run measured at least 3 loads, varies by no more than
  `0.99999`, and reaches `0.999` against a stored CPU reference;
- any run below the review line `0.995` against one fails.

Before version 5 the gate's own-bytes verdict was not in the statement, so
it did not reach the write. Versions 3 and 4 stay read, meaning "exact,
one load, no CPU reference".

**Version 6** (*amended 2026-11-11*, operator's choice B: the signed proof
says how many fresh contexts the run was tested on;
docs/notes/idle-context-brief.md §1.4) is the version-5 body with two keys
more, written for a run that creates its context per request
(`context_on_demand` among its engine's load options, or asked on fresh
contexts by the gate) and for no other, so no other statement moves:
- `contexts`: the contexts of their own the gate's probes were asked on,
  each counted by the engine as created (03 §3.3);
- `context_variation`: the closest an answer on one came to the same
  text's first answer, as a decimal; `"1"` when every one was the same
  bytes. It is already counted in `load_variation`.

The count is part of the verdict: a version-6 statement of a run that
creates its context per request passes only with `contexts` at least 300.
A version-5 statement of such a run stays read as written by others, and
its holder gates the run again before writing from it — not a failure.

A run whose model parks (*amended 2026-11-26*; 03 §3.3) is asked after 64
counted park-and-return cycles too. The statement has NO key for them: what
the answers differ by is in `load_variation`, and that the cycles were
counted is the holder's own record (`gate-parks.json`, beside its batching),
bound to the digest of the statement body of the same pass, which it
requires before writing from a run whose model parks now.

A peer keeps one statement per run it has validated, and a vector is
written only from an answer naming a run with a passing statement for
the space (03 §3.3). Version 4 is this body whose `engine` is a backend
engine (§9.3), and is written for such a run alone: a run of any other
engine is stated at version 3, so no statement already held moves and
none is gated again (*amended 2026-10-08*, docs/notes/vega.md). Version 2 is this body with an `engine` that
cannot carry `options` (§9.3). A version-2 statement stays valid as
written and is read beside version 3: its run is unchanged, and gating
it again would recompute a verdict already held (operator, 2026-10-03).
Version 1 of this body carried `encoder_image`, the engine's image
digest alone, in place of the run, and had no fingerprint.

**Worked example.** The text set shipped as `calibration/6b1a3f0e9c2d4b7f.jsonl`
(`sha256:6b1a3f0e9c2d4b7f…`); the PubMed Codex names it, and its member
`calibration/6b1a3f0e9c2d4b7f.safetensors` holds `vectors [512, 768]`
and `envelope [2, 768]` with `space.calibration.vectors: "sha256:d4…"`
and `space.envelope: "sha256:77…"`. A sister of PubMed on a
domain-trained encoder names the same set and a different member.

## 9.13 Licence terms and the acknowledgement

**The terms member.** `LICENSE-TERMS` at the SHARD's root: the origin's
terms text as published, byte-exact, never converted — the repository
marks the source file binary so no checkout changes a line ending
(06 §6.1). `license.terms_sha256` = `H(bytes of LICENSE-TERMS)`; a
green collection has `terms_sha256: null` and no member. Before an
acknowledgement a peer may fetch exactly `codex.json`, `snapshots/*` and
`LICENSE-TERMS` (04 §4.4).

*Amended 2026-11-29* (operator, "Option A"): a step-sister (02 §2.7) has two
terms texts, her source's and her method's weights', and BOTH travel:
`LICENSE-TERMS` (the source's) and `LICENSE-TERMS-METHOD` (the weights'),
each byte-exact, each hashed in the Codex's `license.terms` (§9.3); a text
whose class is green is absent with its null. ONE acknowledgement covers
both: its `terms_sha256` is the Codex's `license.terms_sha256`, `H` over the
canonical JSON (§9.1) of the `terms` list, and the gate compares it with
that `H` recomputed from the members present now. It is null only where both
entries are null. A green source with a green model needs no
acknowledgement, and the Codex still states both texts' nulls.

*Amended 2026-12-06* (operator, verbatim: "ODbL 1.0 the seeding of a
corrected part is the easiest way to comply, in any case some peer will
integrate the published fixes anyway";
docs/notes/step-sister-authors-amendment.md §6). When her method left her
Codex, her second text became her OWN licence: the Open Data Commons Open
Database License 1.0, byte-exact as its publisher serves it
(`app/plugins/step/TERMS.txt`, `sha256:607680718977f6f6…`), in the member
`LICENSE-TERMS-OWN`, its `license.terms` entry `{of: "own", sha256}`. Its
§4.6 makes anyone who publicly uses a database made from her, or a work
produced from one, offer the alterations; seeding a corrected part
complies. Its share-alike makes it yellow (04 §4.4, as CC BY-SA), so her
class is never green and holding her asks an acknowledgement; one
acknowledgement of the ODbL over a green source covers every step-sister
of a green source. Every reader of the terms members — create, `hold
collection ack` (which prints both texts), `check`'s `license`, the
snapshot's `files`, the fetch before an acknowledgement — reads them
through one resolution (`app/hold/shard.py` `terms_members`), each text
against its own pin.

**The acknowledgement.** `state/ack.json` in the collection's state
directory (07 §7.8), local, never a member:

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-ack"` | yes | |
| `version` | `1` | yes | |
| `terms_sha256` | id | yes | the hash of the text acknowledged |
| `time` | time | yes | when |
| `collection_id` | id | yes | the collection through which it was recorded |

An acknowledgement is of a text: every gate compares `terms_sha256` with
`H` of the `LICENSE-TERMS` member present now, through one resolution
(`app/engines/licensing.py`), and a collection whose Codex names a hash this
peer has acknowledged under any collection is acknowledged.

**Worked example.** Wikipedia: `LICENSE-TERMS` is the CC BY-SA 4.0
legal code as Wikimedia publishes it, `sha256:8e4a…`; after `hold
collection ack wikipedia-de`, `state/ack.json` reads `{"kind":
"louise-ack","version":1,"terms_sha256":"sha256:8e4a…","time":
"2026-09-02T08:00:41Z","collection_id":"sha256:b7…"}`, and the French
Wikipedia collection, whose Codex names the same hash, is acknowledged
by it.

**The web-sources acceptance.** `state/web-sources-ack.json` under
`LOUISE_ROOT` (07 §7.8), local, never a member: one per node, recorded
by `hold collection ack --web-sources` (04 §4.4).

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-web-sources-ack"` | yes | |
| `version` | `1` | yes | |
| `terms_sha256` | id | yes | `H` of the disclaimer text the platform ships, byte-exact |
| `time` | time | yes | when |

It is resolved by the same function as every acknowledgement: it
counts while its `terms_sha256` equals the hash of the text the running
platform ships, so a changed disclaimer asks again.

## 9.14 Relations

**Path.** `relations/<slice>/<NNNNN>.jsonl.zst`, one part beside each
record part of the same slice and number (05 §5.5), listed in the
snapshot's `relations` with its `root` (§9.4) and re-issued with its
record part. The file uses the framing of §9.5 with the index's `uids`
map keyed by `from` (the frame and line of the first edge of each
record).

**The edge line.** Compact JSON, keys in this order, `\n`-terminated:

| key | type | required | meaning |
|---|---|---|---|
| `from` | uid | yes | a record of this collection, in this part |
| `to` | string | yes | a uid of this collection, or a canonical id `<namespace>:<id>` left unresolved |
| `type` | string | yes | `<prefix>:<name>`, registered by the plugin: a standard vocabulary's prefix and property where one fits — `eli:cites`, `eli:amends`, `eli:repeals` (ELI), `bf:otherEdition` (BIBFRAME 2.0), `foaf:isPrimaryTopicOf` (FOAF) — else the plugin's own, `pubmed:cites`, `pubmed:ErratumIn` (*amended 2026-11-12*: the practice since the legal plugins, written down) |
| `snapshot` | a snapshot id (§9.4) | yes | the snapshot in which the edge was first listed |

**An annotations collection's edges** (*amended 2026-10-09*; 02 §2.10,
05 §5.5) are its claims, one per claim record, `from` = the claim's
`subject`, `to` = its `object`, `type` = `annotations:<claim type>`
(`annotations:same-work`, `annotations:translation-of`). Both ends are
uids of the collection the Codex's `annotates` names, so `from` is a record
of THAT collection and the part is the one holding the claim. The edge is
the annotator's explicit statement, which is what 05 §5.5 asks of an edge.

*Amended 2026-10-20* (A-K2, A-K3): the three claim types of 2026-10-20
make these edges, each in the part holding the claim. A `mention`: `from`
= the chunk's RECORD uid (a chunk is not a uid), `to` = the entity's
canonical id, `type` `annotations:mention`. A `relation`: `from` = the
subject entity's uid in the entity target (`wikidata:<native_id>` — an
entity is a record of a collection the Codex annotates, which is what
lets `from` be a record), `to` = the object's canonical id, `type`
`annotations:relation`; the property stays in the claim, not in the edge.
A `community` has no edge of its own: its members are edges `from` each
member's record uid `to` the community claim's own uid
(`annotations:<n>`), `type` `annotations:member-of`.

*Amended 2026-11-16*: a `language-stage` claim: `from` = the subject
record's uid, `to` = the stage's canonical id, `type`
`annotations:language-stage`; a claim whose `object` is null (a person's
"not an older stage") makes no edge.

*Amended 2026-11-29* (06 §6.8): the git plugin's edges are
`code:imports` (a module's record → what its import names),
`code:calls` (a function or method → the callee as written) and
`code:member-of` (a method → its class; a top-level function or class →
its module), `code:parent` (a commit → each of its parents) and `code:tags`
(a tag → the commit it names). `to` is a uid of this collection where the tree at the
run makes it deterministic, else `py:<dotted name>`, unresolved.

Edges are sorted by (`from` bytes, `type` bytes, `to` bytes); the
direction is from → to as the source states it.

**Worked example.** The Gazzetta Ufficiale, slice `year=2024`, the
decree that amends decree 81/2008:

```
{"from":"gazzetta:eli-id-2024-03-12-31","to":"gazzetta:eli-id-2008-04-09-81","type":"eli:amends","snapshot":"2026-08"}
{"from":"gazzetta:eli-id-2024-03-12-31","to":"eli:eu:dir:2019:1937","type":"eli:cites","snapshot":"2026-08"}
```

The second edge points outside the collection at a European directive
and stays unresolved until the asking peer names the collection to
resolve it against.

## 9.15 Seals

**Path.** `seals/<snapshot_id>.json` at the SHARD's root, certified
collections only (03 §3.7); canonical JSON; its transport root and size
are in the snapshot's `files`, which the certifier signs, so the
evidence is bound to the snapshot it was captured for. Beside it,
`seals/lists/<sha256>.xml` holds each trusted list — the national list and
the LOTL — that its entries name by hash, byte for byte, also in `files`
and in the same member: a peer that fetches the seals holds what archival
mode judges them against (*amended 2026-10-08*; the lists had stayed on
the certifier).

| field | type | required | meaning |
|---|---|---|---|
| `kind` | `"louise-seals"` | yes | |
| `version` | `1` | yes | |
| `collection_id`, `snapshot_id` | | yes | |
| `entries` | list | yes | one per sealed origin file, sorted by `file_hash` |

An entry:

| field | type | required | meaning |
|---|---|---|---|
| `file_hash` | BLAKE2b-128 | yes | the sealed file's hash. A record parsed from it carries that hash in `extra.seal` (§9.5), which is how it finds its entry: a record's own `origin_hash` covers the document alone (02 §2.3), so the two are different values and the reference is explicit |
| `format` | `"cades"` · `"pades"` · `"xades"` | yes | the seal's envelope |
| `seal` | `{b64: string}` | yes | the signature envelope itself, DER as base64 — the CMS `SignedData` for CAdES and PAdES, the `<ds:Signature>` element for XAdES; DETACHED, its encapsulated content removed (*amended 2026-10-07*: the evidence stays small however large the issue, and archival mode verifies over `content_sha256`, not the bytes); for XAdES, the element's bytes, every namespace in scope declared on it and every `ds:Object` but the qualifying properties removed (*amended 2026-10-07*) |
| `content_sha256` | id | yes | the message digest the signature commits to, taken from the envelope's signed attributes. For XAdES, the `DigestValue` of the signature's ONE data reference, which must be SHA-256 (several data references, or another digest, are refused). Archival mode verifies the signature over `seal` and checks it commits to this value; it is NOT `file_hash`, which is BLAKE2b-128 of the sealed file (below) and is what live mode re-fetches against |
| `signer` | object | yes | `{subject, issuer, serial}` of the signing certificate, as strings |
| `chain` | list of strings | yes | the certificate chain, DER as base64, leaf first |
| `revocation` | list of `{kind: "ocsp" · "crl", b64: string, time}` | yes | the responses captured at validation — embedded in the envelope, given, or fetched by the certifier — kept only when they are about this entry's chain (an OCSP response naming one of its serials, a CRL issued by one of its issuers); `time` is the response's producedAt or thisUpdate. An entry that carries any is validated HARD-FAIL on revocation: every certificate of the path that declares a responder must have an answer among them, and a revoked one fails (*amended 2026-10-07*) |
| `timestamp` | `{b64: string, time}` or null | yes | an RFC 3161 token over the sealed bytes, when one was obtained |
| `trusted_list` | `{lotl_sha256: id, tl_sha256: id, url: string}` | yes | the List of Trusted Lists and the national list the chain validated against, hashed. A list is trusted for WHO SIGNED IT: at capture the LOTL's XAdES signature is verified with a certificate the Official Journal announced and the national list's with one the LOTL's pointer for its territory names, valid at its signing time; archival mode re-verifies the national list against the LOTL whenever both are held (*amended 2026-10-07*) |
| `verified_at` | time | yes | when the certifier validated it |

`origin-seal` in archival mode verifies the signature in `seal` over
the digest in `content_sha256` and validates its certificate path
against `chain`, `revocation` and `trusted_list`, with no network and
without the sealed bytes; in live mode it
re-fetches the sealed file, checks it hashes to `file_hash`, recomputes
from its bytes the digest the envelope commits to (the attached content of
a `.p7m`, a PDF's signed byte range, a XAdES document's data reference),
and validates now against the current lists — the current LOTL trusted
for a key the LOTL held names for itself, the current national list for
one the current LOTL's pointer names — and fresh revocation responses,
hard-fail; a list or a responder that cannot be had makes it
inconclusive, never a failure. The sealed files themselves travel
only in the optional member `origin-<slice>` (§9.16), never in the
records.

**Worked example.** One entry for the Gazzetta issue of 12 March 2024,
whose `.p7m` hashes to `4e1a…` and whose acts are the records carrying
that `file_hash`: `{"file_hash":"4e1a…","format":"cades","signer":
{"subject":"CN=…, O=Istituto Poligrafico e Zecca dello Stato",…},
"chain":["MIIG…","MIIF…"],"revocation":[{"kind":"ocsp","b64":"MIIB…",
"time":"2026-09-01T06:10:12Z"}],"timestamp":{"b64":"MIIC…","time":
"2026-09-01T06:10:14Z"},"trusted_list":{"lotl_sha256":"sha256:…",
"tl_sha256":"sha256:…","url":"https://eidas.agid.gov.it/TL/TSL-IT.xml"},
"verified_at":"2026-09-01T06:10:15Z"}`.

## 9.16 Members and torrents

**Member names.** A member is one unit a peer fetches or shares
(02 §2.6). Its name is fixed by its kind:

| name | files | root |
|---|---|---|
| `records-<slice>` | every `records/<slice>/<NNNNN>.jsonl.zst` (or `.parquet`, §9.5) of the current snapshot | per part, in the snapshot |
| `relations-<slice>` | `relations/<slice>/*.jsonl.zst` | per part, in the snapshot |
| `figures-<slice>` | `figures/<slice>/*.fig.zst` | per part, in the snapshot |
| `bundle-<space>-<bundle_id hex>` | the four bundle files | member root, in the bundle event and the digest |
| `vectors-<space>-<slice>`, `buckets-<space>-v<n>-g<k>` | names only: resolve to the bundles covering those chunks (04 §4.3) | — |
| `centres-<space>-v<n>` | `vectors/<space>/centres/v<n>.safetensors` | in `index.json` |
| `index-<space>` | `vectors/<space>/index.json` | in the digest |
| `calibration-<set>` | `calibration/<set>.safetensors` and `.sig.json` | in the snapshot's `files` |
| `validation` | `validation.json` | in the snapshot's `files` |
| `terms` | `LICENSE-TERMS` | in the snapshot's `files` |
| `terms-own` | `LICENSE-TERMS-OWN` | in the snapshot's `files`; a step-sister only, her own licence (*amended 2026-11-29*, *2026-12-06*, §9.13); of kind `terms`, fetched before an acknowledgement as `terms` is |
| `slicing` | `slicing/<sha256 hex>.json`: the family map a slicing block names (§9.3; *amended 2026-10-24*) | in the snapshot's `files` |
| `select` | `select/<sha256 hex>.toml`, one per rule: the selection rules an annotations Codex's targets pin (`annotates[].select`, §9.3; *amended 2026-11-23*, operator: "A"), each the rule's bytes as given | in the snapshot's `files` |
| `seals-<snapshot_id>` | `seals/<snapshot_id>.json`, and `seals/lists/<sha256>.xml` for each trusted list its entries name (*amended 2026-10-08*) | in the snapshot's `files` |
| `origin-<slice>` | the sealed origin files of a certified collection, optional | per file, in the digest |
| `rage-settings` | `rage-settings/<key hex>.json`, one per signer: recommended RAGE settings (§9.19), optional | per file, in the digest's `files` (*added 2026-11-01*) |

No two kinds share a shape (the text index's `index-<slice>`, which shared
`index-<space>`'s, left the table on 2026-10-08), and a slice name of 16
lowercase hexadecimal characters stays refused (§9.3).

A member of one file has that file's pieces root as its `root` (§9.5).
A member of several files has a root per file, and its member root is
`H` over the canonical JSON of the list `[[path, root, bytes], …]` in
path byte order; the digest lists the files.

**Torrents.** Every file of a member is one BitTorrent v2 torrent
(BEP 52), and the torrent is a function of the file's path, size and
root alone, so two honest publishers produce one infohash. The info
dictionary contains exactly: `meta version: 2`, `name` = the member
name, `piece length: 16777216`, and `file tree` with the one file at its
SHARD-relative path carrying `length` and `pieces root` — for a bundle,
which deliberately rests outside the SHARD (§9.7), the path is relative to
the bundle directory instead, so its member root is a function of the
bundle alone; no `private`
flag, no comment, no creation date, no creator, no announce list — the
swarm is found under the snapshot's swarm key and by the digests'
`peer_port`, never by the infohash in the DHT (below). The infohash is
SHA-256 of the bencoded info dictionary, truncated to 20 bytes where the
DHT needs 20; the piece layers are exchanged in the swarm. A member of
several files is that many torrents. Nothing is served from a torrent
that is not in the SHARD, in `state/bundles/` (§9.7), or in the
platform's encoder store (04 §4.3), and the same key that signs digests
seeds them.

**DHT keys.** The mainline DHT (BEP 5). A collection's key for a
snapshot is the first 20 bytes of `H(collection_id ‖ snapshot_id)`; the
lineage key is the first 20 bytes of `H(lineage_id ‖ snapshot_id)`; an
encoder's key is the first 20 bytes of `H` of its weights digest, under
which any peer holding those weights announces, whatever collections it
holds (04 §4.3); an engine's is the first 20 bytes of `H` of its
`image` digest, under which any peer holding that image announces; a
sharer announces its peer-message port under both for every snapshot it
serves (04 §4.2). What a searcher finds there is an address that speaks
§9.9. The swarm key is the first 20 bytes of
`H(collection_id ‖ snapshot_id ‖ "swarm")`, under which a sharer announces
its swarm's port for every snapshot it serves; what is found there is
where the snapshot's member torrents are served. No member torrent is
announced by its own infohash (amended 2026-10-19, 04 §4.2).

**Worked example.** PubMed, snapshot `2026-08`, member
`records-year=1975-1979`: seven files `records/year=1975-1979/00001.jsonl.zst`
… `00007.jsonl.zst`, each a torrent whose info dictionary is
`{"file tree": {"records": {"year=1975-1979": {"00001.jsonl.zst": {"":
{"length": 10485760, "pieces root": <32 bytes 0be4…>}}}}}, "meta
version": 2, "name": "records-year=1975-1979", "piece length":
16777216}`; the DHT key under which the collection's sharers are found
is the first 20 bytes of `SHA-256(["sha256:9d3e…41ab","2026-08"])`.

## 9.17 The acquisition spec and plugin types

**The spec, in two halves** (06 §6.2). The identifying half is
serialised into the Codex's `origin.spec` in canonical JSON; the local
half never leaves the plugin and the peer.

| field | type | in the Codex | meaning |
|---|---|---|---|
| `source_id` | string | yes | the plugin |
| `transport` | `"https"` · `"rsync"` · `"ftp"` · `"hf_hub"` · `"torrent"` | yes | |
| `url` | string | yes | the origin's own base — never a mirror |
| `layout` | `"one-dir-per-doc"` · `"container-files"` · `"single-file"` | yes | |
| `listing` | `"directory"` · `"static"` · `"snapshot-index"` | yes | how the complete listing is enumerated: the transport's directory listing, a declared file list, or the origin's index of dated dumps |
| `files` | list of `{rel_path, size or null, checksum or null}` or null | yes | the declared list when `listing` is `"static"`; for a dated-dump origin the FIRST run the collection was built from. *Amended 2026-11-17* (operator: B): the collection follows its origin's later runs and keeps its identity, and each snapshot names its own run (`origin_run`, §9.4), never the Codex |
| `filters` | list of strings | yes | the base include patterns |
| `checksums` | `{kind: "sidecar" · "manifest" · "none", suffix, algo}` | yes | |
| `delta` | `{mode: "updatefiles-dir" · "dated-dumps" · "full-resync" · "zip-directory" · "git-commits", subdir: string or null}` | yes | `git-commits` (*amended 2026-11-29*, 06 §6.8): a run is a commit of the repository `url` names; `filters` is exactly one entry, the ref the collection follows (`refs/heads/main`); `files` is the first run, `[{rel_path: <40-hex commit>, size: null, checksum: null}]`, with `layout` `"single-file"` and `listing` `"snapshot-index"`; the commit and its whole history are fetched as git's own objects over git's smart HTTP protocol into a bare repository (*amended 2026-11-29*, operator: "1A", replacing the forge's tarball), every object verified by its own id. `subdir` is null — `zip-directory` (*amended 2026-10-12*, docs/notes/normattiva-multivigenza-review.md §3.10): a zip the origin rebuilds in place is brought up to date by its own central directory — read by Range, compared member by member on CRC-32 and size — and one Range request per changed member; the local copy is rebuilt from the members it holds and the ones fetched, raw bytes copied, never recompressed. The members decompress to the origin's bytes, which is what `origin_hash` covers; the file itself is not byte-identical to the origin's, which no checksum declares. An origin that will not serve ranges, a member that does not check out, or a delta that would move more than half the file falls back to the whole fetch — `updatefiles-dir` (*amended 2026-11-07*, docs/notes/pubmed-updatefiles.md): the origin publishes its update files in the directory `subdir` names, a relative reference resolved against `url` by RFC 3986 §5.2 (`ftp.ncbi.nlm.nih.gov/pubmed/baseline` and `updatefiles` name `…/pubmed/updatefiles`). Every pass lists it whole with the base; its files land under `<subdir>/` in the corpus, so a record parsed from one has `origin` `<subdir>/<file>#<member>`, and a verifier resolves an origin under `<subdir>/` against that directory and every other against `url`. The origin's numbering orders the files: one is applied only after its predecessor and its own checksum, and a later file's document supersedes an earlier one's |
| `endpoints` (mirrors) | | no | additional endpoints, regions, connection limits |
| `etiquette` | | no | `{max_conns, bandwidth_cap_bps, windows}` |
| `profiles`, `profile_mode`, `profile_labels`, `estimated_bytes` | | no | named selections of slices and their sizes |
| `all_profile` | string or null | no | the profile `slices = "all"` spells (07 §7.8) where it is not the one whose filter includes everything — a spec that lists files beyond a collection's whole names it (*amended 2026-10-13*: Normattiva's `full` is the 23 pre-packaged collections; `archive` adds the yearly exports for another collection) |
| `slice_profiles` | map of slice name to profile | no | the slices the origin delivers whole, each with the profile that fetches it — `lang=it` → `it` for Wikipedia's dumps; a slice under one (`lang=it/pages=3M`) is fetched as it, and an origin whose every file may hold any slice declares none (*amended 2026-10-25*: `records fetch --slice`, 07 §7.3) |
| `probe_file` | | no | the mirror structure probe |
| `extras` | | no | formats the origin offers that Louise does not exchange |
| `terms_text_path`, `ssh_key_path`, `auth_token_path` | paths | no | never in any shared object |

**Files the origin builds on request** (*amended 2026-10-13*,
docs/notes/normattiva-full-corpus.md §2–4). A declared file whose
request is not a URL but a job: its `remote` (local half, never in the
Codex) is `export:<partition>` — canonical JSON naming what the origin is
asked to build, `{"year": 1990, "form": "O"}` for Normattiva's asynchronous
export of a year of acts in one form — and its `rel_path` is where the
zip lands, `akn/E/<form>/<year>.zip`. The platform starts the job,
confirms it, polls its status and downloads the zip it names
(app/acquire/export_job.py); the file is listed without size or date, like
a rebuilt zip, and every pass asks the origin's UPDATE FEED, read since
the copy's own mtime, whether an act of the partition moved — the copy is
adopted when none did, re-exported when one did, left standing when the
feed cannot be read. The `files` entry in the Codex is the same
`{rel_path, size or null, checksum or null}` as any other.

**The deposit plugin's spec.** A deposit collection (02 §2.9) has no
acquisition spec: its origin is the client. Its `origin.spec` is exactly
`{"nonce":"<32 lowercase hex digits>","source_id":"deposit"}` — 128
random bits chosen at `create` — and none of the fields above. The
nonce is what gives two deposit collections created from the same
defaults two identities.

**Plugin types** (06 §6.1).

`DocRef`

| field | type | required | meaning |
|---|---|---|---|
| `source_id` | string | yes | |
| `native_id` | string | yes | |
| `locator` | string | yes | the origin locator; becomes the record's `origin` |
| `extra` | object | yes | discovery-time hints, consumed and discarded; `reason` on a deletion |
| `deleted` | boolean | yes | the origin retracted the document |
| `mtime`, `size` | integer or null | yes | listing facts, when known |

`RawDoc`: `{ref: DocRef, bytes: bytes, origin_hash: BLAKE2b-128}` — one
document's origin bytes and their hash. A plugin that streams a
container returns the member's bytes and the member's hash: the unit of
verification is the document, never the artefact it was shipped in
(02 §2.3, 06 §6.4).

`DiscoverState`: `{corpus_root: path, cursor: object, committed(uid) →
boolean}` — `cursor` is the plugin's own resumable state as the platform
last saved it, a JSON object stored at `state/cursor.json`; the platform
saves it only after the manifest commits.

`CanonicalDoc`: the fields of 06 §6.1, in the record's order — `uid`,
`title`, `creators`, `language`, `date`, `subjects`, `keys`, `extra`,
`sections`, `figures`, `origin_hash`; the platform adds `lang` (from
`language`),
`origin` (from the `DocRef`) and `content_hash` when it writes the
record (§9.5). It adds no layer: which layer a document falls in is
derived from the Codex's rules whenever it is needed, never stored
(02 §2.3). Its `issues` (`[{code, detail}]`, 06 §6.1, *amended
2026-10-25*) are none of these bytes: the platform records them in the
peer's state database and writes nothing of them into a record, a part
or any other object of this document.

`Edge`: `{to: str, type: str}` — what `relations()` yields, one call
per parsed document (06 §6.1). `to` is the uid the edge points at, which
this collection need not hold; `type` is the plugin's own name for the
kind of edge. The platform adds `from`, the document's own uid, and
`snapshot`, which the plugin cannot know, and writes the result as
§9.14 fixes. A plugin that does not implement `relations()` yields
nothing and the collection has no relations member.

The error contract's exceptions are `Deferred` and `Unavailable`
(06 §6.1); `protocol_version` is `2`, and `relations()` is part of it:
the protocol is fixed with this version and not amended into it. Version
1 is this protocol without `figures` on `CanonicalDoc` and without the
`Figure` type below; a plugin that yields no plates implements 2 and
returns `[]`, because the protocol is what the platform may CALL and not
what a particular source happens to carry.

`Figure`: `{hash: str, media_type: str, bytes: int, seq: int, data:
bytes}` — what `parse()` yields for each plate. `data` is the only field
that does not reach the record line: the platform writes it into the
figures container (§9.5) and keeps the other four.

**Reference source types** (06 §6.5).

| type | fields |
|---|---|
| `RefSchema` | `{source_id, tables: [RefTable…], links: [RefLink…]}` |
| `RefTable` | `{name, columns: [{name, type: "TEXT" · "INTEGER" · "REAL"}…], primary_key}` |
| `RefLink` | `{name, from_table, from_column, to_table, to_column}` — declared by the referencing table |
| `RefRecordBatch` | `{table, rows: [object…]}` — rows keyed by the table's columns |
| `Entity` | `{entity_id: "<namespace>:<id>", kind: table name, source_id, label or null}` |

**Worked example.** PubMed's `origin.spec` as the Codex carries it (*amended
2026-11-07*: the bytes of the live Codex; the example named `…/pubmed/` and
`baseline/*.xml.gz`, which no Codex holds — both forms resolve `subdir` to
the same update directory):

```
{"checksums":{"algo":"md5","kind":"sidecar","suffix":".md5"},
 "delta":{"mode":"updatefiles-dir","subdir":"updatefiles"},
 "files":null,"filters":["*.xml.gz","*.xml.gz.md5"],
 "layout":"container-files","listing":"directory","source_id":"pubmed",
 "transport":"ftp","url":"ftp.ncbi.nlm.nih.gov/pubmed/baseline"}
```

The NLM's connection etiquette, the `demo` and `full` profiles and the
path of its terms file are in the plugin and not here; two peers that
create PubMed from the same plugin write this block byte for byte.

## 9.18 Format versions and unknown fields

Every artefact in this document carries `kind` and `version`; the pair
names one schema, the one its section fixes:

| kind | version | section |
|---|---|---|
| `louise-codex` | 16 | §9.3 (16 since 2026-12-13: `space.figures`, written for a space that embeds its records' figures alone; 15 since 2026-12-11: `license.origin_only`, written for a Codex that declares origin-only content alone, 04 §4.4; 14 since 2026-12-07: `reliability`, written for a derived work's Codex that carries a scored campaign alone; 13 since 2026-11-29: `step_of`, written for a step-sister Codex alone, 02 §2.7; 12 since 2026-11-18: `annotates[].select`, written for an annotations Codex with a selected target alone; 11 since 2026-11-02: `space.document`; 10 since 2026-11-01: `space.exactness`, written for a space that requires bit-exact runs alone; 5 since 2026-10-08: a layer's `input`; 6 since 2026-10-08: a backend engine, and written for a Codex that carries one alone — every other is written at 5; 7 since 2026-10-09: `annotates`, written for an annotations Codex alone, 02 §2.10; 8 since 2026-10-18: `space.cut`, written for a space that declares the token cut alone; 9 since 2026-10-20: `slicing.container`, `annotates` as a list, the claim types `mention`, `relation`, `community` and, since 2026-11-16, `language-stage` — written for a Codex that declares one of them alone) |
| `louise-snapshot` | 2 | §9.4 |
| `louise-snapshot-sig` | 1 | §9.4 |
| record line | 3 | §9.5 (`3` adds `origin_gaps`, *amended 2026-11-28*; a Codex's `record_line` names which a collection writes, §9.3) |
| part index (`LOUISE-PACK-IDX1`) | 1 | §9.5 |
| figures container index (`LOUISE-FIGURES-1`) | 1 | §9.5 |
| `louise-index` | 1 | §9.6 |
| bundle header | 2 | §9.7 |
| `louise-attestation` | 4 | §9.8 (4 since 2026-12-07: the `reliability` check and the `declares` result) |
| `louise-digest` | 2 | §9.9 |
| `louise-event`, `louise-pull` | 1 | §9.9 |
| `louise-certifier`, `louise-pointer` | 1 | §9.11 |
| `louise-calibration` | 4 | §9.12 (3 since 2026-10-08: a pair space's member carries its set, `pairs`; 4 since 2026-12-13: a member carrying `figure_vectors`, with `figures`; every other member's body is still written at 2) |
| `louise-calibration-run` | 4 | §9.12 (4 since 2026-10-08: a backend engine's run; every other run is stated at 3) |
| `louise-ack`, `louise-trust` | 1 | §9.13, §9.2 |
| `louise-seals` | 1 | §9.15 |
| `louise-rage-settings` | 1 | §9.19 |
| VeGa tag (`\x1eVEGA/1\x1e`), receipt, receipts route | 1 | §9.12 (the version is in the tag's marker; neither the receipt nor the routes carry `kind` or `version`; *amended 2026-12-13*: the `image` form, refused by a wrapper that predates it) |
| VeGa batch (`\x1eVEGA/2\x1e`), the intake's `receipts` line | 2 | §9.12 (*amended 2026-11-16*: items are `VEGA/1` objects; their receipts are unchanged) |

Two rows above were one row each until the figures amendment, and the
split is the point: a schema pinned beside another moves only when its
OWN bytes move. `louise-snapshot` gained a `figures` list and
`louise-snapshot-sig` did not; the record line gained a `figures` key
and the part's frame layout did not. `louise-digest` left `louise-event`
and `louise-pull` the same way, when its benchmarks began naming an
engine rather than an image — the engine amendment, which moved the
Codex, the bundle header, the attestation and both calibration objects
with it. The options amendment (2026-10-03) moved only the two objects
that carry an engine WHOLE, the Codex and the peer's calibration
statement; the bundle header, the attestation, the digest and the
space author's calibration member carry an `engine_id` and kept their
versions. The input-forms amendment (2026-10-08) moved the Codex, for a
layer's `input`, and the space author's calibration member of a pair
space alone, which carries the pairs its vectors were produced over: its
body is written at 3, every other at 2, so no text space's member or
signature moved, and the peer's statement kept its version — its
`space_id` already says which form was measured. The VeGa amendment
(2026-10-08) added no key: a backend engine has the keys every engine
has, and is told by its bytes (`${BACKEND}` in its program, a tree
digest in `image`). It moved the two objects that carry an engine
WHOLE, the Codex and the peer's calibration statement, because a reader
of the old version would take a tree digest for an image and guess, and
writes the new version for an object carrying a backend engine alone:
every Codex, statement, `engine_id` and run already written or stated —
an argv engine's, one stated before VeGa — keeps its bytes, and nothing is
gated again for it. The bundle header, the attestation, the digest and
the space author's calibration member carry an `engine_id` and kept
their versions. `protocol_version` (§9.3, §9.17)
is 2 and is not in this table: it versions the plugin contract, which
is a boundary inside one platform rather than a byte on the wire.

**Unknown versions.** A reader that meets a `version` it does not
implement refuses the object — exit 2 for a command, a dropped message
for a peer — and says which version it found; it never guesses, never
reads the fields it recognises and skips the rest. A Codex's `version`
is part of its bytes and therefore of its identity: a new Codex version
is written only by a new Codex.

**Unknown fields.** In a hashed or signed object an unknown key is
refused, both on write and on read: a field a later version adds — an
expiry, a revocation — must not be strippable by a peer running the old
version while the old signature still verifies. The opaque blocks of
§9.1 are the exception: their keys belong to the plugin or the verifier,
are hashed as given, and are never interpreted by a reader that does
not know them.

**Changing a format.** A change to any schema here is a new `version`,
never a silent extension. The platform image that introduces version
`n+1` reads version `n` for at least one release, writes `n+1`, and
`hold collection show` names the version of each artefact it holds. The
canonical form of §9.1, the two hash functions and the signature scheme
of §9.2 are not versioned by a field: they are what every version is
written in, and changing them is a new protocol, not a new version.

## 9.19 Recommended RAGE settings

*(Added 2026-11-01, operator: "A recommended, non binding, setting shall be
part of a collection"; choice B — a separate signed file in the SHARD, one
entry per card type, updatable without touching the collection.)*

How fast a collection embeds on a card depends on settings that are not
the space's: how RAGE, the RAG Engine (01; docs/notes/rage.md), drives
the encoder — texts a request (`batch`) and requests in flight
(`concurrency`). They are RAGE's settings, never the encoder's *engine*
(§9.3), which is the Codex's and inside `collection_id`. They change no vector beyond the space's tolerance — the
gate measures them before a batched answer is written (03 §3.3) — so they
are never inside `collection_id` or `space_id`. What one peer measured on
a card is what the next peer with the same card wants to start from, so it
travels with the collection, signed by whoever measured it.

**The file.** `rage-settings/<key hex>.json` at the SHARD's root, where
`<key hex>` is the signer's public key as 64 lowercase hexadecimal digits
(the textual form of §9.2 without `ed25519:`). One file per signer, so two
peers never write the same file and a signer re-measuring replaces only
its own entry. An envelope (§9.2) under `louise/rage-settings/v1`, whose
body is exactly:

| key | type | meaning |
|---|---|---|
| `kind` | `"louise-rage-settings"` | |
| `version` | `1` | |
| `key`, `time` | §9.2 | the signer, and when it signed |
| `collection_id`, `space_id` | ids | the collection and space the settings were measured for; a file naming others is set aside |
| `entries` | non-empty list | one per card type, ordered by `driver:vendor_id:device_id` |

and each entry is exactly:

| key | type | meaning |
|---|---|---|
| `card` | `{driver, vendor_id, device_id}` | the card TYPE: the kernel driver it binds (`xe`, `amdgpu`, `nvidia`) and its PCI vendor and device ids, four lowercase hexadecimal digits each, no `0x` |
| `engine_id` | id | the engine (§9.3) of the validated run the settings were measured under. For a reader: it selects nothing, since any engine whose run passes the gate may contribute |
| `settings` | object | one or both of `batch` (1–1024) and `concurrency` (1–64), whole numbers |
| `measured` | object | `time` (required), and any of `busy` (the card's compute engine busy share, a decimal string), `chunks_per_s` (a decimal string), `window_s` (whole seconds) |

No two entries of one file name the same card type. A file whose name is
not its body's signer, whose signature does not verify, or with any
unknown key (§9.18) is set aside, and `hold rage-settings show` says why.

**Never binding.** A node takes an entry only:

1. for a key its collection file's `[encoder]` leaves unset (07 §7.8) — a
   `batch` or `concurrency` written there is the operator's and wins;
2. for one of its own card types, as its GPU probe reports them — another
   card's numbers are not this card's;
3. this node's own entry first; else the most recently measured; ties by
   signer, so every node reading the same files takes the same entry.

What it takes enters the collection's recipe where the worker and the gate
both read it (`collections.recipe_for`), so a changed batching is measured
by the gate before one batched vector is written, exactly as an edited
file is: a recommendation a node cannot reproduce stops nothing but
itself. Without a probe, or without an entry for its card, a node runs
the file's settings and its own defaults.

**The member.** All signers' files are one member, `rage-settings`
(§9.16): not in the snapshot — so a re-measurement needs no new snapshot —
but in the digest's `members` with its `files` (§9.9), each file its own
torrent, the member root over them. A fetcher keeps a file only when it
verifies, and replaces its copy of a signer's file only with one signed
later.

