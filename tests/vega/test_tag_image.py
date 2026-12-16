"""The image form (operator, 2026-12-13: "adapt VeGa to certify the image
embedding"; docs/notes/figure-embeddings.md D4): a figure's PNG in its tag,
named by its SHA-256, which binds the receipt's input digest."""
from __future__ import annotations

import base64
import hashlib
import json
import struct
import zlib

import pytest

from app.hold.codex import canonical_json, digest
from app.vega import client, tag as vtag

ID = "0123456789abcdef0123456789abcdef"


def png(w: int = 2, h: int = 1, rgb: bytes = b"\xff\x00\x00") -> bytes:
    """A real PNG, made by hand (no Pillow needed to test the tag)."""
    raw = b"".join(b"\x00" + rgb * w for _ in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    return (vtag.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


IMG = vtag.Image("passage: ", png())


def _body(**over) -> str:
    raw = IMG.png
    obj = {"form": "image", "id": ID,
           "image": {"png": base64.b64encode(raw).decode(), "sha256": vtag.png_sha256(raw)},
           "text": IMG.text}
    obj.update(over)
    return vtag.MARK + canonical_json(obj).decode()


def test_an_image_round_trips_and_its_tag_is_canonical():
    tid, s = vtag.tag(vtag.IMAGE, IMG, id=ID)
    assert s == _body()
    assert vtag.parse(s) == (ID, vtag.IMAGE, IMG)
    assert vtag.parse_window(s) == (ID, vtag.IMAGE, IMG, None)


def test_the_input_digest_names_the_png_by_its_sha256_and_binds_the_text():
    want = digest(canonical_json({"form": "image", "image": {"sha256": vtag.png_sha256(IMG.png)},
                                  "text": "passage: "}))
    assert vtag.input_digest(vtag.IMAGE, IMG) == want
    assert vtag.input_digest(vtag.IMAGE, vtag.Image("", IMG.png)) != want
    assert vtag.input_digest(vtag.IMAGE, vtag.Image("passage: ", png(rgb=b"\x00\xff\x00"))) != want
    assert vtag.png_sha256(IMG.png) == "sha256:" + hashlib.sha256(IMG.png).hexdigest()


@pytest.mark.parametrize("over, why", [
    ({"image": {"png": base64.b64encode(png()).decode(), "sha256": "sha256:" + "0" * 64}},
     "not the SHA-256"),
    ({"image": {"png": base64.b64encode(png()).decode().rstrip("="),
                "sha256": vtag.png_sha256(png())}}, "base64"),
    ({"image": {"png": base64.b64encode(b"GIF89a....").decode(),
                "sha256": vtag.png_sha256(b"GIF89a....")}}, "is a PNG"),
    ({"image": {"sha256": vtag.png_sha256(png())}}, "exactly"),
    ({"text": 3}, "text is a string"),
    ({"window": 8}, "exactly the keys"),
])
def test_an_image_tag_that_is_not_exact_is_refused(over, why):
    with pytest.raises(vtag.TagError, match=why):
        vtag.parse(_body(**over))


def test_an_image_has_no_window_and_a_size_bound(monkeypatch):
    with pytest.raises(vtag.TagError, match="no window"):
        vtag.tag(vtag.IMAGE, IMG, window=512)
    with pytest.raises(vtag.TagError, match="a PNG"):
        vtag.tag(vtag.IMAGE, vtag.Image("", b"not a png"))
    monkeypatch.setattr(vtag, "MAX_IMAGE_BYTES", len(IMG.png) - 1)
    with pytest.raises(vtag.TagError, match="at most"):
        vtag.tag(vtag.IMAGE, IMG)


def test_a_batch_carries_images_beside_texts_as_vega1_items():
    ids = [ID, "f" * 32]
    tids, s = vtag.tag_batch([(vtag.IMAGE, IMG, None), (vtag.TEXT, "hello", 64)], ids=ids)
    assert vtag.parse_batch(s) == [(ID, vtag.IMAGE, IMG, None), ("f" * 32, vtag.TEXT, "hello", 64)]
    item = json.loads(s[len(vtag.MARK2):])["items"][0]
    assert vtag.MARK + canonical_json(item).decode() == vtag.tag(vtag.IMAGE, IMG, id=ID)[1]


def test_the_client_tags_an_image_without_the_window_and_digests_it_alike():
    b = client.tag_batch([IMG, "hello"], window=128)
    assert b.input_digests == (vtag.input_digest(vtag.IMAGE, IMG),
                               vtag.input_digest(vtag.TEXT, "hello", 128))
    assert vtag.parse(b.inputs[0])[1:] == (vtag.IMAGE, IMG)
    assert vtag.parse_window(b.inputs[1])[3] == 128


def test_a_batch_of_figures_is_split_under_the_message_bound(monkeypatch):
    monkeypatch.setattr(client, "MAX_BATCH_BYTES", 3 * client._weight((vtag.IMAGE, IMG, None)))
    b = client.tag_batch([IMG] * 7 + ["t"], batched=True)
    assert b.groups == (3, 3, 2)
    assert [len(vtag.parse_batch(s)) for s in b.inputs] == [3, 3, 2]
    texts = client.tag_batch(["t"] * 5, batched=True)
    assert texts.groups == (5,), "texts batch as before"
