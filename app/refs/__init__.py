"""Reference source registry + shared entity resolver + refs.db access."""
import threading

from ..store import config
from .clinvar_mini import ClinvarMiniSource
from .eli import EliRefSource
from .eurlex import CitationResolver as EurlexCitationResolver, EurlexRefSource
from .eurovoc import EurovocSource
from .gnomad import GnomadConstraintSource
from .hgnc import HgncSource
from .homologene import HomologeneSource
from .legi import CitationResolver as LegiCitationResolver, LegiRefSource
from .neuris import CitationResolver as NeurisCitationResolver, NeurisRefSource
from .normattiva import CitationResolver, NormattivaRefSource
from .resolver import CompositeResolver, DictResolver
from .store import RefStore, connect, ensure_schema
from .tlio import TlioSource
from .wikidata import WikidataRefSource
from .wikisource_readings import WikisourceReadingsSource

REFS_REGISTRY = {
    "hgnc": HgncSource(),
    "clinvar-mini": ClinvarMiniSource(),
    "gnomad-constraint": GnomadConstraintSource(),
    "homologene": HomologeneSource(),
    # the `eli` namespace's one owner: routes `eli:<jurisdiction>:…` to the
    # source declaring that jurisdiction (app/refs/eli.py; legal-fr-de-eu.md §5.2)
    "eli-refs": EliRefSource(),
    # the Italian acts: `urn` and `akn` registered (05 §5.2), `eli:it:` held
    # for eli-refs; citations resolved by key (app/refs/normattiva.py; review §3.12)
    "normattiva-refs": NormattivaRefSource(),
    # the French texts: `legi`, `jorf` and `nor` registered, `eli:fr:` held
    # for eli-refs (none written: LEGI carries no ELI); citations resolved
    # by key (app/refs/legi.py; legal-fr-de-eu.md §2.5)
    "legi-refs": LegiRefSource(),
    # German federal law: `jurabk` registered, `eli:de:` held for eli-refs;
    # citations ("§ 823 Abs. 1 BGB") resolved by the synced abbreviations
    # (app/refs/neuris.py; legal-fr-de-eu.md §3.4)
    "neuris-refs": NeurisRefSource(),
    # the EU's acts: `celex` registered, `eli:eu:` held for eli-refs; the
    # citations of an EU act in any language held resolved by key
    # (app/refs/eurlex.py; legal-fr-de-eu.md §4.5)
    "eurlex-refs": EurlexRefSource(),
    # EuroVoc's and the Office's authority tables' labels of the concept ids
    # an EUR-Lex record carries (parser 4), by key, in the reader's language
    # (app/refs/eurovoc.py); yellow: synced only once its terms are acknowledged
    "eurovoc": EurovocSource(),
    # Wikidata's entity ids: the namespace `wikidata` (QIDs, PIDs) for the
    # wikidata collection's keys and wiki-gutenberg's mentions
    # (docs/notes/wikidata-build-plan.md §2)
    "wikidata-refs": WikidataRefSource(),
    # historical Italian: the readings of old forms, by the print year a
    # record states (app/refs/readings.py; app/ask/historical.py's reader):
    # spellings and their modern forms, both attested in Wikisource's
    # print-dated scan pages (green), and TLIO's glosses before 1400 (red,
    # synced only once its terms are acknowledged)
    "wikisource-readings": WikisourceReadingsSource(),
    "tlio": TlioSource(),
}

#: every registered resolver in turn; `expand` follows the declared links
#: whichever source owns the entity (app/refs/resolver.py)
RESOLVER = CompositeResolver((DictResolver(), CitationResolver(), LegiCitationResolver(),
                               NeurisCitationResolver(), EurlexCitationResolver()))


#: thread -> (the refs.db path it was opened on, the store). SQLite
#: connections are thread-affine, so this cannot be a plain module cache; and
#: the path is the key, never a name, because a test's refs.db comes and goes
#: with its DATA_DIR while the thread stays (CLAUDE.md: physical identity).
_local = threading.local()


def get_store() -> RefStore:
    """The global refs.db, with every registered source's schema ensured — so
    resolve()/expand() against an empty (never-synced) store just return [],
    which is exactly graceful degeneration.

    KEPT PER THREAD. This used to open a connection and run four
    `ensure_schema` passes on EVERY fts batch, inside the manifest's
    `BEGIN IMMEDIATE` — so every other writer of that manifest queued behind
    a connection being set up for a database that is read-mostly and usually
    empty. Measured on the node, 2026-09-22: 4.5 s of fixed cost per fts
    batch, of which this is a part (app/node/sizing.py fits the rest)."""
    path = config.refs_db_path()
    got = getattr(_local, "store", None)
    if got is not None and got[0] == str(path):
        return got[1]
    con = connect(path)
    schemas = []
    for source in REFS_REGISTRY.values():
        schema = source.schema()
        ensure_schema(con, schema)
        schemas.append(schema)
    store = RefStore(con, schemas)
    _local.store = (str(path), store)
    return store


_read_local = threading.local()


def read_store() -> RefStore:
    """refs.db READ-ONLY, for the parse pool's children: tagging a document
    only reads it, and eleven children each running `ensure_schema` would
    queue writes on a read-mostly database. The worker ensures the schema
    (`get_store`) before it sends a batch. Kept per thread, keyed on the
    path, as `get_store` is; a refs.db not there yet is `get_store`'s to make."""
    import sqlite3
    path = config.refs_db_path()
    got = getattr(_read_local, "store", None)
    if got is not None and got[0] == str(path):
        return got[1]
    if not path.is_file():
        return get_store()
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30, isolation_level=None,
                          check_same_thread=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=15000")
    store = RefStore(con, [source.schema() for source in REFS_REGISTRY.values()])
    _read_local.store = (str(path), store)
    return store
