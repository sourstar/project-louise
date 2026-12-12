"""A query is translated only into a collection's MAIN languages (05 §5.2,
amended 2026-10-10).

Measured offline on the captured gutenberg legs
(docs/notes/one-language-per-work.md, "Do we need query translation?"):
translating into en, fr, fi, de alone — 92 % of the books — and not
searching the other one-language indexes by text beat translating into all
nineteen; this rule, re-scored: descriptive MRR 0.231 → 0.245, R@50 0.605
→ 0.630 (+74/−33), titles R@10 0.769 → 0.821, R@50 0.897 → 0.949. An index searched as typed in place of a
translation always lost. The main languages are the index groups, largest
first by DOCUMENTS, that hold `[ask] translate_share` of the collection;
the query's own language is still searched as typed, the mixed groups as
before, and the vector leg covers the rest."""
import pytest

from app import (collections as collections_mod, db, fts, language_plan, llm,
                 platform_config, retrieval)

#: gutenberg's books per text index group (docs/notes/one-language-per-work.md
#: §2's table; `other` and `cjk` summed from the rest)
GUTENBERG = {"en": 63131, "fr": 4219, "fi": 3690, "de": 2469, "nl": 1113, "it": 1111,
             "es": 899, "hu": 654, "pt": 650, "sv": 253, "el": 216, "da": 85, "no": 23,
             "ru": 9, "cjk": 458, "other": 520}


def test_the_main_languages_are_the_largest_groups_holding_the_share():
    assert language_plan.main_of(GUTENBERG, 0.90) == ("en", "fr", "fi", "de"), \
        "the measured big4: en+fr+fi is 89 %, de takes it past 90 %"
    assert language_plan.main_of(GUTENBERG, 0.80) == ("en", "fr")
    assert language_plan.main_of(GUTENBERG, 1.0) == tuple(
        x for g, _ in sorted(GUTENBERG.items(), key=lambda kv: -kv[1])
        for x in (("ja", "ko", "zh") if g == "cjk" else () if g == "other" else (g,))), \
        "1.0: every one-language group, and CJK's three where the cjk group is in the walk"
    assert language_plan.main_of(GUTENBERG, 0.99) == (
        "en", "fr", "fi", "de", "nl", "it", "es", "hu", "pt", "ja", "ko", "zh"), \
        "extended (0.99, 2026-12-12): sv, el, da, no, ru — the very rare ones — left out"


def test_a_mixed_group_counts_in_the_walk_and_is_never_a_main_language():
    assert language_plan.main_of({"other": 60, "en": 35, "fr": 5}, 0.90) == ("en",)
    assert language_plan.main_of({"en": 9, "fr": 1, "de": 0}, 1.0) == ("en", "fr"), \
        "an empty index is never needed"


def test_no_count_narrows_nothing():
    assert language_plan.main_of({"fr": 0, "en": 0, "other": 0}, 0.9) == ("en", "fr")
    assert language_plan.main_of({}, 0.9) == ()


def _chunks(book_id: int, n: int = 1, text: str = "whale hunt") -> list[dict]:
    return [{"id": f"gutenberg:{book_id}:{i}:1", "book_id": book_id, "seq": i, "chapter": "",
             "text": f"{text} {i}", "tokens": 3} for i in range(n)]


def _dominant(c) -> None:
    """en 30 books; de 2; fr ONE book of 40 chunks; hu 1; la (other) 1. By
    documents en+de hold 32/35 = 91 %; by chunks fr would come first."""
    entries = [("en", n, _chunks(n)) for n in range(1, 31)]
    entries += [("de", 31, _chunks(31)), ("de", 32, _chunks(32)),
                ("fr", 33, _chunks(33, 40)), ("hu", 34, _chunks(34)), ("la", 35, _chunks(35))]
    fts.index_books(entries, c)


def test_the_groups_are_counted_in_documents_not_chunks(isolated_config):
    c = collections_mod.default_collection()
    _dominant(c)
    assert fts.group_documents(c) == {"de": 2, "en": 30, "fr": 1, "hu": 1, "other": 1}
    assert fts.group_sizes(c)["fr"] == 40
    assert language_plan.main_languages(c, 0.90) == ("en", "de")


