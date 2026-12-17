"""tools/measure/listing_union_gate.py: the union over every window, the
no-year one included, and its CELEX-for-CELEX difference with a kept union."""
from pathlib import Path

from app.acquire import cellar
from tools.measure import listing_union_gate as gate


def test_union_over_every_window_and_its_difference(tmp_path: Path, monkeypatch, capsys) -> None:
    asked: list[int] = []

    def fake(client, base, year, lang):
        asked.append(year)
        got = {cellar.NO_YEAR: {"01994N/TXT-19950101"}, 2004: {"32004R0001", "02004R0001-20100101"},
               2005: {"02004R0001-20100101"}}.get(year, set())
        return len(got), 0.1, [0.2] if got else [], got, ""

    monkeypatch.setattr(gate, "list_window", fake)
    kept = tmp_path / "kept.txt"
    kept.write_text("32004R0001\n{\"celex\": \"32004R0002\"}\n", encoding="utf-8")
    out = tmp_path / "union.txt"
    assert gate.main(["--lang", "it", "--kept", str(kept), "--out", str(out), "--last-year", "2005"]) == 0
    assert asked[0] == cellar.NO_YEAR and asked[1:] == list(range(cellar.FIRST_YEAR, 2006))
    assert out.read_text().split() == ["01994N/TXT-19950101", "02004R0001-20100101", "32004R0001"]
    text = capsys.readouterr().out
    assert "+ 01994N/TXT-19950101" in text and "- 32004R0002" in text and "only in the kept 1" in text


def test_a_failed_window_fails_the_gate(monkeypatch, capsys) -> None:
    monkeypatch.setattr(gate, "list_window",
                        lambda c, b, y, l: (None, 5.0, [], set(), "count: DeadlinePassed") if y == 1990
                        else (0, 0.1, [], set(), ""))
    assert gate.main(["--lang", "it", "--last-year", "1991"]) == 1
    assert "1 window(s) failed" in capsys.readouterr().out
