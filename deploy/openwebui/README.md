# Louise in Open WebUI

Three ways, from the least to the most like the Ask tab. `/connect` on
the node shows the first two filled in for the person reading it.

1. **As models.** Admin Settings → Connections → OpenAI API → `+`. URL
   `<louise>/v1`, API key: a Louise key. `louise` searches everything,
   and `louise/<collection>` searches one collection. `louise-chat` is a
   plain chat with the node's chat model, no search: the large model in
   query mode, the small one in embed mode, whichever is current, loaded by
   Louise. Its temperature is the one set in Open WebUI, else the model's
   own. Function calling works in both of Open WebUI's modes, Default and
   Native (the model calls Open WebUI's tools itself; streamed).
   **Thinking** (operator, 2026-12-06): `louise-chat` thinks at the level
   its model's card recommends for common tasks, Qwen4-35B-A3B's `high`,
   with the card's thinking sampling for every value Open WebUI does not
   send; the reasoning shows folded above the answer. Open WebUI's
   **Reasoning Effort** (the model's Advanced Params, or a chat's Controls)
   sets another: `xhigh`, `high`, `low` or `off` (`medium` is taken as
   `high`, `minimal` as `low`, `none` as `off`); any other word is refused
   with the levels named. A model no card is stated for answers as its file
   says. Louise's own answers never think.
   **Speech** (Admin Settings → Audio; operator, 2026-12-05): STT and TTS
   engine OpenAI, URL `<louise>/v1`, the same Louise key, model and voice
   left BLANK, so Louise uses the node's STT and TTS models and picks the
   voice: the key's account's own (Ask › Settings › voice, chosen as that
   account; one voice for every language), else the synthetic voice of each
   sentence's language, among the voices its Users tab allows. A user
   account's choice reaches Open WebUI since 2026-12-06 ("I want to use
   Philippe voice in openwebui"); before, only an admin's did. Louise's VAD
   trims only a 16-bit 16 kHz mono WAV (the Ask page's form); Open WebUI
   sends MP3, which goes to the STT model whole (operator's choice "C": no
   decoder added; miniaudio, ~1 MB, would read MP3/FLAC/Ogg if wanted).
   **Web pages** (operator, 2026-12-05, "A"): Open WebUI's `fetch_url` tool cuts each page at
   100,000 characters (`web.fetch.max_content_length`, env `WEB_FETCH_MAX_CONTENT_LENGTH`; stored in
   Open WebUI's database, which wins over the env), about 25–33k tokens, so three pages and the
   conversation fit the chat models' 131,072-token context (#1235). A page that reads 18,760 tokens no
   longer fills a 16,384 context: both limits went up together.
2. **As a tool (MCP).** Admin Settings → External Tools → `+`. Type MCP
   (Streamable HTTP), URL `<louise>/api/ask/mcp`, Bearer with a Louise
   key. The chat's own model decides when to search.
3. **As a pipe** (`louise_pipe.py`, this folder). This is the closest to
   the Ask tab.
   - Admin Panel → Functions → `+`. Paste the file, save, and enable it.
   - Its Valves (gear icon):
     - `LOUISE_URL` is where Open WebUI reaches Louise.
     - `PUBLIC_URL` is where a browser does, for the source links.
     - `LOUISE_TOKEN` is the key from `louise user add openwebui`.
   - The model menu then shows "Louise: all collections" and one model
     per collection.
   - In a chat, Controls → Valves lets each person set:
     - `COLLECTIONS`: several, comma-separated;
     - `ANNOTATIONS`: `all`, `none` or names;
     - `ANSWER_IN`, `RESULTS` and `ALL_LANGUAGES`;
     - their own `TOKEN`;
     - `PAPER`: `a4` or `letter`, for the answer's PDF.
   - Each answer's sources are numbered as its `[n]`. They carry the
     passage, the work's other editions and the claims beside it, and
     each links to Louise's reader. The reader needs the person logged in
     to Louise in that browser.
   - The last source is the answer's PDF: the question, the answer and
     every source with its link, as the Ask tab's "save pdf" gives it.
     Louise keeps it 24 hours; re-import the pipe (version 2) to get it.

One search per question: the pipe asks `/v1/chat/completions` with
`sources: true`, and Louise returns the hits with the answer.

Set a **Task Model** in Open WebUI (Admin Settings → Interface).
Otherwise `louise-chat` thinks over every title and tag, and the pipe answers Open WebUI's title, tag and follow-up
requests itself, cheaply, without searching: the title is the
question's first 60 characters, and there are no tags or follow-ups.

Not carried over from the Ask tab:
- translating the hits;
- the pictures inline;
- facet filters.
