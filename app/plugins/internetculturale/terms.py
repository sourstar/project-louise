"""Internet Culturale's TERMS.txt, composed from the origins' own bytes and
reproducible from them (invariant 9; as app/plugins/louvre/terms.py).

TWO TEXTS, one after the other, and no word of ours:

  * the portal's "Termini d'uso" (`/it/15/termini-d-uso`): the metadata CC0
    1.0, the editorial contents and the digital objects BY-NC-SA 3.0 IT;
  * the Creative Commons BY-NC-SA 3.0 Italia legal code, which the operator
    put the collection under (2026-12-26), as Creative Commons publishes it.

Both are published only as HTML, so each text is taken from its page's bytes
by `text_of`: the element that holds it, markup removed, entities decoded, one
paragraph a block, a list's letters kept, a link followed by its address (the portal names its
licences only by their links). Each page answered the same bytes to two
requests on 2026-12-26; tests/fixtures/internetculturale/ holds those copies
(sha256 837a19ca…54ab and 2f7a00b5…847a). tests/acquire/test_oai_pmh.py holds
TERMS.txt to `compose`.
"""
from __future__ import annotations

from html.parser import HTMLParser

TERMS_URL = "https://www.internetculturale.it/it/15/termini-d-uso"
LICENCE_URL = "https://creativecommons.org/licenses/by-nc-sa/3.0/it/legalcode"
_BLOCKS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "br", "div", "section", "ul", "ol",
           "blockquote"}


class _Text(HTMLParser):
    """The text inside the first <div> whose attribute `name` holds `value`."""

    def __init__(self, name: str, value: str) -> None:
        super().__init__(convert_charrefs=True)
        self.name, self.value = name, value
        self.depth = 0          # <div>s open since the wanted one, itself counted
        self.done = False
        self.skip = 0           # inside <script>/<style>
        self.href = ""
        self.lists: list[tuple[str, int]] = []      # each open list: its `type`, its items so far
        self.blocks: list[str] = []
        self.cur: list[str] = []
        self.marker = ""        # the item being read, before it has any text

    def _flush(self) -> None:
        text = " ".join("".join(self.cur).replace("\xa0", " ").split())
        if text and text == self.marker:
            return                      # the item's text is in a block of its own: they go together
        if text:
            self.blocks.append(text)
        self.cur, self.marker = [], ""

    def _item(self) -> str:
        """An item's mark, as a browser shows it: the licence refers to its own
        clauses by their letters ("punti 4.a, 4.b")."""
        if not self.lists:
            return "-"
        kind, n = self.lists[-1]
        self.lists[-1] = (kind, n + 1)
        if kind == "a":
            return f"{chr(ord('a') + n)}."
        if kind == "i":
            return f"{('i', 'ii', 'iii', 'iv', 'v', 'vi', 'vii', 'viii', 'ix', 'x')[n]}."
        return "-" if kind == "ul" else f"{n + 1}."

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if not self.depth:
            if tag == "div" and not self.done and self.value in (a.get(self.name) or "").split():
                self.depth = 1
            return
        if tag == "div":
            self.depth += 1
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in _BLOCKS:
            self._flush()
            if tag in ("ul", "ol"):
                self.lists.append(("ul" if tag == "ul" else a.get("type") or "1", 0))
            elif tag == "li":
                self.marker = self._item()
                self.cur.append(self.marker + " ")
        elif tag == "a":
            self.href = a.get("href") or ""

    def handle_endtag(self, tag: str) -> None:
        if not self.depth:
            return
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag == "a":
            if self.href.startswith("http") and self.href not in "".join(self.cur):
                self.cur.append(f" <{self.href}>")
            self.href = ""
        elif tag in _BLOCKS:
            self._flush()
            if tag in ("ul", "ol") and self.lists:
                self.lists.pop()
        if tag == "div":
            self.depth -= 1
            self.done = not self.depth

    def handle_data(self, data: str) -> None:
        if self.depth and not self.skip:
            self.cur.append(data)


def text_of(page: bytes, name: str, value: str) -> str:
    """The text of the page's element, a pure function of its bytes: one block
    a paragraph, blank lines between, LF, a final newline."""
    p = _Text(name, value)
    p.feed(page.decode("utf-8"))
    p.close()
    if not p.blocks:
        raise ValueError(f"the page holds no text under {name}={value!r}")
    return "\n\n".join(p.blocks) + "\n"


def compose(terms_page: bytes, licence_page: bytes) -> bytes:
    """TERMS.txt: the portal's terms, then the licence's legal code."""
    return (text_of(terms_page, "class", "page-content") + "\n"
            + text_of(licence_page, "id", "legal-code-body")).encode("utf-8")
