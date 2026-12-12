# The Louvre — the plugin's guidelines

*Written 2026-12-11 with parser version 1 (app/plugins/louvre); parser 3 the
same day, on the Met's template (origin-only-content.md §2). The design is
Architecture's, docs/notes/origin-only-content.md; this note is what the
plugin itself declares: what it takes, what a node may fetch of the
pictures, and why.*

## 1. What the collection holds

One record per object the Louvre's sitemap lists, `louvre:<n>`, parsed
from the object's JSON notice kept whole as served (THE ORIGIN FORM, in
app/plugins/louvre/source.py). `<n>` is the ark's nine digits as an integer
(`cl010000780` → `10000780`; parser 3, `native_id_of`): the platform reads
every native id as an integer, as the Met's objectID, and the ark itself is
the record's `extra.arkId` as served. Parser 2's ark-as-id built 0 records
from the first 713 objects (München, 2026-12-12). French only. `record_line` 3, on the Met's
template: the unit is the notice and its admitted pictures
(`objects/<ark[:-3]>/<ark>/object.json`, the pictures beside it), each held
picture a figure by sha256, each other one an `origin_gaps` entry. The
figure containers are held on this node and never published
(origin-only-content.md §4). Parser 3's first build wrote 696 records of
713 (München, 2026-12-12): the 17 objects whose pictures were all
withheld were skipped in silence, because the record writer's gap reasons
(app/pack/records.py `GAP_WHYS`) lacked 09 §9.5's `"not-admitted"`, added
to the spec on 2026-12-11. Fixed with the reason added; a record that the
format cannot write now stops the build; and the build names what it
skipped.

- **Listing:** the sitemap's 26 parts, in full every pass. Each object's
  `lastmod` decides when it is asked again; the bytes then landed decide
  whether it changed (CLAUDE.md, the content rule).
- **No bulk:** the CSV export of a search is barred by robots.txt and never
  asked.
- **Rate:** the Louvre states none. AIMD from 1 a second, never above 4; a
  403 or 429 defers and honours Retry-After (specs.py `LOUVRE_SPEC`).

## 2. The terms (TERMS.txt, one acknowledgement, class yellow)

- **The notices:** Licence Ouverte 2.0 (Etalab), CGU 4.1.2. Attribution is a
  condition: "Musée du Louvre" and the date of last update (each record's
  `extra.modified`).
- **The pictures:** the site's CGU, 4.1.1. They are free to download for
  "toute utilisation non collective dans un cadre strictement privé" and a
  closed list of museographic, scientific and educational uses. They are
  never free to redistribute, and every use shows the picture's credit and
  the notice's permalink.
- TERMS.txt is composed from both origins' bytes and reproducible from them
  (app/plugins/louvre/terms.py).

## 3. The pictures a node may hold: ADMITTED (default deny)

