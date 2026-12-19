"""RAGE'S ORIGIN CLIENT: one steady, honest HTTP client per origin, for every
acquisition (operator, 2026-12-01: "A", then "Do it, as part of RAGE API").

The Met's API answered 403 after ~600-900 objects a round at 1.03 req/s, its
documented limit 80 req/s — as a bot protection scoring per client does —
while every file opened an httpx client of its own: a new connection, no
cookie kept (München, 2026-12-01). The rule, for every collection:

  * ONE CLIENT per scheme and host for the process (`client_for`), every
    transfer on it, large or small;
  * HTTP/1.1, ONE KEPT-ALIVE CONNECTION PER PARALLEL FETCH (operator,
    2026-12-04, "A"): httpx's pool keeps each connection between its
    requests (`KEEPALIVE_S`) and opens as many at once as the engine lets
    run — its endpoint slots: the collection's `[fetch] connections`, the
    node's per_endpoint, the origin's max_conns (app/transfer/pool.py). The
    pool sets NO BOUND OF ITS OWN (`LIMITS`): a second, hidden cap would make
    the setting a lie again, and a request over it would wait in httpx's
    pool and fail with PoolTimeout. Measured on the Met (München,
    2026-12-04, the worker image, 30 at once for 45 s): HTTP/1.1, 12.45 MB/s
    or more, first byte after 0.16 s; HTTP/2, which carried every request to
    a host on ONE connection from 12-01 to 12-04, 3.1 MB/s, first byte after
    5.3 s, and the server dropped the connection at 17 s. httpcore reads an
    HTTP/2 connection under one lock — one thread at the socket, ~21 queued
    in the worker's stack dumps — and the live Met ran at 1.25 MB/s, its 30
    "connections" being 30 streams of one connection.
    THE STANDARD NOT ADOPTED: HTTP/2 (RFC 9113) over several connections
    per origin. httpx keeps one HTTP/2 connection per origin and offers no
    pool of them; it would pay only where an origin limits connections
    rather than requests, which none of ours has been measured to do. `h2`
    stays installed (requirements.txt) to measure it again;
  * EXCEPT THE MET'S HOSTS (`HTTP2_ORIGINS`; the operator, 2026-12-05:
    "Restore the logic proven to work"): HTTP/2 there, as from 12-01 to
    12-04, its one connection multiplexing every request, and a BULK
    transfer (`bulk=True`: BULK_BYTES or more, a resumed file, a Range
    segment) on an HTTP/1.1 twin sharing its cookie jar. Measured
    (München): 2,400 of 2,400 objects answered at 0.5 a second, and ~2 h
    under the trial unrefused, on HTTP/2; on HTTP/1.1 with 4 images at once
    a unit, 0.33 objects a second (12-05, 09:48Z), the API's 0.5 a second
    bounding it either way;
  * its COOKIE JAR keeps what the origin sets — a protection's session
    cookies — and sends it back, as any browser does;
  * one honest product string (`user_agent()`): the project and its library,
    no personal details;
  * a REFUSAL (403, 429) is logged (`say_refused`) with the cookie names the
    answer sets and whether it reads as a protection's challenge, its body
    never logged — a challenge told apart from a plain refusal.

NOT done, and not to be: spreading requests over several addresses or
disguising the client. That would evade the origin's protection.

A client is NEVER CLOSED while the process runs: a client closed under a
thread still reading it is how EUR-Lex5.next's manifest was overwritten
(app/acquire/cellar.py, the SPARQL thread).
"""
from __future__ import annotations

import re
import threading
import time
from http.cookiejar import CookieJar
from urllib.parse import urlsplit

import httpx

from app.store import fetch_identity
from app.rage import h2_threads

#: the Met's one HTTP/2 connection is shared by the fetch threads: h2's
#: state serialized per connection (app/rage/h2_threads.py, 2026-12-17)
h2_threads.install()

#: Wikimedia's User-Agent policy (meta.wikimedia.org/wiki/Policy:User-Agent_policy)
#: answers 403 to a library's default; the Met's Imperva does too (2026-11-30).
#: A descriptive product string with a contact URL and the library under it.
def user_agent() -> str:
    """The User-Agent every request carries, resolved now (app/store/fetch_identity.py):
    a changed identity is in force at the next request, with no restart."""
    return fetch_identity.user_agent(f"httpx/{httpx.__version__}")

#: a transfer of this many bytes or more is BULK (the transport's word for a
#: large or resumed file); it rides the same client as every other request,
#: but on an HTTP/2 origin its HTTP/1.1 twin
BULK_BYTES = 8 * 2**20

#: how long a connection is kept idle for its next request: past a pacing
#: gap, not past an origin's own idle timeout by much (nginx's default 75 s)
KEEPALIVE_S = 30.0

#: no bound of the pool's own: the engine's endpoint slots are the bound
#: (module docstring); every connection that ran is kept alive
LIMITS = httpx.Limits(max_connections=None, max_keepalive_connections=None, keepalive_expiry=KEEPALIVE_S)

#: the origins on HTTP/2 (module docstring): the Met's API and its images
#: host (app/acquire/met.py API_URL, IMAGES_HOST), 12-01's logic restored
HTTP2_ORIGINS = frozenset({"https://collectionapi.metmuseum.org", "https://images.metmuseum.org"})

_clients: dict[str, httpx.Client] = {}       # origin (and origin + BULK_KEY) -> its client
_jars: dict[str, CookieJar] = {}             # an HTTP/2 origin -> the cookie jar its two clients share
_lock = threading.Lock()
BULK_KEY = "#bulk"


def _http2() -> bool:
    try:
        import h2  # noqa: F401 — httpx speaks HTTP/2 only with it
        return True
    except ImportError:
        return False


def client_for(url: str, *, bulk: bool = False) -> httpx.Client:
    """The process's one client for `url`'s scheme and host (case-folded):
    HTTP/1.1, a kept-alive connection per request running at once, its own
    cookie jar; `bulk` names a large or resumed transfer and is the same
    client. On an HTTP/2 origin (`HTTP2_ORIGINS`) the client is HTTP/2 and
    `bulk` its HTTP/1.1 twin, the same cookie jar (an
    `http.cookiejar.CookieJar` given to httpx is kept, not copied), as on
    every origin from 2026-12-01 to 12-04."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}".lower()
    h2_origin = origin in HTTP2_ORIGINS
    key = origin + (BULK_KEY if bulk and h2_origin else "")
    with _lock:
        c = _clients.get(key)
        if c is None:
            if h2_origin:
                jar = _jars.setdefault(origin, CookieJar())
                c = httpx.Client(follow_redirects=True, http2=_http2() and not bulk,
                                 cookies=jar)
            else:
                c = httpx.Client(follow_redirects=True, http2=False, limits=LIMITS)
            _clients[key] = c
        ua = user_agent()
        if c.headers.get("User-Agent") != ua:
            c.headers["User-Agent"] = ua        # the identity as it is now, on a kept client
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
