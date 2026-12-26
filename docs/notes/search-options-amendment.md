# The search options and `history` — DRAFT of the 05 amendment, for the operator's review

*The operator, 2026-12-25: "Add the options, rename one history"; 2026-12-26:
"yes, draft the docs/05 amendment". It follows the 07 §7.4 amendment
([public-api-amendment.md](public-api-amendment.md)): the Ask page becomes a
client of the API, so the API must do all the page does.*

NOTHING IS APPLIED to docs/05 or 07 until the operator has answered §1.

## 0. What changes

1. Every search option of the Ask page is in the API, the MCP tool and the
   command line.
2. `history` means one thing: the conversation before the question. The EU
   act's past gets another name.
3. The API's answer carries what the page shows and the API lacks (§2.4).
4. One function answers every client. Today the page and the API run two, and
   they have drifted.

**Found and fixed while drafting (a defect, not a decision):** the API, MCP and
`ask search` dropped `moved_by`, `relevance`, `merged_by` and `merge_withheld`,
so a result moved by a weight did not say so. 05 §5.2, §5.6 and invariant 4 (2)
already require them (app/ask/results.py, tests/ask/test_results.py).

## 1. The operator's decisions

### A. The new name of the EU act's `history`

The switch that fetches the past versions of an EU act the question cites. The
name goes in the API, the MCP tool, the command line and the answer.

| Choice | Pros | Cons |
|---|---|---|
| **A1. `past_versions`** (`--past-versions`) | Says what is fetched; fits any law collection later | Longer |
| A2. `versions` | Short | Could be read as Louise's versions, or as a list to give |
| A3. `act_history` | Close to today's word | Still "history", the word being cleared |

**Recommended: A1.** With no answer, A1 stays in the draft.

### B. One list, or one list per space

05 §5.1 says that collections in different embedding spaces give separate lists.
The API does that. The Ask page shows ONE list, in the order §5.6's merge gives,
and the answer's [n] counts along it. The API does not give that order.

| Choice | Pros | Cons |
|---|---|---|
| **B1. The API keeps its lists and each result also says its `place` in the one order** | The new page shows what today's shows; [n] stays right; no client breaks | Two numbers on a result (`rank`, `place`) to explain |
| B2. The new page shows one list per space | §5.1 to the letter; no new field | The page changes for the reader, who must know what a space is; [n] jumps between lists |
| B3. The API gives one list | Simplest answer | Breaks every client that reads `lists`; reverses §5.1 |

**Recommended: B1.** With no answer, B1 stays in the draft.

## 2. The text for 05

### 2.1 §5.4, the declaration of `louise_search`

> ```
> louise_search(query, collections?, annotations?, space?, filters?, limit?,
>               rerank_depth?, as_of?, freshness?, past_versions?, history?,
>               translate?, all_languages?, kind?, speed?, quick?, mode?, show_in?)
> ```
>
> and in what it returns, `history: {…}` becomes `past_versions: {…}`, the same
> object, with the fields of §2.4 beside it.

### 2.2 §5.4, after the paragraph on `rerank_depth`

> **Every option of the Ask page is an option of the search** (*amended
> 2026-12-26*, operator: "Add the options, rename one history"). The Ask page, the
> HTTP routes, `louise_search` and `ask search` take the same options, with the
> same defaults, and one function answers them all:
>
> | option | values | what it does |
> |---|---|---|
> | `speed` | false by default | the reader's Speed (§5.6): no reading of older language with its period's help; a stand-in reranker where the node names one |
> | `quick` | false by default | the text leg searches the question's language and English only |
> | `mode` | `hybrid` (default), `fts`, `dense`, `catalog` | one leg alone, or all |
> | `show_in` | an ISO code; none by default | a work's one hit is shown in that language where an edition in it was found (§5.3) |
> | `history` | `[{role, content}]`, oldest first, at most 12; none by default | the conversation before the question: a follow-up is rewritten to stand alone before it is searched (07 §7.4), and `searched_as` says how |
> | `past_versions` | false by default | an EU act's past versions, fetched on request (§5.3) |
>
> The Ask page's one Quality/Speed switch sets `speed` and `quick` together, and
> the page always sends `translate: true`; the default stays false, so what a
> script measured before stays comparable. `ask search` has no conversation and
> takes no `history`. Louise's own chat model is still offered only what it can
> know: none of these.
>
> **`history` was the EU act's switch until this amendment.** A `history` that is
> true or false is refused, and the refusal names `past_versions`: 422 over HTTP,
> an error from the MCP tool, which must check it, since it checks no type today.
> The command line's `--history` is an unknown option. The old meaning is never
> guessed.

### 2.3 §5.3, "History on request"

> `history: true` on `louise_search`, `--history` on `ask search` → `past_versions:
> true` and `--past-versions`; "The answer's `history` says what was asked" → "The
> answer's `past_versions` says what was asked". The question's own words still ask
> for it, on every interface.

The slice `history/lang=<l>` of a legal collection keeps its name: it is a path in
published snapshots, not an option.

### 2.4 §5.3, what a result and an answer gain

> Beside each result (*amended 2026-12-26*), ABSENT where there is nothing to say:
>
> | field | value |
> |---|---|
> | `place` | the result's place in the one order across spaces (§5.6's merge), from 1: what the Ask page shows and an answer's [n] counts along. `rank` stays its place in its own list |
> | `collection` | the local name of the collection it is from, which the reader's address needs |
> | `chapter` | the chapter the chunk is in |
> | `genre` | its source's genre (§5.4, *amended 2026-12-16*) |
> | `origin_url` | on every result, not a red-class one's alone: the page at the source |
> | `plates` | each picture the text mentions: the plate, or the link to the page that shows it |
> | `moved_by`, `relevance` | what moved it, and by how much (§5.2, §5.6) |
>
> Beside the lists:
>
> | field | value |
> |---|---|
> | `search_id` | names this search for 10 minutes: an answer asked with it is written from these results, not from a second search (07 §7.4) |
> | `searched_as`, `condense` | the question as searched, where a conversation changed it, and how |
> | `language` | the languages searched, and whether the question's translation was unavailable, so that a narrower search is never silent |
> | `catalog` | the titles the catalogue leg matched |
> | `reranked`, `merged_by`, `merge_withheld` | per collection, whether it was reranked; how the lists were merged, and why not by relevance (§5.6) |

### 2.5 §5.1, at the end of "One ranked list per space"

> The lists stay separate. Where a search covers several spaces, each result also
> carries its `place` in the order §5.6's merge gives across them (*amended
> 2026-12-26*): a page that shows one list shows that one, and says by `merged_by`
> how it was made.

## 3. The text for 07

| where | change |
|---|---|
| §7.3, `ask search` | `[--history]` → `[--past-versions]`; added: `[--annotations …] [--speed] [--quick] [--mode hybrid\|fts\|dense\|catalog] [--show-in LANG]`; `--all-languages` takes `main`, `extended` or `all` (alone: `all`), as the API does |
| §7.4, "A follow-up is searched standing alone" | `history` of `/api/ask/search` too, and of the relay's `search` |
| §7.4, the relay | its `search` is the body of `/api/ask/search`; its `result` event is that route's answer |

`/api/search` stays as it is, for the clients that call it.

## 4. After the yes

1. §2 and §3 go into 05 and 07, dated, and this note says so.
2. The code: one function for the page and the API, then the options, the rename
   and the fields, each with its test. A test holds the four interfaces to one
   list of options.
3. The same questions are asked of the page's search before and after: the same
   results in the same order, or the switch does not happen.
