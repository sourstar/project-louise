"""tools/measure/park_http.py — parking's rows on a card, through LocalAI's HTTP
alone (docs/notes/parking-step-2.md §8).

The tool is what says "it holds" for the two halves together, so its verdicts
are held here against a stand-in LocalAI that speaks the shapes staged 0027
answers with: a run that parks and returns the same bytes passes; one whose
vectors move, whose record stays "parked", whose refusal is not a deferral, or
whose busy model is parked anyway FAILS; and a run that showed nothing says
NOT RUN instead of passing."""
import hashlib
import importlib.util
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.vega import tag as vtag

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("park_http", ROOT / "tools" / "measure" / "park_http.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

MIB = 1 << 20


class StandIn:
    """a LocalAI with one model that parks, as staged 0027 answers"""

    def __init__(self) -> None:
        self.parks_flag = True          # the model's file says `park: true`
        self.state = "loaded"
        self.floor = 12 << 30
        self.settings = {"memory_reclaimer_enabled": False, "park_host_floor_bytes": 0, "threads": 8}
        self.settings["park_host_floor_bytes"] = self.floor
        self.park_size = 575 * MIB
        self.held = 896 * MIB           # what the process holds of the device when loaded
        self.refuse_returns = 0         # the next N returns are refused
        self.refusal_status = 503       # ... with this status
        self.corrupt_after = None       # after this many returns the vectors change
        self.stuck_parked = False       # the record stays "parked" after a return
        self.park_answer = None         # (status, type): what the park answers instead of parking
        self.park_while_busy = False    # the defect: a busy model is parked
        self.slow = 0.0                 # seconds a request of more than sixteen sentences takes
        self.settle = 0.0               # a park within this long of a request is 409 model_busy, as the real server's
        self.last_request = 0.0
        self.running = 0
        self.returns = 0
        # the ENGINE's own counts, as LocalAI's /backend/monitor gives its backend's Status
        self.n_parks = self.n_unparks = self.n_no_room = 0
        self.monitor = "counts"         # "sampled": LocalAI's fallback for a backend without Status; "none": no route
        self.reload_at = None           # this return FAILS and is paid as a load: a new process, the counts at 0
        self.uncounted_park = False     # the server says parked, the engine counted nothing
        # BEHIND VEGA'S WRAPPER: an input without a tag is refused; each item gets a receipt naming the run;
        # the wrapper counts its calls and the contexts created (one at the load, one a return)
        self.vega = False
        self.run = "sha256:" + "ab" * 32
        self.receipt_items: dict[str, dict] = {}
        self.w_calls, self.w_created, self.w_canary_failed = 0, 1, 0
        self.second_run_at = None       # from this return on the wrapper states ANOTHER run
        self.w_restart_at = None        # at this return the WRAPPER's counts start again (a new wrapper process)
        self.no_context_created = False # the wrapper counts no context for a return
        self.vega_paths: list[tuple[str, dict]] = []
        # `beside`: a chat model that streams its answer, a token every `chat_step` s, beside the copy
        self.chat_step = 0.003
        self.chat_len = 400             # tokens before it stops on its own
        self.copy_pid, self.chat_pid = 4711, 5150
        self.chat_running = False
        self.parked_during_chat = False
        self.chat_breaks_on_park = False    # the fault: a park beside the decode ends its stream with an error
        self.chat_moves_on_park = False     # ... or changes its text
        self.chat_dies_on_park = False      # ... or takes its process down (a new process answers)
        self.calls: list[str] = []
        self.headers: list[dict] = []
        self.lock = threading.Lock()

    def vector(self, text: str) -> list[float]:
        salt = "moved" if self.corrupt_after is not None and self.returns >= self.corrupt_after else ""
        h = hashlib.sha256((text + salt).encode()).digest()
        return [b / 255.0 for b in h[:8]]

    def row(self) -> dict:
        row = {"id": "copy", "backend": "louise-sycl-f16-llama-cpp-ed93e3c1b2e2-stack",
               "process": {"pid": self.copy_pid}}
        if self.parks_flag:
            row["parks"] = True
            row["state"] = self.state
        parked = self.state == "parked"
        row["size_vram"] = self.held - self.park_size if parked else self.held
        if parked and self.parks_flag:
            row["parked"] = {"size_host": self.park_size, "size_vram_needed": self.park_size, "since": "2026-11-26T08:00:00Z"}
        return row


@pytest.fixture
def localai():
    stand_in = StandIn()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):   # quiet
            pass

        def _answer(self, status: int, body: object, headers: dict | None = None) -> None:
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _error(self, status: int, kind: str, message: str, headers: dict | None = None) -> None:
            self._answer(status, {"error": {"code": status, "type": kind, "message": f'model "copy": {message}'}}, headers)

        def do_GET(self):
            stand_in.calls.append(f"GET {self.path}")
            stand_in.headers.append(dict(self.headers))
            if self.path == "/system":
                self._answer(200, {"backends": [], "loaded_models": [
                    stand_in.row(), {"id": "another", "size_vram": 5},
                    {"id": "chat", "size_vram": 20 << 30, "process": {"pid": stand_in.chat_pid}}]})
            elif self.path == "/api/settings":
                self._answer(200, stand_in.settings)
            elif self.path.startswith("/vega/"):
                stand_in.vega_paths.append((self.path, dict(self.headers)))
                if self.path == "/vega/keeps":
                    return self._answer(200, {"buckets": [], "runs": [
                        {"run_id": "sha256:" + "00" * 32, "calls": 7, "created": 7, "canary_failed": 0},
                        {"run_id": stand_in.run, "on_demand": True, "calls": stand_in.w_calls,
                         "created": stand_in.w_created, "canary_failed": stand_in.w_canary_failed}]})
                ids = self.path.split("ids=")[1].split(",")
                self._answer(200, {"receipts": [stand_in.receipt_items[i] for i in ids if i in stand_in.receipt_items]})
            elif self.path == "/backend/monitor?model=copy" and stand_in.monitor == "counts":
                parked = stand_in.state == "parked"
                self._answer(200, {"state": 2, "memory": {"total": 1208184832, "breakdown": {
                    "no_room": stand_in.n_no_room, "park_size": stand_in.park_size, "parked": int(parked),
                    "parked_host": stand_in.park_size if parked else 0, "parks": stand_in.n_parks,
                    "rss": 110960640, "unparks": stand_in.n_unparks}}})
            elif self.path == "/backend/monitor?model=copy" and stand_in.monitor == "sampled":
                self._answer(200, {"state": -1, "memory": {"total": 1208184832, "breakdown": {"gopsutil-RSS": 110960640}}})
            elif self.path.startswith("/backend/monitor?model=") and stand_in.monitor != "none":
                self._answer(500, {"error": {"code": 500, "message": "backend nobody is not currently loaded", "type": ""}})
            else:
                self._answer(404, {"error": {"code": 404, "message": "Resource not found"}})

        def _stream(self, body: dict) -> None:
            """the chat model's answer as LocalAI streams it (server-sent events), a token at a time"""
            n = min(int(body.get("max_tokens") or 16), stand_in.chat_len)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            stand_in.chat_running, stand_in.parked_during_chat = True, False
            try:
                for i in range(n):
                    time.sleep(stand_in.chat_step)
                    if stand_in.parked_during_chat and stand_in.chat_breaks_on_park:
                        self.wfile.write(b'data: {"error": {"code": 500, "message": "device lost"}}\n\n')
                        return
                    word = f"x{i} " if stand_in.parked_during_chat and stand_in.chat_moves_on_park else f"w{i} "
                    chunk = {"choices": [{"index": 0, "delta": {"content": word}, "finish_reason": None}]}
                    self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                    self.wfile.flush()
                end = {"choices": [{"index": 0, "delta": {}, "finish_reason": "length" if n < stand_in.chat_len else "stop"}]}
                self.wfile.write(b"data: " + json.dumps(end).encode() + b"\n\ndata: [DONE]\n\n")
            finally:
                stand_in.chat_running = False

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
            stand_in.calls.append(f"POST {self.path}")
            if self.path == "/api/settings":
                stand_in.settings = body
                stand_in.floor = body.get("park_host_floor_bytes", 0)
                return self._answer(200, {"success": True})
            if self.path == "/backend/park":
                if stand_in.park_answer:
                    return self._error(stand_in.park_answer[0], stand_in.park_answer[1], "not parked")
                if stand_in.running and not stand_in.park_while_busy:
                    return self._error(409, "model_busy", "model is busy")
                if time.monotonic() - stand_in.last_request < stand_in.settle:
                    return self._error(409, "model_busy", "its last request was a moment ago")
                if stand_in.floor == 0:
                    return self._error(412, "parking_off", "parking is off: no host memory floor is set")
                if stand_in.state != "parked" and not stand_in.uncounted_park:
                    stand_in.n_parks += 1
                if stand_in.chat_running:
                    stand_in.parked_during_chat = True
                    if stand_in.chat_dies_on_park:
                        stand_in.chat_pid += 1
                stand_in.state = "parked"
                return self._answer(200, {"message": "model parked", "parked": stand_in.row()["parked"]})
            if self.path == "/v1/chat/completions":
                return self._stream(body)
            if self.path in ("/backend/load", "/v1/embeddings"):
                if stand_in.state == "parked":
                    with stand_in.lock:
                        if stand_in.refuse_returns > 0:
                            stand_in.refuse_returns -= 1
                            stand_in.n_no_room += 1
                            return self._error(stand_in.refusal_status, "no_room_on_device",
                                               "the weights cannot come back to the device now", {"Retry-After": "2"})
                        stand_in.returns += 1
                        if stand_in.returns == stand_in.reload_at:
                            stand_in.n_parks = stand_in.n_unparks = stand_in.n_no_room = 0
                        else:
                            stand_in.n_unparks += 1
                        if stand_in.returns == stand_in.w_restart_at:
                            stand_in.w_calls, stand_in.w_created = 0, 1
                        elif not stand_in.no_context_created:
                            stand_in.w_created += 1
                        if stand_in.returns == stand_in.second_run_at:
                            stand_in.run = "sha256:" + "cd" * 32
                        if not stand_in.stuck_parked:
                            stand_in.state = "loaded"
                if self.path == "/backend/load":
                    return self._answer(200, {"loaded": ["copy"], "message": "model loaded"})
                texts = body["input"]
                if stand_in.vega:
                    # the wrapper: no input without a tag; the tag stripped; a receipt for each item
                    if not all(isinstance(x, str) and x.startswith(vtag.MARK) for x in texts):
                        return self._answer(500, {"error": {"code": 500, "type": "", "message":
                                                            "rpc error: code = InvalidArgument desc = VeGa: an input "
                                                            "without a VeGa tag: every input to a vega- model is tagged"}})
                    parsed = [vtag.parse_window(x) for x in texts]
                    for tid, _form, content, _window in parsed:
                        stand_in.receipt_items[tid] = {"id": tid, "run_id": stand_in.run, "input_digest": "sha256:" + "11" * 32,
                                                       "vector_digest": "sha256:" + "22" * 32}
                    texts = [content for _tid, _form, content, _window in parsed]
                    stand_in.w_calls += len(texts)
                with stand_in.lock:
                    stand_in.running += 1
                try:
                    if len(texts) > 16 and stand_in.slow:
                        time.sleep(stand_in.slow)
                    return self._answer(200, {"data": [{"embedding": stand_in.vector(t)} for t in texts]})
                finally:
                    with stand_in.lock:
                        stand_in.running -= 1
                        stand_in.last_request = time.monotonic()
            self._answer(404, {"error": {"code": 404, "message": "Resource not found"}})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield stand_in, tool.Server(f"http://127.0.0.1:{httpd.server_address[1]}")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_cycles_that_park_and_return_the_same_bytes_pass_and_say_what_each_took(localai):
    stand_in, server = localai
    passed, lines = tool.cycles(server, "copy", 5, "request")
    assert passed, "\n".join(lines)
    assert lines[0].startswith("before: parks, state 'loaded', size_vram 896 MiB")
    assert lines[-1].startswith("5 of 5 cycles: the same bytes; a park ")
    assert stand_in.calls.count("POST /backend/park") == 5 and "POST /backend/load" not in stand_in.calls
    assert lines[1] == "the engine's counts before: 0 parked, 0 back, 0 refused for room, on the device"
    assert lines[-3] == ("the engine's counts after: 5 parked, 5 back, 0 refused for room, on the device - "
                         "5 parks and 5 returns COUNTED, in the one process")
    assert stand_in.calls.count("GET /backend/monitor?model=copy") == 1 + 5 * 3 + 1
    cycle = lines[2]
    assert "575 MiB to the host" in cycle and "the process holds 321 MiB of the device, 575 MiB given back" in cycle
    assert "back by the request in" in cycle and cycle.endswith("vectors identical")


