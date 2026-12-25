# Text, images or both: the reader's choice of what a search looks in

*Opened 2026-12-25. The operator: "Build the search for text, images or both
above the quality/speed switch box." Written before the code. Follows
figure-embeddings.md D6 (the figure leg) and docs/05 §5.1.*

## 1. What exists

- **The figure leg (D6, 2026-12-13).** It is `retrieval._figure_leg`.
  - The query's vector is matched against the collection's `figures` table.
  - Each hit is the chunk that places its figure.
  - The leg is fused with the other legs by RRF. It answers the same question,
    so invariant 4 puts it through RRF.
- **It is OFF** (`FIGURE_LEG = False`), "until measured on the judged sets".
  With it off, a search is byte for byte what it was.
- **The leg takes its vector from the vector leg** (`kept["vector"]`).

## 2. The switch

The Ask page gets a three-way switch, **Text · Images · Both**. It sits directly
above the Quality · Speed switch, in the same column, and the browser remembers
it, as it remembers that one.

| choice | the legs | the result |
|---|---|---|
| **Text** (the default) | text, vector, catalogue: today's search | byte for byte what it is today |
| **Images** | the figure leg alone | the records whose pictures are nearest the question, each showing the picture that found it |
| **Both** | the four legs, fused by RRF (D6) | text hits and picture hits in one list |

- **The reranker, the cross-collection merge and the catalogue's first place
  are unchanged.**
  - Under Quality, the reranker reads a figure hit as D6 says: its record's
    title line over the placing chunk.
  - Under Images there is no catalogue leg, so the catalogue's first place does
    not apply.
- **The request carries the choice as `search_in`**: `"text"`, `"images"` or
  `"both"`, default `"text"`. It is carried on every path a search takes:
  - the page's search and its answer's search again;
  - `/api/search`;
  - `/v1/chat/completions`;
  - `/api/ask/search`, and the MCP's `louise_search`.

  `FIGURE_LEG` stays the module's default for a caller that does not say: if it
  is on, "text" reads as "both", as it does today.

### Why a reader may choose what the default does not do

Invariant 4's WEIGHTS rule (3) allows the reader's choice. The default stays
Text until the leg is measured on the judged sets, as D6 asked. Nothing is
reordered for a reader who does not touch the switch.

## 3. RULE 2: shown only where it can answer

- The switch is shown only when at least one collection the reader may search
  has a figures side (its Codex's `space.figures`). Elsewhere the page is as it
  is today.
- When Images or Both reaches collections that hold no embedded images, the
  result says so in plain words, one line per collection, in `legs_withheld`
  (leg `figure`, reason "it holds no embedded images").
  - Under Images that is the only answer such a collection gives.
  - Under Both the text legs answered, so "no embedded images" is not said:
    across fifteen collections it would be eleven lines of noise. A failure
    (the vector withheld, the table unreadable) is said under Both too.
- Under Images, when the query's vector cannot be had (the encoder is
  withheld, or did not answer), the reason is said the same way, and the
  collection gives nothing.

## 4. Defects found while designing, fixed with it

- **A collection that embeds only its images got no figure search.**
  - The leg took its vector from the vector leg, and `embeddings.search`
    returns before embedding the query when the collection holds no text
    vectors. The Met set to "Images checked, Text unchecked"
    (figures-embed-stage.md) is that case.
  - The fix: the embedding and run check that `search` already does now has
    its own function, `embeddings.query_vector`. The figure leg calls it
    itself when the vector leg kept no vector.
  - Its answer is checked exactly as before (03 §3.3: a run not yet tested
    answers nothing).
- **A pick reused a search made ahead under other settings.**
  - A suggested follow-up is searched ahead with the settings of the question
    before it (`lastSearchBody`). A reader who changes a switch before picking
    it was shown the ahead result, made under the old settings. Speed already
    had this defect; `search_in` would make it worse.
  - The fix: the ahead job keeps the settings it was searched with. A pick
    reuses it only when its own settings are the same, `query` and `history`
    aside. Otherwise it searches fresh and says why ("the search's settings
    changed since it was searched ahead").

## 5. Under Images, nothing it does not need

- Under Images the text and catalogue legs do not run, and the vector leg's
  search over the text vectors does not run either.
- The query is embedded once, and the figure leg runs in the vector leg's
  place.
- So an Images search costs one encoder call plus one ANN over the `figures`
  table.

## 6. Pros and cons

| option | pros | cons |
|---|---|---|
| status quo (leg off, no switch) | nothing new to keep consistent | the figures embedded on four collections are never searched by anyone |
| **the switch, Text by default (this note)** | the reader can search pictures today; the default search unchanged byte for byte; the leg measured later on the judged sets decides whether Both becomes the default | one more control on the Ask page (shown only where it can answer); a reader choosing Both gets an unmeasured fusion, by their choice |
| Both by default now | pictures found with no click | unmeasured: D6 forbade it until the judged sets say it does not cost text queries |

## 7. Tests

- Text is byte for byte today's search, with the leg off, for one collection
  and several.
- Images runs only the figure leg. The text, catalogue and vector searches are
  not called, and every hit carries `matched_figure`.
- Both fuses the four legs (D6's tests, now reached through `search_in`).
- A collection with no text vectors still answers Images (the defect above).
- A collection with no figures side, asked Images, says so in `legs_withheld`.
- An invalid `search_in` is refused (422 on the page and the APIs).
- The page shows the switch only where a searchable collection has a figures
  side, sends `search_in`, and remembers it.
- A pick whose settings differ from its ahead job searches fresh and says why.
  With the same settings it is reused, as before.
- Every path carries `search_in`: the answer's search again, `/api/search`,
  `/v1/chat/completions` and `/api/ask/search`.

## 8. Amended with it

- docs/05 §5.1 (the figure leg, chosen by the reader) and §5.4 (the request's
  `search_in`).
- figure-embeddings.md (the record).