def _search(monkeypatch, c, query: str, lang: str | None) -> tuple[list, list]:
    """The text leg of one search: (the groups searched with what, the
    languages sent to the translator)."""
    monkeypatch.setattr(llm, "language_restriction", lambda q: llm.Reading([], q, lang))
    asked: list = []
    monkeypatch.setattr(llm, "translate_query",
                        lambda q, langs: asked.append(sorted(langs)) or
                        {lang_: f"[{lang_}] {q}" for lang_ in langs})
    ran: list = []
    real = fts.search
    monkeypatch.setattr(fts, "search", lambda group, q, *a, **kw:
                        ran.append((group, q)) or real(group, q, *a, **kw))
    retrieval._search_one_collection(db.connect(c), c, query, 5, "fts", True, set())
    return sorted(set(ran)), asked


def test_a_dominant_language_collection_is_translated_into_its_main_languages_only(
        isolated_config, monkeypatch):
    c = collections_mod.default_collection()
    _dominant(c)
    ran, asked = _search(monkeypatch, c, "la chasse à la baleine", "fr")
    assert asked == [["de", "en"]], "the main languages; never the query's own"
    assert ran == [("de", "[de] la chasse à la baleine"), ("en", "[en] la chasse à la baleine"),
                   ("fr", "la chasse à la baleine"), ("other", "la chasse à la baleine")], \
        "French (not main) is the query's own: searched as typed; Hungarian not at all"


def test_a_small_index_is_not_searched_by_the_text_leg(isolated_config, monkeypatch):
    c = collections_mod.default_collection()
    _dominant(c)
    ran, asked = _search(monkeypatch, c, "whale hunt", "en")
    assert asked == [["de"]]
    assert {g for g, _ in ran} == {"de", "en", "other"}, "fr and hu are left to the vector leg"
    assert ("en", "whale hunt") in ran


def test_an_unknown_query_language_translates_into_the_main_languages(isolated_config,
                                                                       monkeypatch):
    """No language named and none guessed: no group is the query's own, so
    nothing one-language is searched as typed — as before — and only the
    main languages are searched, by their translations."""
    c = collections_mod.default_collection()
    _dominant(c)
    ran, asked = _search(monkeypatch, c, "Hamlet Shakespeare", None)
    assert asked == [["de", "en"]]
    assert ran == [("de", "[de] Hamlet Shakespeare"), ("en", "[en] Hamlet Shakespeare"),
                   ("other", "Hamlet Shakespeare")]


def test_a_restriction_translates_into_what_it_names_main_or_not(isolated_config,
                                                                 monkeypatch):
    c = collections_mod.default_collection()
    _dominant(c)
    monkeypatch.setattr(llm, "translate_query",
                        lambda q, langs: {lang_: f"[{lang_}] {q}" for lang_ in langs})
    plan = language_plan.plan("whale lang:hu", [c], True)
    assert plan.translations == {"hu": "[hu] whale"} and plan.main == ()
    assert plan.main_for(c) is None and plan.variants("hu") == ["[hu] whale"]


def test_every_language_asked_for_is_not_narrowed(isolated_config, monkeypatch):
    c = collections_mod.default_collection()
    _dominant(c)
    monkeypatch.setattr(llm, "language_restriction", lambda q: llm.Reading([], q, "en"))
    asked: list = []
    monkeypatch.setattr(llm, "translate_query",
                        lambda q, langs: asked.append(sorted(langs)) or {x: q for x in langs})
    plan = language_plan.plan("whale", [c], True, every=True)
    assert asked == [["de", "fr", "hu", "la"]] and plan.main == ()


def test_the_response_names_the_main_languages_and_lists_only_their_translations(
        isolated_config, monkeypatch):
    c = collections_mod.default_collection()
    _dominant(c)
    monkeypatch.setattr(retrieval.refs, "get_store", lambda: None)
    monkeypatch.setattr(retrieval.refs.RESOLVER, "resolve", lambda q, s: [])
    monkeypatch.setattr(retrieval, "_attach_metadata_and_enqueue", lambda con, c, h: None)
    monkeypatch.setattr(retrieval, "_one_hit_per_work", lambda ranked, c, plan, show_in, annotations=None, **kw: ranked)
    monkeypatch.setattr(llm, "language_restriction", lambda q: llm.Reading([], q, "en"))
    monkeypatch.setattr(llm, "translate_query",
                        lambda q, langs: {lang_: f"[{lang_}] {q}" for lang_ in langs})
    out = retrieval.search(db.connect(c), "whale hunt", k=5, mode="fts", collection=c)
    assert out["main_languages"] == ["en", "de"]
    assert out["translations"] == {"de": "[de] whale hunt"}