def test_a_park_asked_right_after_a_request_waits_the_second_out_and_says_so(localai):
    """The real server takes a model that answered a request under a second ago for busy. Found on it: a first
    cut of `cycles` asked once, and would have failed every cycle."""
    stand_in, server = localai
    stand_in.settle = 0.3
    passed, lines = tool.cycles(server, "copy", 2, "request")
    assert passed, "\n".join(lines)
    told = next(line for line in lines if line.startswith("each park was asked right after a request"))
    assert int(told.split("answered 409 model_busy ")[1].split()[0]) >= 2
    # and a model that stays busy past the tool's patience is a failure said as one, not a hang
    stand_in.settle = 60.0
    status, answer, _, busy_first = tool.park_when_idle(server, "copy", patience=0.3)
    assert status == 409 and tool.error_of(answer)[0] == "model_busy" and busy_first >= 1


def test_a_return_by_backend_load_is_asked_for_each_cycle(localai):
    stand_in, server = localai
    passed, lines = tool.cycles(server, "copy", 3, "load")
    assert passed, "\n".join(lines)
    assert stand_in.calls.count("POST /backend/load") == 3 and "back by /backend/load and a request" in lines[2]


def test_vectors_that_move_after_a_return_fail_the_run_at_that_cycle(localai):
    stand_in, server = localai
    stand_in.corrupt_after = 2
    passed, lines = tool.cycles(server, "copy", 5, "request")
    assert not passed
    assert "vectors DIFFERENT: " in lines[-2] and lines[-1] == "FAIL: cycle 2: the vectors are not the first ones"
    assert stand_in.calls.count("POST /backend/park") == 2, "it stops at the cycle that failed"


