"""The phone app (phone/; docs/07 §7.4, docs/notes/client-interfaces.md §9): it
calls the public API and nothing else, and its own logic works on the app
itself. What runs on a phone alone (phone/src/phone.ts, the screens) is not run
here."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ask import speaker, speech, transcribe, users
from tests import browser_support
from tests.test_debug_log_browser import served
from tests.test_places import munich
from tests.test_speaker import write_platform
from tests.test_public_api import _hit, _paths, _searches

PHONE = Path(__file__).resolve().parents[1] / "phone"
SOURCES = sorted((PHONE / "src").glob("*.ts*"))


def _node(*args: str, timeout: int = 90) -> str:
    """The TypeScript is run as it is: node takes the types off from 22.18 on."""
    if not browser_support.NODE:
        pytest.skip("no node in this image")
    version = subprocess.run([browser_support.NODE, "--version"], capture_output=True, text=True, timeout=20).stdout
    if tuple(int(n) for n in version.strip().lstrip("v").split(".")[:2]) < (22, 18):
        pytest.skip(f"node {version.strip()} does not run TypeScript")
    run = subprocess.run([browser_support.NODE, *args], cwd=PHONE, capture_output=True, text=True, timeout=timeout)
    assert run.returncode == 0, run.stdout + run.stderr
    return run.stdout


def test_every_address_the_app_names_is_public():
    paths = _paths()
    found = {a for f in SOURCES for a in re.findall(r"""['"`](/(?:api|v1|ask|admin)\b[^'"`?$\s]*)""", f.read_text(encoding="utf-8"))}
    assert len(found) >= 6, "the walk found too little"
    for address in found:
        route = address.rstrip("/")
        assert re.match(r"/(api|v1)/", route) and (route in paths or any(p.startswith(route + "/{") for p in paths)), address


def test_one_file_asks_the_node_and_nothing_writes_a_log():
    for f in SOURCES:
        text = f.read_text(encoding="utf-8")
        # the phone's fetch is named where the phone is, and called for node.ts
        assert f.name in ("node.ts", "phone.ts") or not re.search(r"\bfetch\(|XMLHttpRequest|WebSocket", text), f.name
        assert "console." not in text, f"{f.name}: a log may carry a key or a position"


def test_the_place_goes_to_the_node_alone_and_only_while_asked():
    """The phone's own geocoder would send it to Google. It is told by one
    request. With the screen locked it is read for the guide alone, under
    Android's own notification and with no "all the time" permission."""
    source = {f.name: f.read_text(encoding="utf-8") for f in SOURCES}
    assert not any("eocodeAsync" in t or "BackgroundPermission" in t for t in source.values())
    assert {n for n, t in source.items() if "expo-location" in t} == {"phone.ts"}
    assert {n for n, t in source.items() if ".places(" in t} == {"AskScreen.tsx"}
    assert "if (!now.current.here) return '';" in source["AskScreen.tsx"]
    assert {n for n, t in source.items() if "foregroundService" in t} == {"phone.ts"}
    assert "else await Location.stopLocationUpdatesAsync(GUIDE);" in source["phone.ts"], "an ended app is not followed"
    # where to goes to Google Maps at the reader's own press alone (operator, 2026-12-26: "add the Go with Google Maps button")
    assert {n for n, t in source.items() if "google.navigation" in t} == {"guidance.ts"}
    assert {n for n, t in source.items() if "inMaps(" in t} == {"GuidePanel.tsx"}
    assert source["GuidePanel.tsx"].count("inMaps(") == 1 and source["GuidePanel.tsx"].count("maps()") == 0 and source["GuidePanel.tsx"].count("press={maps}") == 1
    # what was told says where the reader has been: written by one file, sent by none
    assert {n for n, t in source.items() if "expo-file-system" in t} == {"phone.ts", "told.ts"}
    assert "node" not in re.sub(r"/\*.*?\*/", "", source["told.ts"], flags=re.S)
    android = json.loads((PHONE / "app.json").read_text(encoding="utf-8"))["expo"]["android"]
    assert not any("BACKGROUND" in p for p in android["permissions"]) and android["allowBackup"] is False


