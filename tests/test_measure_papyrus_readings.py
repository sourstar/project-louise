"""tools/measure/papyrus_readings.py (2026-12-17: papyri whose writing the
describer cannot read)."""
from tools.measure import papyrus_readings as p


def test_a_loop_below_the_limit_is_its_run_and_unit():
    assert p.longest_run('It appears to read: "...1928' + " ... [illegible]" * 30) == (30, " ... [illegible]")
    assert p.longest_run("A plain description of a papyrus, with lines of text.")[0] < 5


def test_the_flags_name_scripts_quotes_and_blocks():
    f = p.flags('Greek script: "ΣΩΤΗΡ"; Arabic text "١٥١' + "٠" * 50 + '"; partly illegible.')
    assert f["scripts"] == ["arabic", "greek"] and f["quotes"][0] == "ΣΩΤΗΡ"
    assert f["illegible"] == 1 and f["run"] == 50 and f["run_unit"] == "٠"
    assert f["blocks"]["ARABIC-INDIC"] == 53 and f["blocks"]["GREEK"] == 5


def test_a_papyrus_is_matched_in_its_title_or_any_extra_string():
    assert p.is_match({"title": "Papyrus funéraire"}, "papyrus")
    assert p.is_match({"title": "x", "extra": {"materials": ["papyrus, encre noire"]}}, "papyrus")
    assert not p.is_match({"title": "Stèle", "extra": {"medium": "limestone"}}, "papyrus")
    assert p.record_writing({"extra": {"inscriptions": "démotique", "medium": "wood"}}) == {
        "inscriptions": "démotique"}
