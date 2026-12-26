"""`python -m app.web_main <uvicorn's arguments>`: the web's container
command — uvicorn's own command line, unchanged, after the web's log file
is opened (O1 of the 2026-11-21 review, app/store/log_file.py): its stdout and
stderr are written through to `<log_dir>/web.log` BEFORE uvicorn configures
its logging, so uvicorn's handlers (bound to the streams at that moment)
write through it as well as every print of the app."""
from __future__ import annotations

import signal
import sys


def _stopped_while_loading(signum, _frame) -> None:
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    # PID 1 answers SIGTERM while uvicorn and the app load (the kernel gives
    # PID 1 no default action); uvicorn installs its own once it serves
    signal.signal(signal.SIGTERM, _stopped_while_loading)
    from ..store import log_file
    from ..ask import viewing
    log_file.tee_std("web")
    # the app's `logging` lines at INFO (app/format/log_lines.py `app_lines`)
    from ..format import log_lines
    log_lines.app_lines()
    # THIS PROCESS ANSWERS READERS (07 §7.8 `hidden`, app/ask/viewing.py): outside
    # a request — a thread that lost the request's viewer — nobody is looking,
    # and nobody sees a hidden collection. Here, not at import: a test process
    # stays the operator's outside its requests, whatever it imported
    viewing.serve_readers()
    # and it opens manifests, never makes one: the worker or a carry does
    # (app/store/db.py `never_make_manifests`, München 2026-12-16)
    from ..store import db
    db.never_make_manifests()
    import uvicorn
    sys.argv = ["uvicorn", *(sys.argv[1:] if argv is None else argv)]
    return uvicorn.main()


if __name__ == "__main__":
    sys.exit(main())
