"""`hold embedder check` is per EMBEDDER (operator, 2026-12-05: "The gate is
per embedder, not per collection"; 03 §3.3): one full gate of the run, and
every other collection on it judged on that gate's measurements and answers
against its own reference; `--remeasure` measures each itself."""

from app.surfaces import louise
from app.engines import run_check
from app.hold import collection as col, runs as hold_runs
from tests.hold.conftest import KEY, NOW, PLATFORM
from tests.hold.test_template import SPACE, recipe as a_recipe
from tests.test_check_takes_the_space_statement import _gated_for_the_space
from tests.test_run_check import (DOC_URL, QUERY_URL, _cpu_reference, endpoint, node,  # noqa: F401
                                  opening, opening_query)


def _another_space(root, tmp_path, codex):
    """`legi`: gutenberg's encoder at a shorter window — another space, the same run."""
    made = col.create_from_recipe(root, "gutenberg", a_recipe(space={**SPACE, "ctx": 256}),
                                  platform_image=PLATFORM, embed=opening, embed_query=opening_query,
                                  name="legi", key=KEY, now=NOW)
    assert made.space_id != codex.space_id
    (tmp_path / "config" / "collections" / "legi.toml").write_text(
        f'codex = "{made.collection_id}"\nembed = "on-demand"\n'
        f'[encoder]\nurl = "{DOC_URL}"\nquery_url = "{QUERY_URL}"\n'
        f'embed_model = "medcpt-article"\nquery_model = "medcpt-query"\n', encoding="utf-8")
    for role in ("document", "query"):      # its inputs' CPU twin (another window, another reference)
        _cpu_reference(root, made, role=role)
    return made


def _watched(monkeypatch):
    seen: list[dict] = []
    real = hold_runs.validate

    def validate(*a, **k):
        seen.append({"carried": k.get("carried"), "reload": k.get("reload"), "fresh": k.get("fresh"),
                     "park": k.get("park")})
        return real(*a, **k)
    monkeypatch.setattr(hold_runs, "validate", validate)
    return seen


def _per_member(monkeypatch, endpoint):
    """The texts each member of the embedder's check sent to the encoder."""
    from app.engines import embeddings
    sent: dict[str, list[str]] = {}
    now: list[str] = []
    post = embeddings.httpc.post

    def watched(url, *, json=None, **k):
        now.extend(json["input"])
        return post(url, json=json, **k)
    monkeypatch.setattr(embeddings.httpc, "post", watched)
    real = louise._embedder_check_one

    def one(a, name, codex, **k):
        now.clear()
        try:
            return real(a, name, codex, **k)
        finally:
            sent[name] = list(now)
    monkeypatch.setattr(louise, "_embedder_check_one", one)
    return sent


def _same_requests(root, tmp_path, codex):
    """`civil`: another space on gutenberg's embedder whose every request is
    gutenberg's — the same window, inputs and models (vectors kept as f32)."""
    made = col.create_from_recipe(root, "gutenberg", a_recipe(space={**SPACE, "dtype": "f32"}),
                                  platform_image=PLATFORM, embed=opening, embed_query=opening_query,
                                  name="civil", key=KEY, now=NOW)
    assert made.space_id != codex.space_id
    (tmp_path / "config" / "collections" / "civil.toml").write_text(
        f'codex = "{made.collection_id}"\nembed = "on-demand"\n'
        f'[encoder]\nurl = "{DOC_URL}"\nquery_url = "{QUERY_URL}"\n'
        f'embed_model = "medcpt-article"\nquery_model = "medcpt-query"\n', encoding="utf-8")
    for role in ("document", "query"):
        _cpu_reference(root, made, role=role)
    return made


