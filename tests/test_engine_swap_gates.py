"""The gates of an engine swap are derived from the collections' TOMLs, never a fixed list
(deploy/engine-swap/gates.py; architecture, 2026-11-29, after the swap to 2730aa92d06d left five
Nemotron collections ungated on the new run), and there is ONE gate per embedder, never one per
collection (operator, 2026-12-05/06)."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("engine_swap_gates", ROOT / "deploy" / "engine-swap" / "gates.py")
gates = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gates)


def _toml(d: Path, name: str, embed: str | None, query: str | None = None) -> None:
    lines = ['title = "x"', "", "[encoder]"]   # the keys live in [encoder], as on the node
    if embed:
        lines.append(f'embed_model = "{embed}"')
    if query:
        lines.append(f'query_model = "{query}"')
    (d / f"{name}.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _runs(p: Path, rows: dict[str, str]) -> Path:
    p.write_text("".join(f"{m} {r} sha256:0000\n" for m, r in rows.items()), encoding="utf-8")
    return p


@pytest.fixture
def node(tmp_path):
    cfg = tmp_path / "collections"; cfg.mkdir()
    _toml(cfg, "wikidata", "vega-nemotron", "vega-nemotron")
    _toml(cfg, "Normattiva", "vega-nemotron", "vega-nemotron")       # the one the fixed list missed
    _toml(cfg, "gutenberg", "vega-qwen4b", "vega-qwen4b")
    _toml(cfg, "pubmed", "vega-medcpt-article", "vega-medcpt-query")
    _toml(cfg, "NoEncoder", None)
    (cfg / "Normattiva-DAR.toml.bak").write_text('embed_model = "vega-dar"\n', encoding="utf-8")  # not held
    before = _runs(tmp_path / "before.txt", {"vega-nemotron": "sha256:635eb87f", "vega-qwen4b": "sha256:a7fa9138",
                                             "vega-medcpt-article": "sha256:3a43a720", "vega-medcpt-query": "sha256:5285dd37"})
    after = _runs(tmp_path / "after.txt", {"vega-nemotron": "sha256:f1710e58", "vega-qwen4b": "sha256:a7fa9138",
                                           "vega-medcpt-article": "sha256:3a43a720", "vega-medcpt-query": "sha256:971e4509"})
    return tmp_path, cfg, before, after


def test_each_embedder_whose_run_moved_is_gated_once_never_per_collection(node):
    """The gate is per embedder (operator, 2026-12-05/06): two collections on vega-nemotron give ONE gate."""
    _, cfg, before, after = node
    got = gates.gate_list(cfg, gates.read_runs(before), gates.read_runs(after))
    assert got == ["vega-medcpt-query", "vega-nemotron"]
    assert len(got) == len(set(got))


def test_list_prints_one_embedder_per_line(node, capsys):
    _, cfg, before, after = node
    assert gates.main(["list", "--config", str(cfg), "--before", str(before), "--after", str(after)]) == 0
    assert capsys.readouterr().out.split() == ["vega-medcpt-query", "vega-nemotron"]


def test_a_backup_file_or_a_collection_without_an_encoder_is_never_gated(node):
    _, cfg, before, after = node
    got = gates.gate_list(cfg, gates.read_runs(before), gates.read_runs(after))
    assert "vega-dar" not in got and None not in got


def test_a_collection_without_a_statement_for_its_new_run_fails_the_pass(node, tmp_path):
    _, cfg, _, after = node
    data = tmp_path / "data"
    for name, prefix in (("wikidata", "f1710e58"), ("Normattiva", "635eb87f"), ("gutenberg", "a7fa9138"),
                         ("pubmed", "3a43a720")):
        cal = data / name / "state" / "calibration"; cal.mkdir(parents=True)
        (cal / f"document-{prefix}000000000000.json").write_text("{}", encoding="utf-8")
    # Normattiva: no statement for Nemotron's new run; pubmed: none for its moved query run
    assert gates.missing(cfg, data, gates.read_runs(after)) == ["Normattiva", "pubmed:query"]
    assert gates.main(["missing", "--config", str(cfg), "--data", str(data), "--after", str(after)]) == 1


def test_an_asymmetric_space_s_query_side_needs_its_own_statement(node, tmp_path):
    """pubmed's query run moved (medcpt-query 5285dd37 -> 971e4509) while its document run did not: a document
    statement alone does not pass it (03 §3.6 (3))."""
    _, cfg, _, after = node
    data = tmp_path / "data"
    for name, prefix in (("wikidata", "f1710e58"), ("Normattiva", "f1710e58"), ("gutenberg", "a7fa9138"),
                         ("pubmed", "3a43a720")):
        cal = data / name / "state" / "calibration"; cal.mkdir(parents=True)
        (cal / f"document-{prefix}000000000000.json").write_text("{}", encoding="utf-8")
    assert gates.missing(cfg, data, gates.read_runs(after)) == ["pubmed:query"]
    (data / "pubmed" / "state" / "calibration" / "query-971e4509aaaaaaaa.json").write_text("{}", encoding="utf-8")
    assert gates.missing(cfg, data, gates.read_runs(after)) == []