def test_a_record_that_stays_parked_after_the_return_fails(localai):
    stand_in, server = localai
    stand_in.stuck_parked = True
    passed, lines = tool.cycles(server, "copy", 3, "request")
    assert not passed and lines[-1] == "FAIL: cycle 1: the model is not listed loaded after its return"


def test_a_return_that_failed_and_was_paid_as_a_load_is_not_a_cycle(localai):
    """The hole the counts close: LocalAI answers the request that met a FAILED return from a new process, HTTP
    200, the same vectors, the model listed loaded. Without the engine's counts that read as a cycle (seen on
    LocalAI's real server with the CPU stand-in's failing return, 2026-11-26: 200 in 0.45 s, the counts at 0)."""
    stand_in, server = localai
    stand_in.reload_at = 3
    passed, lines = tool.cycles(server, "copy", 5, "request")
    assert not passed
    assert lines[-2].endswith("vectors identical"), "everything a caller sees says it worked"
    assert lines[-1] == ("FAIL: cycle 3: answered with the same bytes, but the engine's counts started again "
                         "(0 parked, 0 back, 0 refused for room, on the device; they were 3 parked, 2 back, "
                         "0 refused for room, away): another process answers - a return that FAILED and "
                         "was paid as a load is not a cycle")
    assert stand_in.calls.count("POST /backend/park") == 3, "it stops at the cycle that was not one"
    # and at the FIRST cycle, where the counts before it were 0 too (the case the real server showed)
    stand_in.reload_at, stand_in.state = stand_in.returns + 1, "loaded"
    passed, lines = tool.cycles(server, "copy", 5, "request")
    assert not passed and "FAIL: cycle 1: answered with the same bytes, but the engine's counts started again" in lines[-1]


