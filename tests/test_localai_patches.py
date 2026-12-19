"""The LocalAI patches we carry, held to the one list of LocalAI action
items (deploy/localai/patches/, docs/notes/localai-bugs.md; migration-plan
step 15).

Operator, 2026-10-03: every LocalAI patch is noted in the same file as its
defects, so that the LocalAI team's action items are in one place. A patch
that is in the series but not in that file is one the operator never files;
a patch named there but missing here is one the image never applies.

Operator, 2026-12-19: "The goal of the backend is to have one version that
we carry on". `series` is the ONE engine series (LocalAI v5.2.0): every
engine patch in v520/engine is in it, each once, and a new one is appended
there. The v5.0.1 series it replaced (P1-P8 of the action items) is kept as
the record staged/engine-v501.series.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
ENGINE = PATCHES / "v520" / "engine"
ACTIONS = (ROOT / "docs" / "notes" / "localai-bugs.md").read_text(encoding="utf-8")
#: the engine's first patch is the server's: GET /system lists the load options (P1), one mail in both trees
SHARED = "v520/server/0001-feat-system-list-the-options-each-loaded-model-was-g.patch"


def _series() -> tuple[str, list[str]]:
    lines = [line.strip() for line in (PATCHES / "series").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    head, *names = lines
    kind, _, base = head.partition(" ")
    assert kind == "base" and re.fullmatch(r"[0-9a-f]{40}", base), \
        "the series starts with the full commit the patches apply to"
    return base, names


def _one_series_section() -> str:
    start = ACTIONS.index("## The one engine series")
    end = ACTIONS.index("\n## ", start + 1)
    return ACTIONS[start:end]


def test_the_series_and_the_directory_hold_the_same_patches():
    _, names = _series()
    assert names, "an empty series is a deleted directory"
    assert len(set(names)) == len(names)
    assert names[0] == SHARED
    assert set(names[1:]) == {f"v520/engine/{p.name}" for p in ENGINE.glob("*.patch")}, \
        "a patch in the directory and not in the series is never applied"
    numbers = sorted(int(Path(n).name[:4]) for n in names)
    assert numbers == list(range(1, len(names) + 1)), "one number each, none missing"


#: committed with their own commit's hash and no Assisted-by trailer, and inside the deployed engines
#: (bec12474de55, 771df3f8b1a0, 3f11fb921e1b), whose names are digests of these very bytes: the trailer and
#: the zero hash are written when they are filed upstream, not here, so that this repo still rebuilds those names
DEPLOYED_AS_COMMITTED = ("0061-", "0062-", "0063-")


def test_every_patch_is_a_mail_git_am_applies():
    for name in _series()[1]:
        text = (PATCHES / name).read_text(encoding="utf-8")
        if not Path(name).name.startswith(DEPLOYED_AS_COMMITTED):
            assert text.startswith("From 0000000000000000000000000000000000000000 "), name
        assert re.search(r"^Subject: \[PATCH( \d+/\d+)?\] \S", text, re.M), name
        assert re.search(r"^diff --git ", text, re.M), name


def test_no_patch_signs_off_for_a_human_or_credits_a_model_as_co_author():
    """LocalAI's policy for AI-assisted work (.agents/ai-coding-assistants.md):
    the DCO is certified by the human who submits, never by an agent."""
    for name in _series()[1]:
        text = (PATCHES / name).read_text(encoding="utf-8")
        message = text[:text.index("\n---\n")]
        assert not re.search(r"^Signed-off-by:", message, re.M | re.I), name
        assert not re.search(r"^Co-Authored-By:", message, re.M | re.I), name
        if not Path(name).name.startswith(DEPLOYED_AS_COMMITTED):
            assert re.search(r"^Assisted-by: ", message, re.M), name


def test_every_patch_is_an_action_item_with_its_base_and_its_file():
    base, names = _series()
    section = _one_series_section()
    assert base in section, "the base commit the patches apply to is named beside them"
    for name in names:
        row = re.search(rf"^\| `{Path(name).name[:4]}` `{re.escape(Path(name).name)}` \|.*$", section, re.M)
        assert row, f"{name} is in the action items' table with its file"
    assert section.count("\n| `0") == len(names), "a row whose patch is not carried"


def test_every_inner_llama_cpp_patch_has_its_own_number():
    """Two inner patches with one number apply in name order and hide each other in
    every list (0055 and 0063 both took 1053 on their own branches until 2026-12-19)."""
    files: set[str] = set()
    for name in _series()[1]:           # the tree after the series: new files in, renamed and deleted ones out
        text = (PATCHES / name).read_text(encoding="utf-8")
        for block in re.split(r"^(?=diff --git )", text, flags=re.M)[1:]:
            m = re.match(r"diff --git a/(\S+) b/(\S+)", block)
            old, new = (p.rsplit("/", 1)[-1] for p in m.groups())
            if not m.group(2).startswith("backend/cpp/llama-cpp/patches/"):
                continue
            if re.search(r"^deleted file mode", block, re.M):
                files.discard(old)
            else:
                files.discard(old)
                files.add(new)
    files = {f for f in files if re.match(r"\d{4}-", f)}
    inner = [f[:4] for f in files]
    assert len(inner) == len(set(inner)), sorted(f for f in files if inner.count(f[:4]) > 1)
