"""THE VOICEPRINTS: one enrolled reader's voice vector each (docs/notes/
speechbrain-stt-and-speaker-id.md §3.3 items 2 and 4; operator, 2026-12-09:
"Build step 2").

A voiceprint is biometric data (GDPR Art. 9; voice-greeting-and-speaker-id.md
§2.4), taken only with its reader's consent. So it is kept apart from
everything that travels or is shown:

- one file per account, `<LOUISE_ROOT>/state/voiceprints/<name>.json`, mode
  0600 in a 0700 directory, written whole and renamed (invariant 2);
- never in users.toml (desired state the Users tab shows and an operator
  copies), never in SQLite, a log, a bundle, a SHARD, a peer exchange or an
  API answer: `status` says only whether one exists and when it was made;
- keyed on the encoder's MODEL NAME (`encoder`): vectors of two encoders do
  not compare, so a voiceprint of another encoder is never compared, and its
  reader is asked to enrol again. Keyed on the NAME only: a speaker model
  whose file is replaced under the same name is not detected, so whoever
  swaps it names it anew, or runs `louise user voiceprint <name> --forget`
  for each voiceprint.

A COMPANION (operator, 2026-12-26, "B"): somebody with no account, who gave
their voice on a reader's phone, by a consent text of their own. Kept under
that reader's account, `state/voiceprints/companions/<account>/<id>.json`,
the id made from the name (no name in a path or an address); compared with
that account's questions alone, never another's, and named in no log. Deleted
one by one on the phone, and all with the account.

Deleted by its reader (`DELETE /ask/voiceprint`), by the operator (`louise
user voiceprint <name> --forget`), with its account (`users.remove`) and, at
each start, by `sweep` where the account is gone. `users.revoke` keeps it:
the account stays, and a reissued token finds it.

STANDARD NOT ADOPTED, written down (CLAUDE.md): a biometric template store
(ISO/IEC 19794 data interchange, or a vector database such as LocalAI's own
pgvector store, "a tracked future enhancement") would pay for thousands of
enrolments. A household node holds at most ten vectors of 256 floats, and a
file per account is what deletion with the account needs; LocalAI's own
registry is not used — it is in memory and global, and "registered names
disappear when LocalAI restarts".
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from app.store import config

FILE_MODE = 0o600
DIR_MODE = 0o700
#: how many companions one account keeps: a household's ten cosines, not a crowd's
COMPANIONS_MAX = 10
COMPANION_NAME_MAX = 40


class VoiceprintError(ValueError):
    """A voiceprint that cannot be read or written; the message names why."""


@dataclass(frozen=True)
class Voiceprint:
    name: str
    #: the speaker encoder's model name (`[models] speaker`) the vector is in
    encoder: str
    dim: int
    #: L2-normalised; never in a repr, a log or an answer
    vector: tuple[float, ...] = field(repr=False)
    clips: int = 0
    #: seconds of speech enrolled, after the VAD
    seconds: float = 0.0
    enrolled_at: str = ""
    #: when consent was given and the sha256 of the text shown, as a licence ack is kept
    consent_at: str = ""
    consent_sha256: str = ""
    #: the account a companion is kept by; "" where `name` is an account itself
    owner: str = ""

    @property
    def label(self) -> str:
        """As a log may name it: a companion never by name."""
        return f"a companion of {self.owner}" if self.owner else self.name

    def as_file(self) -> dict:
        return {**({"owner": self.owner} if self.owner else {}),
                "name": self.name, "encoder": self.encoder, "dim": self.dim, "vector": list(self.vector),
                "clips": self.clips, "seconds": round(self.seconds, 2), "enrolled_at": self.enrolled_at,
                "consent": {"at": self.consent_at, "sha256": self.consent_sha256}}


def directory() -> Path:
    return config.louise_root() / "state" / "voiceprints"


def path(name: str) -> Path:
    """The file of account `name`; a name users.toml could not hold is refused
    (never a path outside the directory)."""
    from app.ask import users
    if not users.NAME.fullmatch(name or ""):
        raise VoiceprintError(f"{name!r} is not an account name")
    return directory() / f"{name}.json"


def as_said(name: str) -> str:
    """A name as two spellings of it are compared: "anna.rossi" is "Anna Rossi"."""
    return " ".join(re.sub(r"[._-]+", " ", unicodedata.normalize("NFC", name)).split()).casefold()


def companion_name(raw: str) -> str:
    """A companion's name as typed, in one line; refused where it is none."""
    said = " ".join(unicodedata.normalize("NFC", raw or "").split())
    if not as_said(said) or len(said) > COMPANION_NAME_MAX or not said.isprintable():
        raise VoiceprintError(f"a name is 1 to {COMPANION_NAME_MAX} letters")
    return said


def companion_id(name: str) -> str:
    return hashlib.sha256(as_said(name).encode("utf-8")).hexdigest()[:16]


def _companions_of(owner: str) -> Path:
    path(owner)                             # an account's name, or refused
    return directory() / "companions" / owner


def _file(vp: Voiceprint) -> Path:
    return _companions_of(vp.owner) / f"{companion_id(vp.name)}.json" if vp.owner else path(vp.name)