def test_a_park_the_engine_did_not_count_fails_and_counts_that_cannot_be_read_are_not_run(localai):
    stand_in, server = localai
    stand_in.uncounted_park = True
    passed, lines = tool.cycles(server, "copy", 3, "request")
    assert not passed and lines[-1].startswith("FAIL: cycle 1: parked by its answer, but the engine counts 0 parked")
    # LocalAI's fallback for a backend that has no Status (a model that cannot park), and a server without the route
    for monitor in ("sampled", "none"):
        stand_in.uncounted_park, stand_in.state, stand_in.monitor = False, "loaded", monitor
        parks = stand_in.calls.count("POST /backend/park")
        passed, lines = tool.cycles(server, "copy", 3, "request")
        assert not passed and lines[-1].startswith("NOT RUN: the engine's counts cannot be read"), lines[-1]
        assert stand_in.calls.count("POST /backend/park") == parks, "nothing is parked where nothing can be counted"
    assert server.counts("nobody") is None


def test_a_park_that_is_refused_is_said_with_its_reason(localai):
    stand_in, server = localai
    stand_in.park_answer = (412, "host_memory_floor")
    passed, lines = tool.cycles(server, "copy", 3, "request")
    assert not passed and lines[-1].startswith("FAIL: cycle 1: the park answered HTTP 412 host_memory_floor")
    stand_in.park_answer = None
    stand_in.floor = 0
    passed, lines = tool.cycles(server, "copy", 3, "request")
    assert not passed and "HTTP 412 parking_off" in lines[-1]


