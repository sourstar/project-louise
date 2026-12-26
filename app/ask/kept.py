"""ONE QUESTION, ONE SEARCH (München, 2026-10-22, measured on the node: the
page's search 21.9 s, then /v1 searched again, 10.5 s of it the same
retrieval and rerank). A search's result is kept here a few minutes under a
random id, `search_id` (05 §5.3); the answer asked for next names the id and
is written from these hits, so its [n] are the hits shown by construction.
In app/surfaces/web.py until 2026-12-26, when `/api/ask/search` began to keep
its own."""
from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict

from app.engines import collections as collections_mod

_SEARCHES: "OrderedDict[str, tuple[float, str, dict, str]]" = OrderedDict()
_SEARCHES_MAX = 64
SEARCH_TTL_S = 600.0
_searches_lock = threading.Lock()


def _looker() -> str:
    """Who a kept result was made for, as far as hiding goes (07 §7.8
    `hidden`): one made for an admin may hold what another reader may not see."""
    from app.ask import viewing
    return "all" if viewing.sees_all(viewing.current()) else "reader"


def keep_search(query: str, result: dict) -> str:
    sid = secrets.token_urlsafe(16)
    with _searches_lock:
        _SEARCHES[sid] = (time.time(), query, result, _looker())
        while len(_SEARCHES) > _SEARCHES_MAX:
            _SEARCHES.popitem(last=False)
    return sid


def kept_search(sid: str | None, query: str) -> dict | None:
    """The result kept for this id and this very question, or None (gone,
    expired, another question): then the answer searches, as before."""
    if not sid:
        return None
    with _searches_lock:
        got = _SEARCHES.get(sid)
    if got is None or time.time() - got[0] > SEARCH_TTL_S or got[1] != query:
        return None
    if got[3] == "all" and _looker() != "all" and collections_mod.hidden_names_here():
        # an admin's result may hold what this reader may not see (07 §7.8
        # `hidden`): never their answer while anything is hidden from them
        return None
    return got[2]