def _parse(raw: bytes, name: str) -> Voiceprint:
    try:
        d = json.loads(raw)
        vec = tuple(float(x) for x in d["vector"])
        consent = d.get("consent") or {}
        vp = Voiceprint(name=str(d["name"]), encoder=str(d["encoder"]), dim=int(d["dim"]), vector=vec,
                        clips=int(d.get("clips") or 0), seconds=float(d.get("seconds") or 0.0),
                        enrolled_at=str(d.get("enrolled_at") or ""), consent_at=str(consent.get("at") or ""),
                        consent_sha256=str(consent.get("sha256") or ""), owner=str(d.get("owner") or ""))
    except (ValueError, KeyError, TypeError) as e:
        raise VoiceprintError(f"the voiceprint of {name} does not read ({type(e).__name__})") from None
    if vp.name != name or vp.dim != len(vec) or not vec or not all(math.isfinite(x) for x in vec):
        raise VoiceprintError(f"the voiceprint of {name} does not read (its fields disagree)")
    return vp


def load(name: str) -> Voiceprint | None:
    """Account `name`'s voiceprint; None where it has none or it does not read
    (an unreadable one is never compared: "unknown", never a wrong name)."""
    try:
        raw = path(name).read_bytes()
    except (OSError, VoiceprintError):
        return None
    try:
        return _parse(raw, name)
    except VoiceprintError:
        return None


def exists(name: str) -> bool:
    try:
        return path(name).is_file()
    except VoiceprintError:
        return False


def save(vp: Voiceprint) -> None:
    """Written whole: a sibling created 0600, synced, renamed over the file."""
    p = _file(vp)
    p.parent.mkdir(parents=True, exist_ok=True)
    for d in (p.parent, *(p.parents[1:3] if vp.owner else ())):
        try:
            os.chmod(d, DIR_MODE)
        except OSError:
            pass
    # the process AND the thread: two enrolments of one account in one process do not share it
    tmp = p.with_name(f".{p.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(vp.as_file(), separators=(",", ":")).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, FILE_MODE)            # whatever the umask did
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def forget(name: str) -> bool:
    """Account `name`'s voiceprint deleted; whether there was one."""
    try:
        path(name).unlink()
        return True
    except FileNotFoundError:
        return False
    except VoiceprintError:
        return False


def companions(owner: str | None) -> list[Voiceprint]:
    """Every companion of account `owner` whose voiceprint reads, by name."""
    try:
        files = sorted(_companions_of(owner or "").glob("*.json"))
    except (OSError, VoiceprintError):
        return []
    got = []
    for p in files:
        if p.name.startswith("."):
            continue
        try:
            raw = p.read_bytes()
            vp = _parse(raw, str(json.loads(raw).get("name")))
        except (OSError, ValueError, AttributeError):
            continue                        # never compared: "unknown", never a wrong name
        if vp.owner == owner and companion_id(vp.name) == p.stem:
            got.append(vp)
    return sorted(got, key=lambda vp: as_said(vp.name))


def companions_status(owner: str | None, encoder: str | None = None) -> list[dict]:
    """What the account that keeps them is told: never a vector."""
    return [{"id": companion_id(vp.name), "name": vp.name, "enrolled_at": vp.enrolled_at or None,
             "again": bool(encoder) and vp.encoder != encoder} for vp in companions(owner)]


def forget_companion(owner: str, id: str) -> bool:
    """One companion of `owner` deleted; whether there was one."""
    if not re.fullmatch(r"[0-9a-f]{16}", id or ""):
        return False
    try:
        (_companions_of(owner) / f"{id}.json").unlink()
        return True
    except (FileNotFoundError, VoiceprintError):
        return False


def forget_companions(owner: str) -> int:
    """All of them, a file that does not read included; how many."""
    try:
        d = _companions_of(owner)
        files = list(d.iterdir())
    except (OSError, VoiceprintError):
        return 0
    for p in files:
        p.unlink(missing_ok=True)
    try:
        d.rmdir()
    except OSError:
        pass                                # one written meanwhile: the next start's sweep
    return sum(p.suffix == ".json" for p in files)


def _keepers() -> list[str]:
    try:
        return sorted(p.name for p in (directory() / "companions").iterdir() if p.is_dir())
    except OSError:
        return []


def names() -> list[str]:
    """The accounts that have a voiceprint file, by name."""
    try:
        return sorted(p.stem for p in directory().glob("*.json") if not p.name.startswith("."))
    except OSError:
        return []


def every() -> list[Voiceprint]:
    """Every voiceprint that reads."""
    return [vp for vp in (load(n) for n in names()) if vp is not None]


def status(name: str | None, encoder: str | None = None) -> dict:
    """What may be said of a voiceprint (§3.3 item 2: whether one exists and
    when it was made), and whether its reader must enrol again because the
    node's encoder is another — never its vector."""
    vp = load(name) if name else None
    if vp is None:
        return {"enrolled": bool(name) and exists(name), "enrolled_at": None, "again": False}
    return {"enrolled": True, "enrolled_at": vp.enrolled_at or None,
            "again": bool(encoder) and vp.encoder != encoder}


def sweep(accounts: set[str]) -> list[str]:
    """At each start: every voiceprint whose account is gone deleted, and its
    account's name said (never its vector). The caller passes the accounts
    users.toml holds, and passes nothing at all where that file does not
    read: an unread file is never taken for "nobody"."""
    gone = []
    for n in names():
        if n not in accounts and forget(n):
            gone.append(n)
            print(f"voiceprint of {n} deleted: the account is gone", flush=True)
    for n in _keepers():
        if n not in accounts:
            forget_companions(n)
            gone += [n] if n not in gone else []
            print(f"voiceprints of the companions of {n} deleted: the account is gone", flush=True)
    return gone