def test_translate_share_is_platform_toml_ask(isolated_config, tmp_path):
    p = tmp_path / "platform.toml"
    p.write_text("[ask]\ntranslate_share = 0.5\n", encoding="utf-8")
    assert platform_config._load_one(p).ask.translate_share == 0.5
    p.write_text("[ask]\n", encoding="utf-8")
    assert platform_config._load_one(p).ask.translate_share == 0.90, "07 §7.8's default"
    p.write_text("[ask]\ntranslate_share = 1\n", encoding="utf-8")
    assert platform_config._load_one(p).ask.translate_share == 1.0
    for bad in ("0", "1.5", "-0.2", '"most"', "true"):
        p.write_text(f"[ask]\ntranslate_share = {bad}\n", encoding="utf-8")
        with pytest.raises(Exception, match="translate_share"):
            platform_config._load_one(p)


def test_the_node_s_share_decides_the_main_languages(isolated_config, config_dir):
    c = collections_mod.default_collection()
    _dominant(c)
    assert language_plan.main_languages(c) == ("en", "de")
    (config_dir / "platform.toml").write_text("[ask]\ntranslate_share = 1.0\n",
                                              encoding="utf-8")
    assert language_plan.translate_share() == 1.0
    assert language_plan.main_languages(c) == ("en", "de", "fr", "hu")


def test_an_unchanged_index_is_never_recounted(isolated_config, monkeypatch):
    c = collections_mod.default_collection()
    _dominant(c)
    assert language_plan.main_languages(c, 0.9) == ("en", "de")
    counted: list = []
    real = fts.group_documents
    monkeypatch.setattr(fts, "group_documents", lambda col=None: counted.append(1) or real(col))
    assert language_plan.main_languages(c, 0.9) == ("en", "de")
    assert counted == [], "the cache holds while no index changed"
    monkeypatch.setattr(language_plan, "_MAIN_TTL_S", 0.0)
    monkeypatch.setattr(language_plan, "_quiet_s", lambda: float("inf"))
    fts.index_books([("fr", 40 + n, _chunks(40 + n)) for n in range(40)], c)
    assert language_plan.main_languages(c, 0.9) == ("en", "de"), \
        "a changed index's count is served as it is (a question never counts it)"
    assert language_plan.drain(10.0)
    assert counted == [1], "and counted again off the question's path once its bound has passed"
    assert language_plan.main_languages(c, 0.9) == ("fr", "en")


def test_quick_searches_only_the_query_s_language_and_english(isolated_config, monkeypatch):
    """Operator, 2026-11-09: the Ask page's "Quick / Quality" text search.
    Quick reads only the question's language (as typed) and English (its
    translation), whatever the collection's main languages; a restriction
    the query names still wins."""
    c = collections_mod.default_collection()
    _dominant(c)
    with language_plan.quick(True):
        ran, asked = _search(monkeypatch, c, "la chasse à la baleine", "fr")
    assert asked == [["en"]], "translated into English alone"
    assert ran == [("en", "[en] la chasse à la baleine"), ("fr", "la chasse à la baleine")], \
        "German (main), the mixed groups and the rest are not read"
    language_plan.reset()
    ran, asked = _search(monkeypatch, c, "la chasse à la baleine", "fr")
    assert asked == [["de", "en"]], "Quality, the default: the main languages as before"
    language_plan.reset()
    with language_plan.quick(True):
        ran, asked = _search(monkeypatch, c, "whale hunt", "en")
    assert asked == [] and ran == [("en", "whale hunt")], "an English question: English alone, no translation"


