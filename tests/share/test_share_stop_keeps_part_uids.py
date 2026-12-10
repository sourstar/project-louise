"""A share stopped — graceful and settled, or at once — removes the served
tree and KEEPS `possession.PARTS` (München, 2026-12-09: wikidata's stop at
09:54Z took its 4,009 part uid lists; the publisher and the stats-publisher
streamed every record back, the card at 5.6 % for 40 minutes). The lists
are keyed by their part's content root: derived data, valid forever, as
`publish` already keeps them."""
from app.share import possession, seeder


def test_the_served_tree_goes_the_part_uid_lists_and_torrents_stay(tmp_path):
    share = tmp_path / seeder.SHARE_DIR
    (share / possession.PARTS).mkdir(parents=True)
    (share / possession.PARTS / "abc.json").write_text("[]")
    (share / "2026-10" / "records").mkdir(parents=True)
    (share / "2026-10" / "records" / "x.parquet").write_bytes(b"x")
    (share / "torrents").mkdir()
    (share / "stray.json").write_text("{}")
    seeder.remove_served(tmp_path)
    assert sorted(p.name for p in share.iterdir()) == [possession.PARTS, seeder.TORRENTS_DIR]
    assert (share / possession.PARTS / "abc.json").read_text() == "[]"


def test_stop_and_settle_do_not_remove_the_share_dir_whole():
    import inspect
    for fn in (seeder.unpublish, seeder.settle_stopped):
        assert "rmtree" not in inspect.getsource(fn), fn.__name__