def test_one_gate_of_the_run_for_every_collection_on_the_embedder(node, endpoint, tmp_path,
                                                                  capsys, monkeypatch):
    """`check civil` is a check of civil's EMBEDDER: gutenberg's statement of
    the run is taken and re-checked, and civil's gate is gutenberg's gate —
    its measurements and its answers, judged against civil's own reference —
    with not one request to the encoder (operator, 2026-12-06: "you delete
    any trace of the per collection gating")."""
    root, collection, codex = node
    _gated_for_the_space(root, collection, codex)
    made = _same_requests(root, tmp_path, codex)
    run_check.reset_cache()
    seen = _watched(monkeypatch)
    posts = _per_member(monkeypatch, endpoint)
    assert louise.main(["hold", "embedder", "check", "civil", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    roles = 2 if made.space.query.encoder is not None else 1
    assert out.index("== civil") > out.index("== gutenberg"), "the embedder's gate first"
    assert len(seen) == roles and all(
        s["carried"] is not None and s["carried"].collection == "gutenberg"
        and s["reload"] is None and s["fresh"] is None for s in seen), "nothing of the run measured again"
    # only the probe that asks which run answers now, on each side: no text
    # of the gate (09 §9.12) goes to the encoder again
    assert set(posts["civil"]) == {run_check.PROBE} and len(posts["civil"]) <= 2 * roles, posts["civil"]
    assert out.count("PASS  ") == 2 * roles + 1 and out.count("this run was gated under gutenberg") == roles
    assert "PASS  2 collection(s) on the embedder, one gate of its run" in out


def test_another_window_asks_only_what_its_own_cut_changes(node, endpoint, tmp_path, capsys,
                                                         monkeypatch):
    """legi cuts at 256: a text its window cuts is another request, asked; every
    other is the embedder's answer, served — and a query side is never
    answered with the document side's vectors (another model, another key)."""
    root, collection, codex = node
    _gated_for_the_space(root, collection, codex)
    made = _another_space(root, tmp_path, codex)
    run_check.reset_cache()
    seen = _watched(monkeypatch)
    posts = _per_member(monkeypatch, endpoint)
    full = endpoint.texts            # what gutenberg's gate sent: the run measured in full
    assert louise.main(["hold", "embedder", "check", "legi", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    roles = 2 if made.space.query.encoder is not None else 1
    assert len(seen) == roles and all(s["carried"] is not None for s in seen)
    assert set(posts["legi"]) - {run_check.PROBE}, "its own cut's requests are asked"
    assert len(posts["legi"]) < full
    assert out.count("PASS  ") == 2 * roles + 1


def test_the_embedder_is_named_by_its_model_too(node, endpoint, tmp_path, capsys, monkeypatch):
    """A query model's name (München, 2026-12-06: `vega-medcpt-query`) checks
    the collections whose query side it is, in that role only."""
    root, collection, codex = node
    _gated_for_the_space(root, collection, codex)
    _another_space(root, tmp_path, codex)
    run_check.reset_cache()
    seen = _watched(monkeypatch)
    posts = _per_member(monkeypatch, endpoint)
    assert louise.main(["hold", "embedder", "check", "medcpt-query", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "== gutenberg (query)" in out and "== legi (query)" in out and "document" not in out
    assert "PASS  2 collection(s)" in out
    assert len(seen) == 1 and seen[0]["carried"] is not None, "legi's query side, on gutenberg's gate"
    assert set(posts["legi"]) - {run_check.PROBE}
    assert louise.main(["hold", "embedder", "check", "no-such-model", "--root", str(root)]) == 2


def test_remeasure_measures_the_run_here(node, endpoint, tmp_path, capsys, monkeypatch):
    root, collection, codex = node
    _gated_for_the_space(root, collection, codex)
    _another_space(root, tmp_path, codex)
    run_check.reset_cache()
    seen = _watched(monkeypatch)
    assert louise.main(["hold", "embedder", "check", "legi", "--root", str(root), "--remeasure"]) == 0
    assert seen and all(s["carried"] is None for s in seen)
    assert "carried" not in capsys.readouterr().out


def test_a_member_the_worker_holds_is_skipped_and_the_next_one_is_measured(node, endpoint, tmp_path,
                                                                          capsys, monkeypatch):
    """München, 2026-12-11: the call exited 3 at the first member the worker
    held, so a hand gate of a paused collection sorted after it never got
    through. A member the WORKER holds is skipped, said — the worker gates it
    itself — and the next one carries the embedder's gate."""
    from app.hold import lock as lock_mod
    root, collection, codex = node
    _gated_for_the_space(root, collection, codex)       # gutenberg sorts first: it holds statements
    _same_requests(root, tmp_path, codex)
    run_check.reset_cache()
    held = lock_mod.take(lock_mod.state_dir(root, collection.name), collection.name, lock_mod.WORKER)
    try:
        assert louise.main(["hold", "embedder", "check", "civil", "--root", str(root)]) == 0
    finally:
        held.release()
    out = capsys.readouterr().out
    assert f"skipped     the worker holds {collection.name}" in out
    assert out.index("== civil") > out.index(f"== {collection.name}")
    assert "== civil (" in out and out.split("== civil", 1)[1].split("\n", 1)[0].endswith("the embedder's gate"), \
        "civil carries the embedder's gate: nothing before it was checked"
    assert f"PASS  1 of 2 collection(s) on the embedder checked, one gate of its run; skipped, held by " \
           f"the worker: {collection.name}" in out


def test_the_collection_named_is_never_skipped(node, endpoint, tmp_path, capsys, monkeypatch):
    """Held by the worker, the collection the operator named exits 3 naming
    its holder, as before: skipping it would answer a question not asked."""
    from app.hold import lock as lock_mod
    root, collection, codex = node
    _same_requests(root, tmp_path, codex)
    run_check.reset_cache()
    held = lock_mod.take(lock_mod.state_dir(root, "civil"), "civil", lock_mod.WORKER)
    try:
        assert louise.main(["hold", "embedder", "check", "civil", "--root", str(root)]) == 3
    finally:
        held.release()
    captured = capsys.readouterr()
    assert "'civil' is held by the node (worker)" in captured.err


def test_another_writer_than_the_worker_is_not_skipped(node, endpoint, tmp_path, capsys, monkeypatch):
    """Only the worker gates what it holds: a member another command writes
    stops the call as before (exit 3, retry when it is done)."""
    from app.hold import lock as lock_mod
    root, collection, codex = node
    _same_requests(root, tmp_path, codex)
    run_check.reset_cache()
    held = lock_mod.take(lock_mod.state_dir(root, collection.name), collection.name, "hold collection update")
    try:
        assert louise.main(["hold", "embedder", "check", "civil", "--root", str(root)]) == 3
    finally:
        held.release()
    assert "skipped" not in capsys.readouterr().out


def test_a_collection_the_worker_holds_and_has_gated_passes(node, endpoint, tmp_path, capsys, monkeypatch):
    """München, 2026-12-22: a chain's gate of a collection the worker held
    deferred for ever, while the worker had gated the run itself. Its own
    passing statement of the run answering now is read, and nothing written."""
    from app.hold import lock as lock_mod
    root, collection, codex = node
    _gated_for_the_space(root, collection, codex)
    run_check.reset_cache()
    d = hold_runs.directory(root, collection.name)
    before = sorted((p.name, p.read_bytes()) for p in d.rglob("*") if p.is_file())
    held = lock_mod.take(lock_mod.state_dir(root, collection.name), collection.name, lock_mod.WORKER)
    try:
        assert louise.main(["hold", "embedder", "check", collection.name, "--root", str(root)]) == 0
    finally:
        held.release()
    out = capsys.readouterr().out
    assert f"PASS  {collection.name} is held by the worker, which has gated the run answering now" in out
    assert sorted((p.name, p.read_bytes()) for p in d.rglob("*") if p.is_file()) == before, "read only"