def test_quick_translates_into_no_language_the_collections_do_not_hold(isolated_config, monkeypatch):
    """Operator, 2026-12-12: an Italian question to Normattiva (Italian
    alone) waited 1-2 s for its English translation, which no index read —
    "the useless translations shall be avoided"."""
    c = collections_mod.default_collection()
    fts.index_books([("it", n, _chunks(n, text="legge quadro")) for n in range(1, 6)], c)
    with language_plan.quick(True):
        ran, asked = _search(monkeypatch, c, "Parlami della legge n. 104", "it")
    assert asked == [], "no translation: English is held by no index searched"
    assert ran == [("it", "Parlami della legge n. 104")], "the Italian index, as typed"
    language_plan.reset()
    ran, asked = _search(monkeypatch, c, "Parlami della legge n. 104", "it")
    assert asked == [] and ran == [("it", "Parlami della legge n. 104")], "Quality: the same"


# ---- 2026-12-12: the language scope, CJK only where main, nothing not held ----

class _Col:
    def __init__(self, root, name, groups):
        self.name, self.fts_dir, self.groups = name, root / name, groups
        for g in groups:
            (self.fts_dir / g).mkdir(parents=True, exist_ok=True)
            (self.fts_dir / g / "meta.json").write_text("{}", encoding="utf-8")


@pytest.fixture
def scoped(isolated_config, tmp_path, monkeypatch):
    counts = {"en": 900, "fr": 60, "de": 30, "sv": 4, "cjk": 5, "other": 1}
    col = _Col(tmp_path, "g", list(counts))
    monkeypatch.setattr(fts, "existing_groups", lambda c=None: list(counts))
    monkeypatch.setattr(fts, "group_documents", lambda c=None: dict(counts))
    monkeypatch.setattr(fts, "base_of", lambda c=None: c.fts_dir)
    monkeypatch.setattr(fts, "group_languages", lambda g, c=None: {"cjk": ["zh"], "other": ["la"]}.get(g, [g]))
    monkeypatch.setattr(language_plan, "_quiet_s", lambda: float("inf"))
    monkeypatch.setattr(llm, "language_restriction", lambda q: llm.Reading([], q, "it"))
    asked: list = []
    monkeypatch.setattr(language_plan, "_translations",
                        lambda core, ask: (asked.append(sorted(ask)) or {t: core for t in ask}, "t"))
    language_plan.reset()
    yield col, asked
    language_plan.reset()


def test_the_scopes_main_extended_and_all(scoped):
    """Operator, 2026-12-12: "main only, extended main (exclude only the very
    rare languages), and all languages; limit the translations anyway to the
    languages present in the selected collections". 1000 documents: en 90 %
    is main; to 99 % fr and de join; sv (0.4 %), cjk (0.5 %, zh alone held)
    and other (la) only under all."""
    col, asked = scoped
    for scope, want in (("main", ["en"]), ("extended", ["de", "en", "fr"]),
                        ("all", ["de", "en", "fr", "la", "sv", "zh"]), (True, ["de", "en", "fr", "la", "sv", "zh"]),
                        (False, ["en"])):
        language_plan.reset()
        asked.clear()
        p = language_plan.plan("Chi era Garibaldi?", [col], True, every=scope)
        assert asked == [want], (scope, asked)
        assert p.scope == language_plan.scope_of(scope)
    assert "ja" not in asked[0] and "ko" not in asked[0], "CJK's three never: zh alone is held"


def test_cjk_is_translated_into_only_where_it_is_main(scoped, monkeypatch):
    col, asked = scoped
    monkeypatch.setattr(fts, "group_documents", lambda c=None: {"en": 50, "cjk": 45, "fr": 5,
                                                                "de": 0, "sv": 0, "other": 0})
    language_plan.reset()
    language_plan.plan("Chi era Garibaldi?", [col], True)
    assert asked == [["en", "zh"]], "the cjk group in the walk: its languages held, ja and ko not"


def test_api_search_carries_speed_quick_and_the_scope(isolated_config, monkeypatch):
    from fastapi.testclient import TestClient

    from app import api, reading
    seen = []
    monkeypatch.setattr(api, "_run_search", lambda *a, **kw: seen.append(
        (reading.quality_on(), language_plan._quick.get(), kw["all_languages"])) or {"hits": [], "timings": {}})
    c = TestClient(api.app)
    c.post("/api/search", json={"query": "q"})
    c.post("/api/search", json={"query": "q", "speed": True, "quick": True, "all_languages": "extended"})
    c.post("/api/search", json={"query": "q", "all_languages": True})
    assert seen == [(True, False, False), (False, True, "extended"), (True, False, True)]
    assert c.post("/api/search", json={"query": "q", "all_languages": "rare"}).status_code == 422