def test_what_the_car_shows_goes_to_the_car_alone():
    """The service is open to other apps, as Android Auto needs, and shows where
    the reader is: who connects is asked, nothing is logged or sent, and one
    Media3 is in the app. Its behaviour is tested beside it (gradle, CarTest)."""
    car = PHONE / "modules/car/android"
    kotlin = {f.name: f.read_text(encoding="utf-8") for f in (car / "src/main").rglob("*.kt")}
    assert set(kotlin) == {"Car.kt", "CarModule.kt", "CarService.kt", "GuidePlayer.kt", "EarService.kt", "Awake.kt", "MapPicture.kt", "Guidance.kt"}
    assert "if (!allowed(controller.packageName, controller.isTrusted)) MediaSession.ConnectionResult.reject()" in kotlin["CarService.kt"]
    for name, text in kotlin.items():
        assert not re.search(r"\bLog\.|println|java\.net|okhttp|https?://", text), name
    # what may be pressed there is what the app hears
    said = set(re.findall(r'(?:Car\.press|pressed)\((?:if \(playWhenReady\) )?"(\w+)"', kotlin["CarService.kt"] + kotlin["GuidePlayer.kt"] + kotlin["EarService.kt"])) | {"hold"}
    typed = re.search(r"command: ([^;]+);", (PHONE / "src/car.ts").read_text(encoding="utf-8")).group(1)
    assert said == set(re.findall(r"'(\w+)'", typed)) == {"go", "hold", "next", "more", "ask", "speak"}
    # the locked screen's service is this app's alone, holds no sound, and is there only with the guide
    manifest = (car / "src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android:name=".EarService" android:exported="false" android:foregroundServiceType="microphone"' in manifest
    assert not any(re.search(r"AudioRecord|MediaRecorder", t) for t in kotlin.values())
    phone = (PHONE / "src/phone.ts").read_text(encoding="utf-8")
    assert phone.count("car.ear(true)") == phone.count("remove: () => car.ear(false)") == 1
    ours = set(re.findall(r"androidx\.media3:[\w-]+:([\d.]+)", (car / "build.gradle").read_text(encoding="utf-8")))
    assert len(ours) == 1
    theirs = PHONE / "node_modules/expo-audio/android/build.gradle"
    if theirs.is_file():
        assert f'androidxMedia3Version = "{ours.pop()}"' in theirs.read_text(encoding="utf-8")


def test_the_packages_are_exact_and_from_the_registry():
    package = json.loads((PHONE / "package.json").read_text(encoding="utf-8"))
    for name, version in {**package["dependencies"], **package["devDependencies"]}.items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"{name} {version}"
    lock = json.loads((PHONE / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    for name, p in lock.items():
        if name and not p.get("inBundle"):
            assert p["resolved"].startswith("https://registry.npmjs.org/") and p["integrity"].startswith("sha512-"), name


def test_the_logic_alone():
    _node("--test", "test/core.test.ts")


def test_the_logic_on_the_app_itself(isolated_config, monkeypatch, tmp_path):
    if not (PHONE / "node_modules/react").is_dir():
        pytest.skip("the phone app's packages are not installed (npm ci in phone/)")
    from app.ask import condense
    from app.engines import llm
    from app.surfaces import api
    calls = _searches(monkeypatch, [_hit(1), _hit(2, text="Die FRAUENKIRCHE steht in München.")])
    munich(monkeypatch, tmp_path)
    turns: list = []
    langs: list = []
    styles: list = []
    monkeypatch.setattr(condense, "_ask", lambda t, q: turns.append(t) or json.dumps({"question": f"{q} in München"}))

    def stream(messages, temperature=0.3):
        yield "Captain Ahab hunts the white whale [1]. He dies "
        yield "in the attempt at the end [2]."
        return SimpleNamespace(whole=True)
    monkeypatch.setattr(llm, "chat_stream", stream)
    monkeypatch.setattr(api.retrieval, "build_answer_messages",
                        lambda q, r, answer_lang=None, **kw: langs.append(answer_lang) or styles.append(kw["style"]) or [{"role": "system", "content": "s"},
                                                               {"role": "user", "content": q}])
    clips: list[bytes] = []
    monkeypatch.setattr(transcribe, "transcribe", lambda audio, name, ctype, fields, *a, **kw: clips.append(audio) or transcribe.Answer(
        200, b'{"text": " who hunts the whale "}', "application/json", "off"))
    read: list[tuple] = []
    monkeypatch.setattr(speech, "synthesize_timed", lambda body, **kw: read.append((body["input"], kw["n"], kw["last"])) or (
        200, b"RIFF", "audio/wav", []))
    # the node knows a voice (tests/test_speaker.py is its own test)
    write_platform()
    monkeypatch.setattr(speaker, "identification", lambda owner=None: SimpleNamespace(
        hear=lambda frames: None, decided=lambda: speaker.Decision("heike")))
    users.add("heike")
    _, token = users.add("ada")
    with served(monkeypatch) as address:
        assert "ALL PASSED" in _node("test/real.ts", address, token)
    # the recording is the form the node's voice detection takes
    assert len(clips) == 2 and all(transcribe.pcm16_mono_16k(c) is not None for c in clips)
    assert read[:2] == [("Captain Ahab hunts the white whale [1].", 0, False), ("He dies in the attempt at the end [2].", 1, True)]
    # where the reader is came before the question, and the question was searched with it
    assert turns[0][-2]["content"].startswith("I am at Marienplatz, Altstadt, München.")
    assert calls[0][0] == "who hunts the whale in München"
    # the guide: each place a question of its own, no conversation before it, answered in the reader's language
    assert [c[0] for c in calls[2:]] == ["What is Marienplatz, Altstadt, München, and what is its history?",
                                         "What is Frauenkirche, Altstadt, München, and what is its history?"]
    assert langs == [None, None, "de"] and len(turns) == 2 and styles == ["answer", "answer", "tale"]
