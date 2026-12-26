"""`ask serve` (07 §7.3; 05 §5.4) — the three tools over the Model Context
Protocol: `louise_search`, `louise_lookup`, `louise_traverse`. Migration
step 11.

MCP is JSON-RPC 2.0 with a small vocabulary — `initialize`,
`notifications/initialized`, `ping`, `tools/list`, `tools/call` — so this
module speaks it directly, over stdio (one JSON object per line, as the
protocol's stdio transport frames it) and as a request handler the web
mounts (`POST /api/ask/mcp`). No client library and no server library:
the descriptions below are the routing (05 §5.4), the schemas are part of
the platform image, and a dependency would be one more thing to pin for
three functions.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable

from app.hold.codex import CodexError

PROTOCOL = "2025-06-18"
SERVER = {"name": "louise", "version": "0.1"}

TOOLS: list[dict[str, Any]] = [
    {"name": "louise_search",
     "description": "Semantic and exact-term search over the collections this peer holds: one "
                    "fused list per space (05 §5.1), each result naming its collection, snapshot, "
                    "record, chunk, trust level and producer (05 §5.3); facts from reference "
                    "sources beside the lists, never in them. Search the reader's own words first; when "
                    "what is asked for is not in the results, search again with the work's title and "
                    "author, a name, or other key terms. A result's `work_said` says what its own record "
                    "states the work is: a literary work's events are what it narrates, never historical "
                    "fact; a work of opinion or belief states its author's view, to be attributed; a "
                    "source's 'now' counts from its first publication, never from today.",
     "inputSchema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string"},
         "collections": {"type": "array", "items": {"type": "string"},
                         "description": "collection ids, id prefixes or local names; default: every "
                                        "collection held and usable"},
         "space": {"type": "string", "description": "a space_id (sha256:…): only the collections "
                                                    "embedded in that space. Not a collection's name: "
                                                    "name collections in `collections`"},
         "annotations": {"type": "array", "items": {"type": "string"},
                         "description": "the annotations collections consulted, by local name: their work "
                                        "claims group a work's editions into one hit and their claims come "
                                        "beside the hits (05 §5.3); default: every one held, [] none"},
         "filters": {"type": "object", "description": "{facet field: value | {not: value}}; a range "
                                                      "facet's value is FROM..TO, either end omitted "
                                                      "for open (2000.., ..1999)"},
         "kind": {"type": "string", "enum": ["auto", "facts", "literature", "all"], "default": "auto",
                  "description": "facts: no literary work (a novel, a poem, a play) among the results; "
                                 "literature: literary works only; all: every result; auto: decided "
                                 "from the query. The answer's kind_applied says which, left_out what "
                                 "it left out and why"},
         "search_in": {"type": "string", "enum": ["text", "images", "both"], "default": "text",
                       "description": "what the search looks in: the records' text; their images "
                                      "alone (each hit's matched_figure is the picture that found "
                                      "it); or both in one list"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10},
         "rerank_depth": {"type": "integer", "minimum": 1, "maximum": 300, "default": 50},
         "as_of": {"type": "string", "description": "YYYY-MM-DD: the snapshot current at that date"},
         "freshness": {"type": "boolean", "default": False},
         "versions": {"type": "boolean", "default": False,
                     "description": "true: the past versions of an EU act's article the query cites, "
                                    "fetched now from the origin where not held — at most a few, each "
                                    "bounded in time, every one not fetched named with its reason "
                                    "(the answer's `versions`)"},
         "history": {"type": "array", "items": {"type": "object", "required": ["role", "content"],
                                                "properties": {"role": {"enum": ["user", "assistant"]},
                                                               "content": {"type": "string"}}},
                     "description": "the conversation before the query, oldest first: a follow-up is "
                                    "rewritten to stand alone before it is searched (the answer's "
                                    "`searched_as`)"},
         "speed": {"type": "boolean", "default": False,
                   "description": "true: faster, older language not read with its period's help"},
         "quick": {"type": "boolean", "default": False,
                   "description": "true: the text leg searches the query's language and English only"},
         "mode": {"type": "string", "enum": ["hybrid", "fts", "dense", "catalog"], "default": "hybrid",
                  "description": "one leg alone (text, vectors, catalogue), or all"},
         "show_in": {"type": "string", "description": "ISO code: a work's one hit is shown in this "
                                                      "language where an edition in it was found"},
         "translate": {"type": "boolean", "default": False,
                       "description": "true: the query's translations into the languages held are "
                                      "searched too, as the Ask page searches"},
         "all_languages": {"type": ["boolean", "string"], "enum": [False, True, "main", "extended", "all"],
                           "default": False,
                           "description": "the language scope: main (default), extended (all but the very "
                                          "rare languages) or all; true is all"}}}},
    {"name": "louise_lookup",
     "description": "A fact by key from a reference source: one canonical id "
                    "(<namespace>:<id>, e.g. hgnc:1101), the row that owns it, every column, "
                    "and the source's version. Never ranked; an id with no row is unresolved.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}},
    {"name": "louise_traverse",
     "description": "The records reached from a record's uid or a canonical id along the "
                    "declared relations (05 §5.5), in both directions, `depth` hops deep; an "
                    "edge into another collection is resolved only against the collections named in "
                    "`resolve_in`, and otherwise reported unresolved, naming what it needs.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {
         "id": {"type": "string"},
         "relation": {"type": "string", "description": "one relation type, e.g. eli:amends"},
         "depth": {"type": "integer", "minimum": 1, "maximum": 6, "default": 1},
         "collection": {"type": "string", "description": "the collection whose edges to follow"},
         "resolve_in": {"type": "array", "items": {"type": "string"},
                        "description": "collections to resolve edges into other collections against"}}}},
]


#: TOOLS FOR A PERSON'S FILE, NOT FOR ROUTING (05 §5.4, amended 2026-11-11;
#: operator: the PDF "available through the other interfaces too"): offered
#: to MCP clients beside the three, never to Louise's own chat model, whose
#: tools are TOOLS (app/ask/chat.py `tool_specs`) — it answers, it does not file.
FILE_TOOLS: list[dict[str, Any]] = [
    {"name": "louise_pdf",
     "description": "A PDF of an answer for a person to keep: the question, the answer with its [n] "
                    "citations linked, and every reference with the link to its original source — "
                    "the hits as louise_search returned them (n, title, authors, lang, collection, "
                    "chapter, text, origin_url, chunk_id). Returned as an embedded resource "
                    "(application/pdf). Laid out on A4, or Letter.",
     "inputSchema": {"type": "object", "required": ["question", "answer", "references"], "properties": {
         "question": {"type": "string"},
         "answer": {"type": "string", "description": "markdown; [n] cites reference n"},
         "references": {"type": "array", "items": {"type": "object"},
                        "description": "the hits the answer used; [n] is a hit's `n`, else its place"},
         "answer_lang": {"type": "string", "description": "ISO code of the answer's language"},
         "paper": {"type": "string", "enum": ["a4", "letter"], "default": "a4"}}}},
]


def _file_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """`louise_pdf`'s result: a line that says what it is, and the PDF as an
    embedded resource (MCP's `resource` content with a base64 `blob`)."""
    import base64
    from app.ask import ask_pdf
    paper = str(args.get("paper") or "a4")
    if paper not in ask_pdf.PAPER:
        raise ValueError(f"paper is one of {', '.join(ask_pdf.PAPER)}")
    refs = args.get("references") or []
    if not isinstance(refs, list):
        raise ValueError("references is a list of hits")
    doc = ask_pdf.from_given(str(args.get("question") or ""), str(args.get("answer") or ""), refs,
                             paper=paper, answer_lang=args.get("answer_lang"))
    file, data = ask_pdf.make(doc, base_url=ask_pdf.node_base())
    said = {"file": file, "bytes": len(data), "references": len(doc.references), "paper": paper}
    return {"content": [{"type": "text", "text": json.dumps(said, ensure_ascii=False)},
                        {"type": "resource", "resource": {"uri": f"louise://pdf/{file}",
                                                          "mimeType": "application/pdf",
                                                          "blob": base64.b64encode(data).decode("ascii")}}],
            "isError": False}


def _turns(history: Any) -> list[dict[str, Any]] | None:
    """`history`, checked: a client's schema is not enforced here, and the key
    meant the EU act's past until 2026-12-26 (05 §5.4)."""
    from app.ask import condense, results
    if history is None:
        return None
    if not isinstance(history, list) or not all(isinstance(t, dict) for t in history):
        raise results.AskError(results.HISTORY_RENAMED)
    return history[-2 * condense.TURNS:]


def _call_tool(name: str, args: dict[str, Any]) -> Any:
    from app.ask import lookup, results, traverse
    if name == "louise_search":
        return results.search(args["query"], collections=args.get("collections"), space=args.get("space"),
                              filters=args.get("filters"), limit=int(args.get("limit") or results.DEFAULT_LIMIT),
                              rerank_depth=int(args.get("rerank_depth") or results.DEFAULT_DEPTH),
                              as_of=args.get("as_of"), freshness=bool(args.get("freshness")),
                              translate=bool(args.get("translate")), all_languages=_scope(args.get("all_languages")),
                              annotations=args.get("annotations"), versions=bool(args.get("versions")),
                              history=_turns(args.get("history")), speed=bool(args.get("speed")),
                              quick=bool(args.get("quick")), mode=str(args.get("mode") or "hybrid"),
                              show_in=args.get("show_in"), kind=str(args.get("kind") or "auto"),
                              search_in=str(args.get("search_in") or "text"))
    if name == "louise_lookup":
        return lookup.lookup(str(args["id"]))
    if name == "louise_traverse":
        return traverse.traverse(str(args["id"]), relation=args.get("relation"),
                                 depth=int(args.get("depth") or 1), collection=args.get("collection"),
                                 resolve_in=args.get("resolve_in"))
    raise KeyError(name)


def traced(who: str, admin: bool) -> Callable[[str, dict[str, Any]], Any]:
    """`_call_tool`, an admin's calls traced for timing and quality
    (app/ask/query_trace.py): one line per tool call, its result kept."""
    from app.ask import query_trace

    def call(name: str, args: dict[str, Any]) -> Any:
        q = str(args.get("query") or args.get("id") or args.get("question") or json.dumps(args, default=str))
        return query_trace.run(f"mcp:{name}", who, admin, q, _call_tool, name, args)
    return call


def handle(message: dict[str, Any], *, call: Callable[[str, dict[str, Any]], Any] = _call_tool
           ) -> dict[str, Any] | None:
    """One JSON-RPC request → its response, or None for a notification."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, -32600, "a JSON-RPC 2.0 request")
    method, rid, params = message.get("method"), message.get("id"), message.get("params") or {}
    if method is None:
        return _error(rid, -32600, "a request names a method")
    if rid is None and method.startswith("notifications/"):
        return None
    if method == "initialize":
        from app.ask import skill
        return _result(rid, {"protocolVersion": PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": SERVER,
                             # the skill's own text (app/ask/skill.py): a client that
                             # installs no skill still gets how to use the tools
                             "instructions": skill.body()})
    if method == "ping":
        return _result(rid, {})
    if method == "tools/list":
        return _result(rid, {"tools": TOOLS + FILE_TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(rid, -32602, "arguments is an object")
        if name in {t["name"] for t in FILE_TOOLS}:
            try:
                return _result(rid, _file_tool(str(name), args))
            except Exception as e:   # noqa: BLE001 — a failure is an answer, not a dropped connection
                return _result(rid, {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
                                     "isError": True})
        try:
            out = call(str(name), args)
        except KeyError:
            return _error(rid, -32602, f"unknown tool {name!r}; tools/list names "
                                      f"{len(TOOLS) + len(FILE_TOOLS)}")
        except CodexError as e:
            return _result(rid, {"content": [{"type": "text", "text": str(e)}], "isError": True,
                                 "exit": getattr(e, "exit_code", 2)})
        except Exception as e:   # noqa: BLE001 — a failure is an answer, not a dropped connection
            return _result(rid, {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
                                 "isError": True})
        return _result(rid, {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False,
                                                                              sort_keys=True)}],
                             "structuredContent": out, "isError": False})
    return _error(rid, -32601, f"method {method!r} is not one this server speaks")


def _result(rid, result) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _error(rid, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def serve_stdio(inp=None, out=None, *, call: Callable[[str, dict[str, Any]], Any] | None = None) -> int:
    """`ask serve`: one JSON object per line in, one per line out, until
    the input ends. Needs nothing but what is held (07 §7.3). Only the node's
    operator runs it, so its calls are an admin's, traced (`traced`)."""
    call = call or traced("cli:ask serve", True)
    inp = inp or sys.stdin
    out = out or sys.stdout
    for line in inp:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response = _error(None, -32700, "not JSON")
        else:
            response = handle(message, call=call)
        if response is not None:
            out.write(json.dumps(response, ensure_ascii=False) + "\n")
            out.flush()
    # the last calls' traces written before the process ends (their samplers
    # are daemon threads)
    from app.ask import query_trace
    query_trace.flush()
    return 0


def _scope(value):
    """The MCP tool's `all_languages`: a bool, or a scope's name."""
    return value if value in ("main", "extended", "all") else bool(value)
