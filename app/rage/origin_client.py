"""RAGE'S ORIGIN CLIENT: one steady, honest HTTP client per origin, for every
acquisition (operator, 2026-12-01: "A", then "Do it, as part of RAGE API").

The Met's API answered 403 after ~600-900 objects a round at 1.03 req/s, its
documented limit 80 req/s — as a bot protection scoring per client does —
while every file opened an httpx client of its own: a new connection, no
cookie kept (München, 2026-12-01). The rule, for every collection:

  * ONE CLIENT per scheme and host for the process (`client_for`): its
    connections reused (keep-alive), HTTP/2 where the origin offers it (the
    `h2` package: one connection, requests multiplexed; HTTP/1.1 otherwise);
  * BULK TRANSFERS ride HTTP/1.1 (`bulk=True`: a file of BULK_BYTES or more,
    a resumed one, a Range segment), on a second client of the same origin
    that shares its cookie jar. HTTP/2 multiplexes every request to a host
    over ONE connection, framed by the pure-Python `h2` (16 KiB DATA frames):
    the engine's segmented download (several Range requests, several
    connections) would fold into one, and a multi-GB dump pay Python's
    framing per frame. Many small requests are what HTTP/2 is for (the
    Met's objects); a bulk file's speed is measured on HTTP/1.1 today, and
    moves to HTTP/2 only once measured there;
  * its COOKIE JAR keeps what the origin sets — a protection's session
    cookies — and sends it back, as any browser does;
  * one honest product string (`USER_AGENT`): the project and its library,
    no personal details;
  * a REFUSAL (403, 429) is logged (`say_refused`) with the cookie names the
    answer sets and whether it reads as a protection's challenge, its body
    never logged — a challenge told apart from a plain refusal.

NOT done, and not to be: spreading requests over several addresses or
disguising the client. That would evade the origin's protection.

A client is NEVER CLOSED while the process runs: a client closed under a
thread still reading it is how EUR-Lex5.next's manifest was overwritten
(app/acquire/cellar.py, the SPARQL thread). Its pool's limits are httpx's.
"""
from __future__ import annotations

import re
import threading
import time
from http.cookiejar import CookieJar
from urllib.parse import urlsplit

import httpx

#: Wikimedia's User-Agent policy (meta.wikimedia.org/wiki/Policy:User-Agent_policy)
#: answers 403 to a library's default; the Met's Imperva does too (2026-11-30).
#: A descriptive product string with a contact URL and the library under it.
USER_AGENT = (f"louise-rag/0.1 (+https://github.com/sourstar/project-louise) "
              f"httpx/{httpx.__version__}")

#: a transfer of this many bytes or more is BULK: HTTP/1.1
BULK_BYTES = 8 * 2**20

_clients: dict[str, httpx.Client] = {}       # origin (and origin + BULK_KEY) -> its client
_jars: dict[str, CookieJar] = {}             # origin -> the cookie jar its two clients share
_lock = threading.Lock()
BULK_KEY = "#bulk"


def _http2() -> bool:
    try:
        import h2  # noqa: F401 — httpx speaks HTTP/2 only with it
        return True
    except ImportError:
        return False


def client_for(url: str, *, bulk: bool = False) -> httpx.Client:
    """The process's one client for `url`'s scheme and host (case-folded);
    `bulk`: its HTTP/1.1 twin for a large transfer, the same cookie jar (an
    `http.cookiejar.CookieJar` given to httpx is kept, not copied)."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}".lower()
    key = origin + (BULK_KEY if bulk else "")
    with _lock:
        c = _clients.get(key)
        if c is None:
            jar = _jars.setdefault(origin, CookieJar())
            c = httpx.Client(follow_redirects=True, http2=_http2() and not bulk,
                             headers={"User-Agent": USER_AGENT}, cookies=jar)
            _clients[key] = c
        return c


#: what a bot protection's answer carries, read from its headers, its
#: cookies and the first bytes of its body (never logged)
_CHALLENGE = re.compile(r"incapsula|imperva|_incap_|cf-chl|challenge-platform|captcha|akamai|bm_sz|"
                        r"request unsuccessful", re.I)


def say_refused(url: str, r: httpx.Response, peek: bytes = b"") -> str:
    """A log line at a refusal (403, 429): the status, the names of the
    cookies the answer sets, and whether it reads as a protection's
    challenge. Returned too."""
    host = urlsplit(url).netloc
    names = sorted({c.split("=", 1)[0].strip() for c in r.headers.get_list("set-cookie") if "=" in c})
    seen = " ".join(f"{k}: {v}" for k, v in r.headers.items()
                    if k.lower() in ("server", "x-cdn", "x-iinfo", "cf-ray", "x-akamai-transformed"))
    marker = _CHALLENGE.search(seen + " " + " ".join(names) + " " + peek[:4096].decode("latin-1"))
    line = (f"{time.strftime('%H:%M:%S')} [{host} refused] {r.status_code}: sets cookie(s) "
            f"{', '.join(names) or 'none'}; " + (f"a protection's challenge ({marker.group(0)})" if marker
                                                 else "no challenge marker"))
    print(line, flush=True)
    return line