The unit fetches them with its notice (app/acquire/louvre.py), and no node
hands them on (app/rage/origin_only.py). Of the pictures a notice names
(`image`: each one's `urlImage`, then its `urlThumbnail`, in `position`
order — their figures' seqs), only these are fetched; every other one is
withheld in RAGE's mark and is the record's `origin_gaps` "not-admitted":

| credit, as the JSON states it | fetched | why |
|---|---|---|
| `© [year] Musée du Louvre[ / …]` | yes | the Louvre's own photograph |
| `© [year] Musée du Louvre, Dist. GrandPalaisRmn[ / …]` | yes | the Louvre's, distributed by GrandPalaisRmn |
| `© [year] GrandPalaisRmn (musée du Louvre)[ / …]` | yes | made by GrandPalaisRmn for the Louvre (CGU 4.1 excepts only those made for OTHER institutions) |
| any credit naming ADAGP | never | ADAGP's own authorisation (CGU 4.1.1.1) |
| `© … GrandPalaisRmn (<another institution>)` | never | that institution's prior agreement (CGU 4.1) |
| another museum's or a photographer's alone | never | not the Louvre's to give |
| no credit, or any other | never | unknown: default deny |

A picture is also fetched only from the Louvre's own media host
(`https://collections.louvre.fr/media/…`). The rule is
`app/acquire/louvre.py` `ADMITTED`, `admitted`, `out_of_copyright`,
`picture_names`; changing it changes the parser version. A picture never
fetched is still named in `extra.image`: the reader is told it is shown only
at the source and linked to the notice's page (`extra.url`).

## 4. Following the origin (Architecture's review of #1323)

- **The listing is from 12 Jan 2026.** All 26 sitemap parts were last
  written Mon 12 Jan 2026 (their `lastmod`s stop at 2026-01-08), measured
  2026-12-11. Objects the Louvre added since are not listed: the listing is
  the origin's own, and nothing is probed. When the Louvre writes its sitemap
  again, they come with it.
- **Every held notice asked again monthly (B1).** The `lastmod` lags the
  JSON (cl010000780: listed 2025-08-25, `modified` 2026-08-11), and the JSON
  route sends no ETag and no Last-Modified. So each notice's `mtime` is
  `ask_by` (app/acquire/louvre.py): the later of its `lastmod` and its
  30-day slot (the sitemap's `<changefreq>monthly</changefreq>`), offset by
  a hash of the ark, ~17k notices a day, ~0.2/s. The landed bytes are judged
  by their digest.
- **Adopted after a re-create (B3).** The `ask_by` each notice was fetched
  under is recorded in the corpus (`.louvre-fetched.jsonl`), and
  `held_is_current` is set: a re-created collection adopts what it holds,
  and `prepare` names revised only a notice whose `ask_by` moved.
- **The sitemap asked with its ETag (B4).** A 304 reuses a part as last
  parsed; each part is still read in full at least once a day (the ETag is
  Apache's size-and-mtime validator, so it decides only when to read again).
- **Protected works denied (B2).** A picture is admitted only where its
  credit is (§3) and the notice shows the work out of copyright: every
  `dateCreated` ends by 1850, or every creator entry states a death year by
  1925 (70 years, CPI L123-1, plus the 30 of L123-10, with margin). No dates,
  or a creator with no death year on a later work: denied (CGU 4.1.1.1–2).

## 5. Settled points (Architecture, 2026-12-11)

- **Sizes.** Measured: the `original` pictures are 539×768 to 1489×1154, the
  `large` ones 1500 px on their long side; `original` is the site's web
  original, within its medium size. Both are fetched as the notice names
  them, and the unit keeps a picture only if its long side is ≤ 1500 px
  (`MAX_SIDE`, read from its header, `vet`); a larger one's bytes are
  dropped and it is withheld ("over the site's medium size"), so the CGU's
  "moyenne définition" is enforced, not assumed. A picture whose header
  this node cannot read is withheld the same way.
- **robots.txt** bars named AI crawlers (GPTBot, ClaudeBot, anthropic-ai,
  CCBot, Amazonbot …) from `*.jpg`, `*.png` and `*.webp`. Louise's fetcher
  sends its own User-Agent and is none of them; a describer on a node
  holding the pictures is local use (origin-only-content.md §6–7).
- **ADAGP and text and data mining.** CGU 4.1.1.1 says ADAGP forbids
  reproducing its works "et des données qui s'y rapportent, tels que le titre
  ou le nom de l'auteur, en vue de fouilles de textes et de données" meant to
  train generative systems for public diffusion. Louise trains nothing, ADAGP
  pictures are never fetched, and B2 denies protected works: recorded, not
  acted on.
- **The demo, measured (2026-12-11, `tools/measure/louvre_demo_pass.py`, the
  real unit).** Of cl010000000…999, 710 notices served (287 not, 3
  deferred), 2.7 MB; 1,329 pictures and 1,326 thumbnails held, 355 MB; 52
  withheld, all as protected works; none over 1500 px; none absent. ~503 KB
  an object: ~262 GB for the ~520,000 listed, EXTRAPOLATED from the earliest
  arks (specs.py `LOUVRE_SPEC`), to be replaced by the first full pass's
  count.