def test_the_translation_model_translates_under_speed_too(isolated_config, monkeypatch):
    """Operator, 2026-12-12: "The translation model is faster than the chat
    model's translation thus it shall be used in both profiles"."""
    from app import translate as mt
    monkeypatch.setattr(mt.config, "TRANSLATE_URL", "http://mt")
    with mt.speed(True):
        assert mt.available()
    with mt.speed(False):
        assert mt.available()


def test_the_plan_says_where_its_time_went(isolated_config, monkeypatch):
    """München, 2026-12-12: "languages" was one number for the reading and
    the translation in a row; each is now its own (`reading_ms`,
    `translate_ms`, and the search's `languages_reading`/`_translation`)."""
    import time as time_
    c = collections_mod.default_collection()
    _dominant(c)
    monkeypatch.setattr(llm, "language_restriction",
                        lambda q: time_.sleep(0.15) or llm.Reading([], q, "fr"))
    monkeypatch.setattr(llm, "translate_query",
                        lambda q, langs: time_.sleep(0.05) or {l: q for l in langs})
    p = language_plan.plan("la baleine blanche", [c], True)
    assert p.reading_ms >= 100 and 40 <= p.translate_ms < p.reading_ms, (p.reading_ms, p.translate_ms)
    assert retrieval._plan_split(p) == {"languages_reading": p.reading_ms,
                                        "languages_translation": p.translate_ms}
    assert retrieval._plan_split(language_plan.plan("la baleine blanche", [c], False)) == {}


def _fake_mt(monkeypatch, delay: float) -> list:
    """The translation model, faked: every call it gets, and `delay` each."""
    import time as time_
    from app import translate as mt
    calls: list = []
    monkeypatch.setattr(mt, "available", lambda: True)
    monkeypatch.setattr(mt, "languages", lambda: frozenset({"de", "en", "fr", "hu", "la"}))

    def translate(items):
        calls.append(sorted(code for _, code in items))
        time_.sleep(delay)
        return [f"[{code}] {text}" for text, code in items]
    monkeypatch.setattr(mt, "translate", translate)
    monkeypatch.setattr(mt, "on_card", lambda: True)
    return calls


def test_the_translation_runs_beside_the_reading(isolated_config, monkeypatch):
    """München, 2026-12-12: the reading (2.3-2.8 s) and the translation
    (1.6-2.2 s) ran one after the other. The query as typed is translated
    while it is read; the plan waits for the longer of the two, not both."""
    import time as time_
    c = collections_mod.default_collection()
    _dominant(c)
    calls = _fake_mt(monkeypatch, 0.3)
    monkeypatch.setattr(llm, "language_restriction",
                        lambda q: time_.sleep(0.3) or llm.Reading([], q, "fr"))
    t0 = time_.monotonic()
    p = language_plan.plan("la chasse à la baleine", [c], True)
    took = time_.monotonic() - t0
    assert p.translations == {"de": "[de] la chasse à la baleine", "en": "[en] la chasse à la baleine"}
    assert p.by == "translation model" and p.status == "ok"
    assert calls == [["de", "en"]], "asked once, beside the reading"
    assert took < 0.5 and p.translate_ms < 150, (took, p.translate_ms)


def test_a_reading_that_names_another_language_asks_only_what_is_missing(isolated_config,
                                                                         monkeypatch):
    c = collections_mod.default_collection()
    _dominant(c)
    calls = _fake_mt(monkeypatch, 0.0)
    monkeypatch.setattr(language_plan, "_query_lang",
                        lambda reading, text, cs, held: (reading.lang, "reading") if reading
                        else ("en", "guess"))
    monkeypatch.setattr(llm, "language_restriction", lambda q: llm.Reading([], q, "de"))
    p = language_plan.plan("whale hunt", [c], True)
    assert calls == [["de"], ["en"]], "ahead: de (en guessed as its own); then en, once de was read"
    assert p.translations == {"en": "[en] whale hunt"}, "never the query's own language"


def test_a_restriction_with_another_core_translates_it_anew(isolated_config, monkeypatch):
    c = collections_mod.default_collection()
    _dominant(c)
    calls = _fake_mt(monkeypatch, 0.0)
    monkeypatch.setattr(llm, "language_restriction",
                        lambda q: llm.Reading(["de"], "whale hunt", "en"))
    p = language_plan.plan("whale hunt, German books only", [c], True)
    assert p.only == ("de",) and p.translations == {"de": "[de] whale hunt"}
    assert calls[-1] == ["de"] and len(calls) == 2, calls