def test_a_model_that_does_not_park_is_not_run_rather_than_passed(localai):
    stand_in, server = localai
    stand_in.parks_flag = False
    passed, lines = tool.cycles(server, "copy", 3, "request")
    assert not passed and lines[-1].startswith("NOT RUN: /system does not list it as a model that parks")
    assert "POST /backend/park" not in stand_in.calls
    passed, lines = tool.cycles(server, "nobody", 3, "request")
    assert not passed and "not listed" in lines[0]


def test_a_refused_return_is_a_deferral_that_leaves_the_model_parked(localai):
    stand_in, server = localai
    stand_in.refuse_returns = 2
    passed, lines = tool.refused(server, "copy")
    assert passed, "\n".join(lines)
    assert lines[1].startswith("request 1: HTTP 503 'no_room_on_device' Retry-After '2'") and "state 'parked'" in lines[1]
    assert lines[3].startswith("request 3: served, vectors identical") and "state 'loaded'" in lines[3]
    assert lines[-1] == "ok: 2 return(s) refused as a deferral, then served"
    # the engine counted them: two refusals for room, one return, in the process that parked
    assert lines[0].endswith("the engine's counts: 1 parked, 0 back, 0 refused for room, away")
    assert lines[-2] == "the engine's counts: 1 parked, 1 back, 2 refused for room, on the device"


def test_a_refusal_answered_as_a_fault_fails_and_none_refused_is_not_run(localai):
    stand_in, server = localai
    stand_in.refuse_returns, stand_in.refusal_status = 1, 500
    passed, lines = tool.refused(server, "copy")
    assert not passed and "<- NOT a deferral that leaves it parked" in lines[1] and lines[-1].startswith("FAIL")
    stand_in.refuse_returns, stand_in.refusal_status = 0, 503
    passed, lines = tool.refused(server, "copy")
    assert not passed and lines[-1].startswith("NOT RUN: no return was refused")


def test_a_park_asked_while_a_request_runs_is_409_and_the_model_is_still_there(localai):
    stand_in, server = localai
    stand_in.slow = 0.6
    passed, lines = tool.busy(server, "copy", sentences=64, lead=0.15)
    assert passed, "\n".join(lines)
    assert "(409, 'model_busy')" in lines[0] and lines[1] == "the request itself: HTTP 200, vectors identical"
    assert lines[-1].startswith("ok: a busy model is refused 409 model_busy")


def test_a_busy_model_that_is_parked_anyway_fails_and_a_request_too_short_is_not_run(localai):
    stand_in, server = localai
    stand_in.slow, stand_in.park_while_busy = 0.6, True
    passed, lines = tool.busy(server, "copy", sentences=64, lead=0.15)
    assert not passed and lines[-1].startswith("FAIL: a park asked while a request ran was not refused as busy")
    stand_in.slow, stand_in.park_while_busy, stand_in.state = 0.0, False, "loaded"
    passed, lines = tool.busy(server, "copy", sentences=32, lead=0.15)
    assert not passed and lines[-1].startswith("NOT RUN: the request ended within 0.15 s"), lines[-1]


def test_a_park_that_reaches_the_server_before_the_request_does_is_not_counted_against_it(localai):
    """Found writing these tests: with no lead the first park could arrive while the model was still idle,
    be rightly accepted, and the run called a failure.

    The lead gives that order on a quiet machine; on a loaded one 0.15 s gives none (a full suite beside
    others', 2026-12-26: `{(200, 'parked'): 1, (409, 'model_busy'): 29}`). So the first park is held here
    until the long request has reached the stand-in, the order the lead is there to give, and what is tested
    is the tool given that order, not the scheduler."""
    stand_in, server = localai
    stand_in.slow = 0.6

    class LeadGiven(tool.Server):
        first = True

        def park(self, model):
            if self.first:
                self.first = False
                deadline = time.monotonic() + 10.0
                while not stand_in.running and time.monotonic() < deadline:
                    time.sleep(0.005)
                assert stand_in.running, "the long request never reached the stand-in"
            return super().park(model)

    for _ in range(3):
        stand_in.state = "loaded"
        passed, lines = tool.busy(LeadGiven(server.base), "copy", sentences=64, lead=0.15)
        assert passed, "\n".join(lines)
        assert "(200, 'parked')" not in lines[0]


