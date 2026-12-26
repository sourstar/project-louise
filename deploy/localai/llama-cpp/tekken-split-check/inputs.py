"""The inputs of check.sh: a Louise node's calibration texts, its documentation and fixtures cut at 3,000
characters, 400,000 seeded random strings over all of ASCII and 60 non-ASCII codepoints of every category,
and long runs kept below the length at which the std::regex side itself overflows. Length-prefixed UTF-8."""
from __future__ import annotations

import glob
import json
import random
import sys
from pathlib import Path


def main(louise: str, out: str) -> None:
    root = Path(louise)
    real = [json.loads(l)["text"] for l in (root / "calibration" / "text.jsonl").open(encoding="utf-8")]
    for f in sorted(glob.glob(str(root / "docs" / "**" / "*.md"), recursive=True))[:400]:
        t = Path(f).read_text(encoding="utf-8", errors="replace")
        real += [t[i:i + 3000] for i in range(0, len(t), 3000)]
    for f in sorted(glob.glob(str(root / "tests" / "fixtures" / "**" / "*.*"), recursive=True)):
        if f.endswith((".txt", ".xml", ".html", ".json", ".jsonl", ".md", ".csv")):
            try:
                t = Path(f).read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            real += [t[i:i + 3000] for i in range(0, min(len(t), 60000), 3000)]
    cps = [chr(c) for c in range(128)] + list(
        "éÉǅʰ中\u0301\u0345\u0903²٣Ⅳⅰ\u00a0\u2003\u3000\u0085\u2028€😀«—\u200b\ufffd\u00adßİıẞΣσЖжאक\u0e01한"
        "\ufe0f\ue000\u0378ǈ〇々ー・\u2060\u2029\u1680\u180e\u2007\u202f\u205f")
    weights = {" ": 30, "\n": 10, "\r": 5, "\t": 4, "/": 4, "a": 8, "A": 8, "z": 3, "Z": 3, "1": 5, ".": 5,
               "-": 4, "'": 4}
    pool = [c for c in cps for _ in range(weights.get(c, 1))]
    rnd = random.Random(20261223)
    fuzz = []
    for _ in range(400000):
        n = rnd.choice((1, 2, 3, 4, 6, 8, 12, 20, 40, 80))
        s: list[str] = []
        while len(s) < n:
            c = rnd.choice(pool)
            s += [c] * (rnd.choice((1, 1, 1, 2, 3, 7)) if rnd.random() < 0.3 else 1)
        fuzz.append("".join(s[:n]))
    for c in (" ", "\t", "\n", "\u00a0", "a", "A", "é", "É", "中", "\u0301", "1", ".", "/", "-", "😀"):
        for n in (100, 1000, 3000):
            for pre, post in (("", ""), ("x", ""), ("", "x"), (" ", "\n"), ("A", "a"), ("\n", " y")):
                fuzz.append(pre + c * n + post)
    with open(out, "wb") as f:
        for s in real + fuzz:
            b = s.encode("utf-8")
            f.write(len(b).to_bytes(4, "little") + b)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
