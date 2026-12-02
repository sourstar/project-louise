"""tools/measure/cellar_count_times.py: the pieces a window splits into, and their queries."""
from tools.measure import cellar_count_times as cc


def test_pieces_go_from_sectors_to_types_to_digits():
    got = cc.pieces(2004, 2)
    assert got[:2] == [(0, "32004"), (0, "02004")]
    assert (1, "32004R") in got and (2, "32004R7") in got and (2, "32004L0") in got
    assert all(p.startswith(("32004", "02004")) for _d, p in got)


def test_a_piece_s_count_filters_by_its_prefix_only():
    q = cc.count_of("32004R1", ("it",))
    assert 'STRSTARTS(STR(?celex), "32004R1")' in q and "COUNT(*)" in q and "ITA" in q
