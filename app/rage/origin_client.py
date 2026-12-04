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
(app/acquire/cellar.py, the SPARQL thread).
"""
from __future__ import annotations

import re
import threading
import time
from urllib.parse import urlsplit

import httpx

#: Wikimedia's User-Agent policy (meta.wikimedia.org/wiki/Policy:User-Agent_policy)
#: answers 403 to a library's default; the Met's Imperva does too (2026-11-30).
#: A descriptive product string with a contact URL and the library under it.
USER_AGENT = (f"louise-rag/0.1 (+https://github.com/sourstar/project-louise) "
              f"httpx/{httpx.__version__}")

#: a transfer of this many bytes or more is BULK (the transport's word for a
#: large or resumed file); it rides the same client as every other request
BULK_BYTES = 8 * 2**20

#: how long a connection is kept idle for its next request: past a pacing
#: gap, not past an origin's own idle timeout by much (nginx's default 75 s)
KEEPALIVE_S = 30.0

#: no bound of the pool's own: the engine's endpoint slots are the bound
#: (module docstring); every connection that ran is kept alive
LIMITS = httpx.Limits(max_connections=None, max_keepalive_connections=None, keepalive_expiry=KEEPALIVE_S)

_clients: dict[str, httpx.Client] = {}       # origin -> its client
_lock = threading.Lock()


def client_for(url: str, *, bulk: bool = False) -> httpx.Client:
    """The process's one client for `url`'s scheme and host (case-folded):
    HTTP/1.1, a kept-alive connection per request running at once, its own
    cookie jar. `bulk` names a large or resumed transfer and is the same
    client: until 2026-12-04 it was an HTTP/1.1 twin of an HTTP/2 client."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}".lower()
    with _lock:
        c = _clients.get(origin)
        if c is None:
            c = httpx.Client(follow_redirects=True, http2=False, limits=LIMITS,
                             headers={"User-Agent": USER_AGENT})
            _clients[origin] = c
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
