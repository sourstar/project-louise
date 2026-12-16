"""tools/build_image_calibration_set.py — freeze the 32-figure calibration set
(09 §9.12, amended 2026-12-13; docs/notes/figure-embeddings.md D5).

Run once; the OUTPUT is the artefact, and this tool ships beside it so the set
is auditable: anyone holding the same illustrated epubs gets the same bytes.

    python tools/build_image_calibration_set.py pg944-images.epub … \\
        --out calibration --provenance calibration/image.sources.json

WHAT IT DRAWS. The plates of Project Gutenberg's ILLUSTRATED epubs (the form
the gutenberg collection reads its figures from, `pick_form`), listed by the
plugin's own reader (`pg_epub.figures`: every plate, the cover excluded), each
kept byte-exact as the epub carries it. From each book, its distinct plates
ordered by pixel count (width x height), ties by the bytes' SHA-256, and those
at ranks floor(k x (n - 1) / 3) for k = 0 … 3 taken: its smallest, its largest
and two between. Eight books, so thirty-two figures, in the order the books are
given and by rank within each. A figure that Pillow cannot decode (so that the
figure input rule, 09 §9.3, cannot be applied) is refused, never skipped.

WHY THOSE EIGHT BOOKS. Each brings a kind of figure the others lack, which is
the set's job: to make a systematic difference between two runs of a vision
tower show up somewhere (09 §9.12, "a set spans the encoder's whole input
range"):

    944    The Voyage of the Beagle      engravings and a map, the one plate past
                                         1,120 px (a full-size input: the resize)
    3176   The Innocents Abroad          line engravings, a tiny one (113 x 201)
    28885  Alice (Rackham)               colour plates, palette line art, ornaments
    30000  The Bird Book                 colour plates as palette PNGs, vignettes
    41140  Bible Atlas                   maps
    59715  The South American Tour       greyscale halftone photographs
    60047  Wandering in Northern China   photographs, colour and greyscale
    72830  The Island of Stone Money     photographs and a typographic glyph

WHAT IT CANNOT SEE. Gutenberg's epubs keep most plates under 800 px, so only
one figure here reaches the 1,120-px input; the Met's and the Louvre's figures
are routinely larger. One full-size probe is what the text set has for a full
window at a small `ctx` (09 §9.12): it reaches the regime, it does not crowd
it. Written down here rather than discovered later.

Corpus-independent as §9.12 means it: the set does not depend on the
collection calibrated, and a peer holding no corpus can still prove its run.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.hold import calibration as cal              # noqa: E402
from app.plugins.gutenberg import pg_epub              # noqa: E402

#: figures drawn per book
PER_BOOK = 4
BOOKS = 8

_BOOK_ID = re.compile(r"pg(\d+)-images\.epub$")


def book_id(path: Path) -> int:
    m = _BOOK_ID.search(path.name)
    if m is None:
        raise SystemExit(f"{path}: an illustrated epub is named pg<id>-images.epub")
    return int(m.group(1))


def plates(path: Path) -> list[dict]:
    """The book's distinct plates, each with its bytes and pixel size."""
    from PIL import Image
    out: dict[str, dict] = {}
    with zipfile.ZipFile(path) as z:
        for f in pg_epub.figures(path):
            if f.sha256 in out:
                continue
            raw = z.read(f.href)
            try:
                with Image.open(io.BytesIO(raw)) as im:
                    im.load()
                    width, height, mode = im.width, im.height, im.mode
            except Exception as e:  # noqa: BLE001 — a figure the rule cannot read is refused
                raise SystemExit(f"{path.name}: {f.href} does not decode ({e}); the set "
                                 f"refuses it rather than skip it")
            out[f.sha256] = {"raw": raw, "href": f.href, "media_type": f.media_type,
                             "sha256": hashlib.sha256(raw).hexdigest(),
                             "width": width, "height": height, "mode": mode}
    return list(out.values())


def draw(book: list[dict], n: int = PER_BOOK) -> list[dict]:
    """Ranks floor(k x (len - 1) / (n - 1)) of the book's plates by pixel
    count, ties by SHA-256: the smallest, the largest and spaced between."""
    if len(book) < n:
        raise SystemExit(f"a book gives {n} figures; this one has {len(book)}")
    order = sorted(book, key=lambda p: (p["width"] * p["height"], p["sha256"]))
    last = len(order) - 1
    return [order[(k * last) // (n - 1)] for k in range(n)]


def build(epubs: list[Path]) -> tuple[list[tuple[str, bytes]], list[dict]]:
    if len(epubs) != BOOKS:
        raise SystemExit(f"the set is {BOOKS} books of {PER_BOOK} figures; got {len(epubs)} books")
    chosen, provenance = [], []
    for path in epubs:
        bid = book_id(path)
        for rank, p in enumerate(draw(plates(path))):
            name = cal.image_name(p["raw"], p["media_type"])
            chosen.append((name, p["raw"]))
            provenance.append({"book": bid, "href": p["href"], "rank": rank, "image": name,
                               "bytes": len(p["raw"]), "width": p["width"],
                               "height": p["height"], "mode": p["mode"]})
    cal.check_images([n for n, _ in chosen])
    return chosen, provenance


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("epubs", type=Path, nargs="+", help="the eight illustrated epubs, in set order")
    ap.add_argument("--out", type=Path, default=Path("calibration"),
                    help="the directory that receives image.jsonl and image/")
    ap.add_argument("--provenance", type=Path, default=None)
    args = ap.parse_args(argv)
    chosen, provenance = build(args.epubs)
    (args.out / cal.IMAGE).mkdir(parents=True, exist_ok=True)
    for name, raw in chosen:
        (args.out / cal.IMAGE / name).write_bytes(raw)
    data = cal.render_images([n for n, _ in chosen])
    (args.out / f"{cal.IMAGE}.jsonl").write_bytes(data)
    if args.provenance is not None:
        args.provenance.write_text(json.dumps(provenance, indent=1) + "\n", encoding="utf-8")
    print(cal.set_id(data), f"{sum(len(r) for _, r in chosen):,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
