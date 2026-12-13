"""The Louvre's TERMS.txt, composed from the origins' own bytes and
reproducible from them (invariant 9: the terms text byte-exact; 04 §4.4: one
acknowledgement covers every text the collection's content is under).

The collection is under TWO texts:

  * the Licence Ouverte 2.0 (Etalab), which the CGU names for the notices
    (4.1.2, its link the Etalab PDF of v2.0): its French text as Etalab
    publishes it, byte for byte — the very file app/plugins/legi/TERMS.txt
    holds (`LO.md` of github.com/etalab/licence-ouverte, sha256
    a1deb9d7…5995);
  * the CGU of collections.louvre.fr (`/page/cgu`), which govern the
    pictures (4.1.1) and the site: published only as an HTML page, so its
    TEXT is taken from the page's bytes by `cgu_text` — the `<main>`
    element, its markup removed and its entities decoded, one paragraph a
    block — and the page's own sha256 is stated, so anyone can fetch the
    page, check the hash and get the same text. The page answered the same
    bytes to two requests (2026-12-11); tests/fixtures/louvre/cgu.html is
    that copy.

`compose(etalab, cgu_html)` is the whole file; tests/test_louvre_plugin.py
holds TERMS.txt to it.
"""
from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser

CGU_URL = "https://collections.louvre.fr/page/cgu"
ETALAB_SOURCE = "LO.md of github.com/etalab/licence-ouverte at 48b983e6 (as app/plugins/legi/TERMS.txt)"
_BLOCKS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "br", "div", "section", "ul", "ol"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0          # inside <main>
        self.skip = 0           # inside <script>/<style>
        self.blocks: list[str] = []
        self.cur: list[str] = []

    def _flush(self) -> None:
        text = " ".join("".join(self.cur).replace("\xa0", " ").split())
        if text:
            self.blocks.append(text)
        self.cur = []

    def handle_starttag(self, tag, attrs):
        if tag == "main":
            self.depth += 1
        elif tag in ("script", "style"):
            self.skip += 1
        elif self.depth and tag in _BLOCKS:
            self._flush()
            if tag == "li":
                self.cur.append("- ")

    def handle_endtag(self, tag):
        if tag == "main":
            self._flush()
            self.depth = max(0, self.depth - 1)
        elif tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif self.depth and tag in _BLOCKS:
            self._flush()

    def handle_data(self, data):
        if self.depth and not self.skip:
            self.cur.append(data)


def cgu_text(page: bytes) -> str:
    """The CGU's text from its page's bytes: one block a paragraph, blank
    lines between, LF, a final newline. A pure function of the bytes."""
    p = _Text()
    p.feed(page.decode("utf-8"))
    p.close()
    if not p.blocks:
        raise ValueError("the CGU page holds no <main> text")
    return "\n\n".join(p.blocks) + "\n"


def compose(etalab: bytes, cgu_page: bytes) -> bytes:
    """TERMS.txt: a short prologue saying what follows and where from, the
    Licence Ouverte 2.0 byte for byte, then the CGU's text."""
    page_sha = hashlib.sha256(cgu_page).hexdigest()
    m = re.search(r"Date de dernière mise à jour des CGU[^:]*:\s*([^.<]+)", cgu_text(cgu_page))
    updated = m.group(1).strip() if m else "not stated"
    prologue = (
        "The Louvre's collections database (https://collections.louvre.fr), published by the\n"
        "établissement public du musée du Louvre, is under two texts, both below.\n"
        "\n"
        "1. THE NOTICES (the records) are public information under the Licence Ouverte 2.0\n"
        "   (Etalab), as article 4.1.2 of the site's CGU states; reuse requires naming the\n"
        "   Musée du Louvre as their source and the date of their last update. Its French\n"
        f"   text follows byte for byte: {ETALAB_SOURCE}.\n"
        "\n"
        "2. THE PICTURES and the site are under the site's CGU (article 4.1.1 for the\n"
        "   photographs). They are ORIGIN-ONLY in this collection (04 §4.4): each node fetches\n"
        "   the ones it may for itself and none hands them on. The CGU are published only as\n"
        f"   an HTML page, {CGU_URL}; its text follows, taken from the page's\n"
        f"   bytes (sha256 {page_sha}, CGU last updated {updated})\n"
        "   by app/plugins/louvre/terms.py `cgu_text`.\n"
        "\n"
        "==== 1. LICENCE OUVERTE 2.0 (Etalab) ====\n"
        "\n")
    return (prologue.encode("utf-8") + etalab.rstrip(b"\n") + b"\n\n"
            + "==== 2. CONDITIONS GÉNÉRALES D'UTILISATION, collections.louvre.fr ====\n\n".encode("utf-8")
            + cgu_text(cgu_page).encode("utf-8"))