# ---- a model behind VeGa's wrapper (--vega, --receipts)

def test_a_model_behind_the_wrapper_takes_no_untagged_input_and_the_tagged_rows_pass(localai):
    stand_in, server = localai
    stand_in.vega = True
    passed, lines = tool.cycles(server, "copy", 2, "request")
    assert not passed and lines[-1].startswith("NOT RUN: the model does not answer: HTTP 500")
    assert "an input without a VeGa tag" in lines[-1]
    tagged = tool.Server(server.base, vega=True)
    passed, lines = tool.cycles(tagged, "copy", 3, "request")
    assert passed, "\n".join(lines)
    assert lines[-1].startswith("3 of 3 cycles: the same bytes"), "a fresh id on every input, the same vectors"
    assert len(tagged.last_ids) == 16 and len(stand_in.receipt_items) == 16 * 4
    assert not stand_in.vega_paths and "VeGa:" not in "\n".join(lines), "no receipts service given: none is asked"
    for verb in (tool.refused, tool.stop_parked):
        stand_in.refuse_returns = 1
        assert verb(tagged, "copy")[1], verb.__name__


def test_with_the_receipts_service_each_cycle_is_held_to_the_run_and_to_the_wrapper_s_count(localai):
    stand_in, server = localai
    stand_in.vega = True
    held = tool.Server(server.base, receipts=server.base)        # --receipts implies --vega
    passed, lines = tool.cycles(held, "copy", 3, "request")
    assert passed, "\n".join(lines)
    assert lines[2] == (f"VeGa: the sixteen receipts name one run, {stand_in.run}; the wrapper's count: "
                        "calls 16, created 1, canary_failed 0")
    cycle = lines[3]
    assert "the engine: 1 parked, 0 back, 0 refused for room, away -> 1 parked, 1 back, 0 refused for room, on the device" in cycle
    assert "receipts of run sha256:abababababababab..." in cycle
    assert "the wrapper: calls 16, created 1, canary_failed 0 -> calls 32, created 2, canary_failed 0" in cycle
    assert f"VeGa: ONE run through 3 returns, {stand_in.run}; the wrapper's count: calls 16, created 1, canary_failed 0 -> " \
           "calls 64, created 4, canary_failed 0" in lines
    # the key to LocalAI is LocalAI's: the receipts service is never sent it
    assert stand_in.vega_paths and all("Authorization" not in h for _path, h in stand_in.vega_paths)


def test_a_second_run_stated_at_a_return_fails_the_cycle(localai):
    stand_in, server = localai
    stand_in.vega, stand_in.second_run_at = True, 2
    passed, lines = tool.cycles(tool.Server(server.base, receipts=server.base), "copy", 4, "request")
    assert not passed and lines[-1].startswith(
        "FAIL: cycle 2: answered with the same bytes, but the receipts after the return name "
        "['sha256:cdcdcdcdcdcdcdcd...'], not the run of before the park")


def test_the_wrapper_s_counts_starting_again_fail_the_cycle_even_where_the_run_id_and_the_receipts_hold(localai):
    """parking-step-2.md §11, point 4: a failed return paid as a load keeps the run id and gives valid receipts."""
    stand_in, server = localai
    stand_in.vega, stand_in.w_restart_at = True, 2
    passed, lines = tool.cycles(tool.Server(server.base, receipts=server.base), "copy", 4, "request")
    assert not passed
    assert "the wrapper's counts started again (calls 16, created 1, canary_failed 0; they were calls 32, created 2, " \
           "canary_failed 0): another wrapper process answers" in lines[-1]
    # and a return for which the wrapper counted no context is not a return either
    stand_in.w_restart_at, stand_in.no_context_created, stand_in.state = None, True, "loaded"
    passed, lines = tool.cycles(tool.Server(server.base, receipts=server.base), "copy", 2, "request")
    assert not passed and "the wrapper counted no context created for the return's request" in lines[-1]


def test_receipts_that_are_not_there_are_not_run_rather_than_passed(localai):
    stand_in, server = localai
    stand_in.vega = True
    held = tool.Server(server.base, receipts=server.base)

    class Lost(dict):
        def __setitem__(self, key, value):          # the wrapper delivered nothing
            pass
    stand_in.receipt_items = Lost()
    passed, lines = tool.cycles(held, "copy", 2, "request")
    assert not passed and lines[-1].startswith("NOT RUN: the sixteen vectors do not carry receipts of ONE run: ['no receipt']")
    assert "POST /backend/park" not in stand_in.calls
    # a receipts service that does not answer is the same: nothing is certified on it
    gone = tool.Server(server.base, receipts="http://127.0.0.1:9")
    passed, lines = tool.cycles(gone, "copy", 2, "request")
    assert not passed and lines[-1].startswith("NOT RUN: the sixteen vectors do not carry receipts of ONE run")


