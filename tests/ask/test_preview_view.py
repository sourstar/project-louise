"""THE VIEW (app/ask/preview.py `view`; the operator, 2026-11-30: "the preview
thumbnail for the met go in the collection and not in met described"): a
JPEG or PNG figure downscaled for a result's preview, by the TIFF preview's
own caps, child and cache — never held, published or shared."""
from __future__ import annotations

import io
import struct

import pytest
from PIL import Image

from app.ask import figures as F, preview, preview_child
from app.hold import figures as fig
from tests.ask.test_preview import _container, copy, sha  # noqa: F401 — the fixture
from tests.deposit.test_deposit_identity import node  # noqa: F401 — copy's fixture


def _jpeg(size=(1800, 1200), exif_turn=None) -> bytes:
    b = io.BytesIO()
    im = Image.new("RGB", size, (200, 60, 20))
    for x in range(0, size[0], 40):
        im.paste((10, 10, 10), (x, 0, x + 8, size[1]))
    kw = {}
    if exif_turn:
        e = im.getexif()
        e[0x0112] = exif_turn
        kw["exif"] = e
    im.save(b, format="JPEG", quality=85, **kw)
    return b.getvalue()


def _png(size=(900, 1500)) -> bytes:
    b = io.BytesIO()
    Image.new("RGBA", size, (0, 90, 200, 255)).save(b, format="PNG")
    return b.getvalue()


def test_the_headers_are_read_by_our_own_readers_before_any_pixel():
    assert preview.jpeg_header(io.BytesIO(_jpeg())) == preview.ImageHeader(1800, 1200, 3)
    assert preview.png_header(io.BytesIO(_png())) == preview.ImageHeader(900, 1500, 4)
    with pytest.raises(preview.NotPreviewable):
        preview.jpeg_header(io.BytesIO(b"\x89PNG not a jpeg"))
    with pytest.raises(preview.NotPreviewable):
        preview.png_header(io.BytesIO(b"\xff\xd8\xff not a png"))


def _png_declaring(w: int, h: int, ctype: int = 6) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0) + b"\0" * 4


def test_the_views_caps_are_the_tiff_previews():
    big = preview.png_header(io.BytesIO(_png_declaring(30_000, 30_000)))
    assert "megapixel cap" in preview.refused_image("image/png", big, 1000)
    wide = preview.png_header(io.BytesIO(_png_declaring(70_000, 10)))
    assert "a side over" in preview.refused_image("image/png", wide, 1000)
    held = preview.ImageHeader(19_000, 19_000, 4)
    assert "would hold" in preview.refused_image("image/png", held, 1000)
    assert "MiB cap" in preview.refused_image("image/jpeg", preview.ImageHeader(10, 10, 3),
                                              preview.MAX_SOURCE_BYTES + 1)
    assert preview.refused_image("image/jpeg", preview.ImageHeader(1800, 1200, 3), 1 << 20) is None


def _child(path, plate: bytes, dest, media: str) -> int:
    return preview_child.main([str(path), fig.bare(sha(plate)), str(dest), str(preview.VIEW_SIDE),
                               str(preview.VIEW_SIDE), media])


@pytest.mark.parametrize("make, media, want", [(_jpeg, "image/jpeg", (600, 400)),
                                               (_png, "image/png", (360, 600))])
def test_the_child_renders_a_view_of_at_most_600_px(tmp_path, make, media, want):
    plate = make()
    path, dest = _container(tmp_path, {sha(plate): plate}), tmp_path / "view.png"
    assert _child(path, plate, dest, media) == 0
    data = dest.read_bytes()
    assert F.not_displayable(data, "image/png") is None
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "PNG" and im.size == want


def test_a_view_is_turned_the_right_way_up_and_a_bomb_is_refused_before_decoding(tmp_path, capsys):
    plate = _jpeg((1200, 600), exif_turn=6)
    path, dest = _container(tmp_path, {sha(plate): plate}), tmp_path / "v.png"
    assert _child(path, plate, dest, "image/jpeg") == 0
    with Image.open(dest) as im:
        assert im.size == (300, 600), "EXIF orientation applied"
    bomb = _png_declaring(30_000, 30_000)
    path, dest = _container(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path,
                            {sha(bomb): bomb}), tmp_path / "b.png"
    assert _child(path, bomb, dest, "image/png") == preview.REFUSED
    assert "megapixel cap" in capsys.readouterr().out and not dest.exists()


def test_the_view_is_kept_under_its_own_name_beside_a_tiffs_preview(tmp_path):
    kept, no = preview._files(tmp_path / "shard", "a" * 64, "view")
    other, _ = preview._files(tmp_path / "shard", "a" * 64)
    assert kept != other and f"view{preview.VIEW_SIDE}" in kept.name and kept.suffix == ".png"


def test_the_route_answers_view_1_through_the_renderer_and_the_plate_itself_without_it(copy):  # noqa: F811
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.ask import api
    from tests.ask.test_preview import CHART
    name, d, page, bomb, entries = copy
    app = FastAPI()
    app.include_router(api.router)
    q = {"collection": name, "uid": "pubmed:10", "hash": sha(CHART)}
    plain = TestClient(app).get("/api/ask/figure", params=q)
    assert plain.status_code == 200 and plain.content == CHART, "without view=1, the plate itself"
    # the fixture's chart is a PNG header and no image: the decoder fails, and
    # that is the FILE's — said as not displayable, remembered, never a 500
    v = TestClient(app).get("/api/ask/figure", params={**q, "view": "1"})
    assert v.status_code == 415 and "not displayable" in v.json()["error"]
    _kept, no = preview._files(d, fig.bare(sha(CHART)), "view")
    assert no.exists(), "the refusal is remembered under the view's own name"