@pytest.mark.parametrize("scope", ["main", "extended", "all"])
@pytest.mark.parametrize("ahead", [False, True])
def test_nothing_is_translated_into_a_language_no_selected_collection_holds(
        isolated_config, monkeypatch, scope, ahead):
    """Operator, 2026-12-12: "Translate only into languages the selected
    collections hold" — in every scope, through the translation model (asked
    beside the reading) or the chat model, and a restriction naming a
    language none holds asks for no translation at all."""
    c = collections_mod.default_collection()
    _dominant(c)
    held = {"en", "de", "fr", "hu", "la"}
    asked: list = []
    if ahead:
        calls = _fake_mt(monkeypatch, 0.0)
    else:
        calls = []
        monkeypatch.setattr(llm, "translate_query",
                            lambda q, langs: asked.append(sorted(langs)) or {l: q for l in langs})
    monkeypatch.setattr(llm, "language_restriction", lambda q: llm.Reading([], q, "it"))
    language_plan._cache.clear()
    p = language_plan.plan("la caccia alla balena", [c], True, every=scope)
    every_asked = {l for call in calls + asked for l in call}
    assert every_asked and every_asked <= held, every_asked
    assert set(p.translations) <= held
    monkeypatch.setattr(llm, "language_restriction",
                        lambda q: llm.Reading(["ja"], q, "it"))
    language_plan._cache.clear()
    before = len(calls + asked)
    p = language_plan.plan("la caccia alla balena, in giapponese", [c], True, every=scope)
    assert p.translations == {}, p.translations
    # the translation asked beside the reading went to held languages only,
    # and is dropped; no call is ever made for "ja"
    later = [l for call in (calls + asked)[before:] for l in call]
    assert "ja" not in later and set(later) <= held, later
    if not ahead:
        assert later == [], "the chat model's path asks nothing"


def test_a_paged_translator_is_not_run_beside_the_reading(isolated_config, monkeypatch):
    """München, 2026-12-12: MADLAD paged to host memory, run beside the chat
    model, slowed the reading 2.3 -> 6.3 s. Off the card it is asked after
    the reading, as before 0cfdbb29."""
    import time as time_
    from app import translate as mt
    c = collections_mod.default_collection()
    _dominant(c)
    calls = _fake_mt(monkeypatch, 0.0)
    monkeypatch.setattr(mt, "on_card", lambda: False)
    order: list[str] = []
    monkeypatch.setattr(llm, "language_restriction",
                        lambda q: time_.sleep(0.1) or order.append("read") or llm.Reading([], q, "fr"))
    real = mt.translate
    monkeypatch.setattr(mt, "translate", lambda items: order.append("translate") or real(items))
    p = language_plan.plan("la chasse à la baleine", [c], True)
    assert order == ["read", "translate"] and calls == [["de", "en"]]
    assert set(p.translations) == {"de", "en"}


def test_on_card_reads_the_runner_against_the_rest(monkeypatch):
    from app import config, model_load, resident
    from app import translate as mt
    monkeypatch.setattr(config, "TRANSLATE_URL", "http://gpu:1")
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "madlad")
    gib = 1 << 30
    monkeypatch.setattr(resident, "rest_known", lambda server, model, mem: 7 * gib)
    monkeypatch.setattr(resident, "_memory_now", lambda: None)
    for held, want in ((7 * gib, True), (int(6.5 * gib), True), (int(2.8 * gib), False),
                       (int(1.5 * gib), False)):
        monkeypatch.setattr(model_load, "held_sizes", lambda s, a, h=held: {"madlad": (1, h)})
        assert mt.on_card() is want, held
    monkeypatch.setattr(model_load, "held_sizes", lambda s, a: None)
    assert mt.on_card() is False, "not told: not on the card"
    monkeypatch.setattr(model_load, "held_sizes", lambda s, a: {"madlad": (1, 7 * gib)})
    monkeypatch.setattr(resident, "rest_known", lambda server, model, mem: None)
    assert mt.on_card() is False, "its rest unknown: not told"
