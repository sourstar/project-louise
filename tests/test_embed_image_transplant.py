"""tools/measure/embed_image_transplant.py: 3.5's image encoder on the live
text model against 3.5 whole, through two llama-servers."""
from __future__ import annotations

import base64
import json
import math
import struct

from tools.measure import embed_image_transplant as eit

ROWS = [{"id": f"r{i}", "image": f"img{i}.png", "caption": f"caption {i}", "lang": "en"} for i in range(4)]
URLS = [f"data:image/png;base64,{i}" for i in range(4)]


def _vec(seed: str, scale: float = 1.0) -> list[float]:
    h = sum(ord(c) * (k + 1) for k, c in enumerate(seed))
    return [math.sin(h * (j + 1)) * scale for j in range(16)]


def backend(nudge: float = 0.0, drift: tuple[str, str] | None = None):
    """A fake pair of servers: the image's vector and its caption-query's
    agree; server B moves every image-bearing input by `nudge`; `drift` =
    (server, text of the content) answers differently the second time."""
    count: dict[tuple[str, str], int] = {}
    sent: list[tuple[str, list]] = []

    def post(server, content):
        sent.append((server, content))
        key = json.dumps(content, sort_keys=True)
        count[(server, key)] = count.get((server, key), 0) + 1
        image = next((c["image_url"]["url"] for c in content if c["type"] == "image_url"), None)
        text = "".join(c.get("text", "") for c in content)
        ident = image[-1] if image else text[-1]          # the row's number: image and caption agree
        v = _vec(ident)
        if image and server == "B":
            v = [x + nudge for x in v]
        if not image and "query" not in text:
            v = [x + 0.001 * (k % 2) for k, x in enumerate(v)]
        if drift and server == drift[0] and drift[1] in text and count[(server, key)] == 2:
            v = [v[0] + 1e-3] + v[1:]
        return v, (1600 if image else None)
    return post, sent


def test_the_forms_are_nvidias_prompts_and_the_same_for_both_models():
    row = ROWS[0]
    assert eit.content_for("image", row, "U") == [{"type": "text", "text": "passage: "},
                                                 {"type": "image_url", "image_url": {"url": "U"}}]
    assert eit.content_for("image+caption", row, "U")[-1] == {"type": "text", "text": " caption 0"}
    assert eit.content_for("caption", row, "U") == [{"type": "text", "text": "passage: caption 0"}]
    assert eit.content_for("query", row, "U") == [{"type": "text", "text": "query: caption 0"}]


def test_measure_compares_a_and_b_kind_by_kind_and_searches_the_images():
    post, sent = backend(nudge=0.01)
    out = eit.measure(ROWS, URLS, a="A", b="B", post=post, passes=2)
    assert len(sent) == 2 * 2 * len(ROWS) * len(eit.KINDS), "every (row, kind) on each server, twice"
    assert all(c == 1.0 or abs(c - 1.0) < 1e-12 for c in out["cos"]["caption"]), "text: the same model"
    assert all(c < 1.0 - 1e-9 for c in out["cos"]["image"]), "images moved on B"
    assert out["differ"] == {"a": {k: [] for k in eit.KINDS}, "b": {k: [] for k in eit.KINDS}}
    assert out["retrieval"]["a"]["r@1"] == 1.0 and out["retrieval"]["same_first"] == len(ROWS)
    assert out["image_tokens"] == [1600] * len(ROWS)
    text = eit.report(out)
    assert "cosine A vs B, image:" in text and "own bytes in both passes" in text


def test_a_model_that_does_not_give_back_its_own_bytes_is_named():
    post, _ = backend(drift=("B", "caption 2"))
    out = eit.measure(ROWS, URLS, a="A", b="B", post=post, passes=2)
    assert out["differ"]["a"] == {k: [] for k in eit.KINDS}
    assert 2 in out["differ"]["b"]["caption"] and "NOT REPRODUCIBLE" in eit.report(out)


def test_parse_reads_llama_servers_answers():
    raw = struct.pack("<3f", 1.0, 2.0, 3.0)
    b64 = base64.b64encode(raw).decode()
    assert eit.parse([{"index": 0, "embedding": [[1.0, 2.0]]}]) == ([1.0, 2.0], None)
    assert eit.parse({"data": [{"embedding": b64}], "usage": {"prompt_tokens": 7}}) == ([1.0, 2.0, 3.0], 7)


def test_a_bad_manifest_or_a_dead_server_is_not_measured(tmp_path, capsys):
    (tmp_path / "a.png").write_bytes(b"\x89PNG")
    m = tmp_path / "m.jsonl"
    m.write_text(json.dumps({"id": "x", "image": "a.png"}) + "\n", encoding="utf-8")
    assert eit.main(["--a", "http://127.0.0.1:9", "--b", "http://127.0.0.1:9", "--manifest", str(m)]) == 2
    assert "NOT MEASURED" in capsys.readouterr().out
    m.write_text(json.dumps({"id": "x", "image": "a.png", "caption": "c"}) + "\n", encoding="utf-8")
    rows, urls = eit.load_manifest(m)
    assert urls[0].startswith("data:image/png;base64,")
    assert eit.main(["--a", "http://127.0.0.1:9", "--b", "http://127.0.0.1:9", "--manifest", str(m)]) == 2
