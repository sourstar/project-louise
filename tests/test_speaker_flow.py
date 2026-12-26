"""The voiceprint's GUIDED FLOW (docs/notes/speechbrain-stt-and-speaker-id.md
§3.3 item 3; operator, 2026-12-10: "the interface to make your voice
fingerprint is shit"): the texts it reads from, for every language the Ask
page offers, the consent each language's sha256 accepts, a refusal naming its
recording, and the page itself in a real browser
(tests/browser/ask_voiceprint_flow.js)."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ask import speaker, speaker_enrol, speaker_texts
from app.surfaces import web
from app.surfaces.api import app
from tests import browser_support

LANGS = [code for code, *_ in web.RESULT_LANGUAGES]


def test_every_language_the_page_offers_has_a_consent_and_five_sentences():
    assert sorted(speaker_texts.CONSENT) == sorted(LANGS)
    assert sorted(speaker_texts.SENTENCES) == sorted(speaker_texts.COMPANION) == sorted(LANGS)
    for lang in LANGS:
        said = speaker_texts.SENTENCES[lang]
        assert len(said) == 5 and len(set(said)) == 5, lang
        for s in said:
            assert not re.search(r"\d", s), f"{lang}: no numbers — {s}"
            assert not re.search(r"\b[A-Z]{2,}\b", s), f"{lang}: no abbreviations — {s}"
            # about 7-10 s aloud: ~15-25 words, or ~25-50 characters of Chinese or Japanese
            lo, hi = (25, 60) if lang in ("zh", "ja") else (40, 160)
            assert lo <= len(s) <= hi, f"{lang}: about 7-10 s aloud — {s}"
        for consent in (speaker_texts.CONSENT[lang], speaker_texts.COMPANION[lang]):
            ends = re.findall(r"[.!?。？！](?:\s|$)|[。？！]", consent)
            assert 1 <= len(ends) <= 3, f"{lang}: at most three short sentences"


def test_each_languages_consent_is_accepted_by_its_own_sha256():
    shas = {c["sha256"] for c in speaker.consents().values()}
    assert len(shas) == len(LANGS), "each language's text has its own sha256"
    assert all(speaker.consent_accepted(s) for s in shas)
    assert speaker.consent_accepted(speaker.consent_sha256()), "English, the default"
    assert not speaker.consent_accepted("0" * 64) and not speaker.consent_accepted("")


def test_a_refusal_names_its_recording(monkeypatch):
    e = speaker_enrol.EnrolRefused("recording 2 does not sound like the others", clip=2)
    assert (e.clip, e.more, str(e)) == (2, False, "recording 2 does not sound like the others")


pytestmark_browser = pytest.mark.skipif(not browser_support.available(), reason=browser_support.REASON)
SCRIPT = Path(__file__).parent / "browser" / "ask_voiceprint_flow.js"


@pytestmark_browser
def test_the_flow_in_a_browser(isolated_config, tmp_path, monkeypatch):
    monkeypatch.setattr(web, "_speaker_offered", lambda request: True)
    page = TestClient(app).get("/ask").text
    assert "voiceprint.js" in page
    (tmp_path / "ask.html").write_text(page, encoding="utf-8")
    # the page's own stylesheet: a `display` in it once beat [hidden]
    (tmp_path / "admin.css").write_text(
        (Path(web.__file__).parents[1] / "static" / "admin.css").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "voiceprint.js").write_text(
        (Path(web.__file__).parents[1] / "static" / "voiceprint.js").read_text(encoding="utf-8"), encoding="utf-8")
    run = subprocess.run([browser_support.NODE, str(SCRIPT), str(tmp_path)], capture_output=True,
                         text=True, timeout=300, env=browser_support.env())
    report = run.stdout + run.stderr
    assert run.returncode == 0 and "ALL PASSED" in run.stdout, report
    assert "FAIL" not in run.stdout, report