def test_the_command_line_takes_vega_and_the_receipts_service(localai, capsys, monkeypatch):
    stand_in, server = localai
    stand_in.vega = True
    monkeypatch.setattr("sys.argv", ["park_http.py", "--receipts", server.base, "cycles", server.base, "copy", "-n", "2"])
    assert tool.main() == 0
    out = capsys.readouterr().out
    assert "VeGa: ONE run through 2 returns" in out and "2 of 2 cycles: the same bytes" in out
    monkeypatch.setattr("sys.argv", ["park_http.py", "cycles", server.base, "copy", "-n", "2"])
    assert tool.main() == 1 and "an input without a VeGa tag" in capsys.readouterr().out


def test_the_floor_is_written_with_the_whole_settings_object(localai):
    stand_in, server = localai
    before, after = server.set_floor(0)
    assert (before, after) == (12 << 30, 0)
    assert stand_in.settings == {"memory_reclaimer_enabled": False, "park_host_floor_bytes": 0, "threads": 8}, \
        "every other key written back as it was read"
    assert server.set_floor(8 << 30) == (0, 8 << 30)


def test_a_key_is_read_from_its_file_sent_as_a_bearer_and_never_printed(localai, tmp_path):
    stand_in, server = localai
    secret = tmp_path / "key"
    secret.write_text("sentinel-key-4f1c\n", encoding="utf-8")
    keyed = tool.Server(server.base, str(secret))
    passed, lines = tool.cycles(keyed, "copy", 1, "request")
    assert passed
    assert any(h.get("Authorization") == "Bearer sentinel-key-4f1c" for h in stand_in.headers)
    assert "sentinel-key-4f1c" not in "\n".join(lines) and "sentinel-key-4f1c" not in repr(keyed.base)


def test_the_shapes_are_the_real_server_s_as_they_were_read_off_it():
    """docs/notes/parking-step-2.md §8: the answers captured from LocalAI's own server with staged 0027, a real
    backend behind it. The stand-in above is only as good as these."""
    assert tool.MODELS_KEY == "loaded_models"
    note = (ROOT / "docs" / "notes" / "parking-step-2.md").read_text(encoding="utf-8")
    section = note[note.index("## 8. "):]
    for shape in ('{"backends":["llama-cpp-park"],"loaded_models":[]}',
                  '{"message":"model parked","parked":{"size_host":66547200,"size_vram_needed":66547200,"since":"',
                  '"type":"parking_off"', '"type":"model_not_loaded"', '"type":"cannot_park"',
                  '"type":"host_memory_floor"', '"type":"model_busy"', '`park_host_floor_bytes`'):
        assert shape in section, shape
    # the two answers that move with the park engine, seen on the real server before the node's pass
    assert "BOTH SEEN HERE FIRST" in section and '"code":"no_room_on_device","message":"Compute error:' in section
    assert "ended after 4 with NO `finish_reason`" in section


def test_the_counts_are_read_as_the_real_server_gave_them():
    """docs/notes/parking-step-2.md §10: GET /backend/monitor on LocalAI's real server, a real backend behind it."""
    assert tool.COUNT_KEYS == ("parks", "unparks", "no_room", "parked")
    note = (ROOT / "docs" / "notes" / "parking-step-2.md").read_text(encoding="utf-8")
    section = note[note.index("## 10. "):]
    for shape in ('{"state":2,"memory":{"total":1274732544,"breakdown":{"no_room":0,"park_size":66547200,"parked":1,'
                  '"parked_host":66547200,"parks":1,"rss":177532928,"unparks":0}}}',
                  "`GET /backend/monitor?model=<name>`", "| a FAILED return |"):
        assert shape in section, shape
    # the engine's words for them, in the live engine's patch
    patch = (ROOT / "deploy" / "localai" / "patches" / "staged" / "0023-llama-cpp-park-when-told.patch").read_text(encoding="utf-8")
    for line in ('(*memory->mutable_breakdown())["parks"]       = m.n_weights_park;',
                 '(*memory->mutable_breakdown())["unparks"]     = m.n_weights_unpark;',
                 '(*memory->mutable_breakdown())["no_room"]     = m.n_no_room;',
                 "The counts are of weights that LEFT and that came BACK, never of attempts"):
        assert line in patch, line


