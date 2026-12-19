"""tests/test_node_show.py — `louise node show` (07 §7.3; app/node/node_show.py):
the mode and every runtime override in force, each collection's state and
stage, the last round as the worker logged it, the verbs running under the
node; read-only — a show on a node that never booted creates nothing."""
import json
from types import SimpleNamespace

from app.store import db, node_state
from app.node import jobs, node_show
from app.engines import collections as collections_mod


def test_a_show_on_a_node_that_never_booted_creates_nothing(isolated_config):
    out = node_show.show()
    assert not node_state.path().exists(), "peeked, never opened for writing"
    assert out["mode"] == "paused" and out["overrides"] == {"mode": "paused", "mode_of_use": "custom",
                                                            "paused_collections": [], "offline_collections": {},
                                                            "bandwidth_bps": None,
                                                            "mode_writes": [], "paused_by": {}}
    (row,) = out["collections"]
    from app.hold import copy_state
    c = collections_mod.by_name("gutenberg")
    assert row["name"] == "gutenberg" and row["collection_id"] == c.codex.collection_id
    assert row["state"] == copy_state.of(c).state, "the state is the copy's own (07 §7.8)"
    assert row["paused"] is False and row["integrity_violated"] == [] and out["jobs"] == []


def test_overrides_jobs_and_the_last_round_are_shown(isolated_config, capsys):
    node_state.set_worker_state("running")
    node_state.set_paused("gutenberg", True)
    node_state.set_bandwidth_override(1_000_000.0, 600)
    job = jobs.submit(jobs.CREATE, {"recipe": "x.toml"})
    con = db.control()                    # where the worker writes a round (state/node.sqlite)
    db.log_event(con, "info", "sched", "an old round")
    con.execute("UPDATE events SET ts = ts - 3600")
    db.log_event(con, "info", "sched", "embed — gutenberg: 100% in 3 turns")
    db.log_event(con, "info", "sched", "parse pool — 4 in flight")
    db.log_event(con, "info", "embed", "not a round line")
    con.close()
    out = node_show.show()
    assert out["mode"] == "running"
    assert out["overrides"]["paused_collections"] == ["gutenberg"] and out["overrides"]["bandwidth_bps"] == 1e6
    assert [j["id"] for j in out["jobs"]] == [job] and out["jobs"][0]["state"] == "queued"
    assert [l["line"] for l in out["last_round"]] == ["embed — gutenberg: 100% in 3 turns",
                                                     "parse pool — 4 in flight"], "the newest round, in order"
    assert out["collections"][0]["paused"] is True
    from app.surfaces import louise
    capsys.readouterr()                        # the log lines above went to stdout too
    assert louise.main(["node", "show"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["mode"] == "running" and printed["collections"][0]["name"] == "gutenberg"


def test_the_route_is_registered_behind_the_admin_token():
    from app.surfaces import api
    route = next(r for r in api.app.routes if getattr(r, "path", "") == "/api/node/show")
    assert "GET" in route.methods and route.dependant.dependencies, "admin only"


def test_a_shelved_collection_is_reported_offline_never_paused(monkeypatch, isolated_config):
    """Operator, 2026-12-07: "Shelved means shelved, paused is paused".
    Normattiva-DAR was boxed on 11-29 with `node pause` as one of its steps,
    and every override reader listed it as paused."""
    from types import SimpleNamespace
    from app.engines import collections as collections_mod
    from app.node import node_show
    from app.store import node_state
    node_state.set_paused("Normattiva-DAR", True, by="louise node pause Normattiva-DAR (user root)")
    node_state.set_paused("wikipedia", True, by="louise node pause wikipedia (the operator)")
    monkeypatch.setattr(collections_mod, "load_offline",
                        lambda: [SimpleNamespace(name="Normattiva-DAR", state="boxed")])
    ov = node_show.overrides()
    assert ov["paused_collections"] == ["wikipedia"]
    assert ov["offline_collections"] == {"Normattiva-DAR": "boxed"}
    assert "Normattiva-DAR" not in ov["paused_by"]


def test_a_kept_collections_pause_can_be_lifted_and_it_stays_kept(monkeypatch, isolated_config):
    """Operator, 2026-12-07, "A": Normattiva-DAR's pause, left by its boxing,
    was refused by `node resume` ("offline, so it is not worked on")."""
    from app.hold import collection_lock
    from app.surfaces import louise
    from app.store import node_state
    node_state.set_paused("Normattiva-DAR", True, by="louise node pause Normattiva-DAR (user root)")
    monkeypatch.setattr(collection_lock, "refusal",
                        lambda name, what: "Normattiva-DAR is offline (boxed), so it is not worked on")
    assert louise.main(["node", "resume", "Normattiva-DAR"]) == 0
    assert "Normattiva-DAR" not in node_state.paused_collections()
    assert louise._locked_refusal(SimpleNamespace(fn=louise.cmd_node_pause, collection="Normattiva-DAR")), \
        "a pause of a kept collection stays refused"


def test_the_last_round_is_the_one_the_worker_wrote_never_a_collection_s(isolated_config):
    """THE READER AND THE WRITER MEET IN ONE FILE. The worker writes its
    rounds to the node's own log since 2026-11-28 (`_stats_publisher`:
    `db.control()`), and `node show` read the first collection's manifest
    until 2026-12-18: it gave the last round of 2026-11-28, or none. A line
    left in a manifest from before is not a round of now."""
    from contextlib import closing
    assert node_show.last_round() == [], "no log yet: no round, and none made by reading"
    assert not node_state.path().exists()
    for c in collections_mod.load_all():
        with closing(db.connect(c)) as con:
            db.log_event(con, "info", "sched", f"a round from before, left in {c.name}'s manifest")
    with closing(db.control()) as con:
        db.log_event(con, "info", "sched", "embed — wikidata: 100% in 2 turns")
        db.log_event(con, "info", "models", "not a round line")
    assert [l["line"] for l in node_show.last_round()] == ["embed — wikidata: 100% in 2 turns"]
