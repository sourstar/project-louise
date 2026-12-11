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

## 4. Open points, for Architecture and the operator

- **Sizes.** `urlImage` is `media/cache/large/…` for most pictures and
  `media/cache/original/…` for some (cl010254414). The CGU's free use
  speaks of photographs "en moyenne définition figurant sur le site". Both
  are what the site serves, so both are fetched as the record names them
  until this is decided.
- **robots.txt** bars named AI crawlers (GPTBot, ClaudeBot, anthropic-ai,
  CCBot, Amazonbot …) from `*.jpg`, `*.png` and `*.webp`, and nothing for
  `*`. Louise's fetcher sends its own User-Agent and is none of them. A
  describer reading these pictures would be a use of them by a model, so
  it is the operator's call (step 7 of the design makes its output
  `privacy: never-share`).
- **ADAGP and text and data mining.** CGU 4.1.1.1 says ADAGP forbids
  reproducing its works "et des données qui s'y rapportent, tels que le titre
  ou le nom de l'auteur, en vue de fouilles de textes et de données" meant to
  train generative systems for public diffusion. The notices are Etalab
  (4.1.2), and Louise trains nothing; this is recorded, not acted on.
- **A unit adopted after a re-create.** `held_is_current` is not set: a
  re-created collection asks the origin again for every object it holds
  (~520,000 at 1–4 a second). Adopting them would need each held notice's
  `lastmod` kept beside it; written down until a re-create is planned.
