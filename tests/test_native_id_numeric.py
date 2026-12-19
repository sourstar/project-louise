"""Every registered plugin's native id is an INTEGER, numeric order.

09 §9.3 names two orders, "numeric" and "bytes", but the platform reads a
native id as an integer in ~40 places: the records build (`pack/build.py
_record_of`), the layers (`app/format/layers.py`), the vector table's `book_id`
(int64, app/engines/embeddings.py). The Louvre declared "bytes" with the ark as its id
(`cl010000780`) and its first demo build skipped every one of 713 rows on
`int(native_id)` — "0 records in 0 shard(s)", exit 0 (München, 2026-12-12).

So a plugin declares "numeric" until those sites honour "bytes"; one that
needs a string id maps it to an integer, as the Louvre maps its ark
(app/acquire/louvre.py `native_id_of`)."""
from __future__ import annotations

from app.engines.collections import PLUGIN_REGISTRY


def test_every_registered_plugin_declares_a_numeric_native_id():
    wrong = {name: getattr(p, "native_id_order", None) for name, p in PLUGIN_REGISTRY.items()
             if getattr(p, "native_id_order", None) != "numeric"}
    assert not wrong, f"the platform reads a native id as an integer; these declare otherwise: {wrong}"