def test_what_it_reads_of_an_answer():
    assert tool.error_of({"error": {"type": "model_busy", "message": "m"}}) == ("model_busy", "m")
    assert tool.error_of("Resource not found")[0] == ""
    assert tool.describe(None) == "not listed"
    assert tool.describe({"id": "x", "size_vram": 5 * MIB}) == "listed, does not park (size_vram 5 MiB)"
    assert tool.describe({"parks": True, "state": "parked", "size_vram": MIB,
                          "parked": {"size_host": 2 * MIB, "since": "t"}}) == \
        "parks, state 'parked', size_vram 1 MiB, 2 MiB on the host since t"
    assert tool.digest([[0.5]]) == tool.digest([[0.5]]) != tool.digest([[0.25]])


def test_parks_beside_a_decode_pass_and_say_what_they_cost(localai):
    """architecture, 2026-12-10: "was parking an idle model ever measured while another model computes on the
    card?" - `beside` parks the copy while the chat model decodes, one park per answer, the return after it."""
    stand_in, server = localai
    passed, lines = tool.beside(server, "copy", "chat", 3, 120, 20)
    assert passed, "\n".join(lines)
    assert lines[0].startswith("before: copy parks, state 'loaded'") and "pid 4711" in lines[0] and "chat pid 5150" in lines[0]
    assert lines[1].startswith("alone 1: 120 tokens, ") and lines[2].startswith("alone 2: 120 tokens, ")
    assert lines[3] == "the two answers alone are the same text: held beside"
    rounds = [ln for ln in lines if ln.startswith("round ")]
    assert len(rounds) == 3
    for r in rounds:
        at = int(r.split("parked at token ")[1].split(" ")[0])
        assert 20 <= at < 120, r
        assert "text the same" in r and r.endswith("vectors identical")
    assert lines[-3].startswith("3 of 3 parks beside the decode: parked, counted, back with the same bytes, every "
                                "answer whole and the same text, both processes the same (pids 4711, 5150)")
    assert lines[-2].startswith("the cost: the decode ") and "against alone's longest" in lines[-2]
    assert "dmesg" in lines[-1]
    assert (stand_in.n_parks, stand_in.n_unparks) == (3, 3)
    assert stand_in.calls.count("POST /backend/park") == 3 and stand_in.calls.count("POST /v1/chat/completions") == 5


@pytest.mark.parametrize("fault, says", [
    ("chat_breaks_on_park", "FAIL: round 1: the answer during the park did not end normally"),
    ("chat_moves_on_park", "FAIL: round 1: the answer beside the park is not the answer alone"),
    ("chat_dies_on_park", "FAIL: round 1: a process changed: the copy's pid 4711 -> 4711, the chat's 5150 -> 5151"),
])
def test_a_decode_the_park_harms_fails(localai, fault, says):
    stand_in, server = localai
    setattr(stand_in, fault, True)
    passed, lines = tool.beside(server, "copy", "chat", 2, 120, 20)
    assert not passed and lines[-1].startswith(says), "\n".join(lines)


def test_a_park_that_comes_too_late_or_a_short_host_is_not_run_rather_than_failed(localai):
    stand_in, server = localai
    stand_in.chat_len = 10
    passed, lines = tool.beside(server, "copy", "chat", 2, 120, 20)
    assert not passed and lines[-1].startswith("NOT RUN: round 1: the answer ended after "), lines[-1]
    stand_in.chat_len = 400
    stand_in.park_answer = (412, "host_memory_floor")
    passed, lines = tool.beside(server, "copy", "chat", 2, 120, 20)
    assert not passed and lines[-1].startswith("NOT RUN: round 1: the park was refused 412 host_memory_floor"), lines[-1]
    passed, lines = tool.beside(server, "copy", "nobody", 2, 120, 20)
    assert not passed and lines == ["NOT RUN: /system does not list nobody as loaded: ask it once first"]


def test_beside_on_the_command_line(localai, capsys, monkeypatch):
    _, server = localai
    monkeypatch.setattr("sys.argv", ["park_http.py", "beside", server.base, "copy", "--chat", "chat", "-n", "1",
                                     "--tokens", "60", "--at", "10"])
    assert tool.main() == 0
    assert "1 of 1 parks beside the decode" in capsys.readouterr().out
