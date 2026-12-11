# The Louvre — the plugin's guidelines

*Written 2026-12-11 with parser version 1 (app/plugins/louvre). The design is
Architecture's, docs/notes/origin-only-content.md; this note is what the
plugin itself declares: what it takes, what a node may fetch of the
pictures, and why.*

## 1. What the collection holds

One record per object the Louvre's sitemap lists, `louvre:<ark>`, parsed
from the object's JSON notice kept whole as served (THE ORIGIN FORM, in
app/plugins/louvre/source.py). French only. `record_line` 3, `figures: []`
on every line: no picture is ever in a record, a SHARD, a snapshot or a
bundle.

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

## 3. The pictures a node may fetch: ADMITTED (default deny)

A picture is fetched only by `hold records fetch <c> --figures` or the
Library's grow choice, never by default. It is fetched into the node's own
state (app/rage/origin_figures.py) and handed to no one (app/rage/origin_only.py).
Of the pictures a record names (`extra.image`: each one's `urlImage`, then
its `urlThumbnail`), only these are fetched:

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
`source.ADMITTED` and `source.admitted`; changing it changes the parser
version. A credit never fetched is still named: the reader is shown it and
linked to the notice's page (`extra.url`).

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
  original, within its medium size. Both are fetched as the record names
  them, and step 4b stores a picture only if its long side is ≤ 1500 px
  (read from its header); a larger one is not admitted ("over the site's
  medium size"), so the CGU's "moyenne définition" is enforced, not assumed.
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
