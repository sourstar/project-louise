#!/usr/bin/env python3
"""deploy/16f/oneoff_worker.py CONTAINER — the `docker run` arguments that
ask a question of the worker AS IT WAS CONFIGURED when the worker is not
running: its own image, its own mounts (read-only), its own user and its
own NODE_KEY_PATH.

Why (München, 2026-12-14): the runbook reads the node's identity before the
key may move (step 5, "the identity BEFORE") with `docker exec` into the
worker; with the app stopped there is no worker to ask and the deploy
stopped there. RULE 1 lets the node be stopped at any time, so a deploy must
work from a stopped app.

Two sources, in this order:
  1. `docker inspect CONTAINER` — the stopped container, when `app.stop`
     left it: what it ran with, exactly;
  2. the app's config (TrueNAS's API client, in this process) — when the
     container is gone: what the worker would start with, which is what it
     last ran with until the runbook's own `app.update` later in step 5.
     The image is the config's LOUISE_PLATFORM_IMAGE (the running build's
     id until set_platform_image.py moves it, in the same step, later).

Only the variables in ENV are passed: they are PATHS (invariant 8). The
rest of the environment is not — the app's config carries the admin token.
Nothing of the config is printed but the arguments below.

Prints the arguments NUL-separated (for bash's `mapfile -d ''`), ending in
the image; the caller appends the command. Exit 2 with the reason on stderr
when neither source names an image.

The standard alternative is `docker compose run --rm --no-deps worker`
against the rendered compose file; TrueNAS keeps that file under its own
private layout (/mnt/.ix-apps/…), which no other step of the runbook reads,
so the two sources above are the app's own answers instead.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

APP = "louise-rag"
SERVICE = "worker"
#: what the question needs from the worker's environment: paths, never secrets
ENV = ("NODE_KEY_PATH",)
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


class Unanswerable(ValueError):
    """Neither source says which image the worker runs."""


def _env_args(env: dict[str, str]) -> list[str]:
    return [a for k in ENV if env.get(k) for a in ("-e", f"{k}={env[k]}")]


def _user_args(user: str | None) -> list[str]:
    return ["--user", user] if user else []


def from_inspect(c: dict) -> list[str]:
    """The arguments from one `docker inspect` object of the container."""
    image = c.get("Image") or ""
    if not image:
        raise Unanswerable("the container names no image")
    args: list[str] = []
    for m in c.get("Mounts") or []:
        dst = m.get("Destination")
        if not dst:
            continue
        if m.get("Type") == "volume" and m.get("Name"):
            args += ["-v", f"{m['Name']}:{dst}:ro"]
        elif m.get("Type") in (None, "bind") and m.get("Source"):
            args += ["-v", f"{m['Source']}:{dst}:ro"]
    cfg = c.get("Config") or {}
    env = dict(e.split("=", 1) for e in cfg.get("Env") or [] if "=" in e)
    return args + _user_args(cfg.get("User")) + _env_args(env) + [image]


def _volume(v) -> tuple[str | None, str | None]:
    """A compose volume, short ("src:dst[:mode]") or long ({source, target})."""
    if isinstance(v, str):
        bits = v.split(":")
        return (bits[0], bits[1] if len(bits) > 1 else None)
    if isinstance(v, dict) and v.get("type", "bind") in ("bind", "volume"):
        return (v.get("source"), v.get("target"))
    return (None, None)


def from_app_config(cfg: dict) -> list[str]:
    """The arguments from the app's config (its compose services)."""
    svc = (cfg.get("services") or {}).get(SERVICE)
    if not isinstance(svc, dict):
        raise Unanswerable(f"the app config has no {SERVICE} service")
    env = svc.get("environment")
    if isinstance(env, list):
        env = dict(e.split("=", 1) for e in env if isinstance(e, str) and "=" in e)
    env = env if isinstance(env, dict) else {}
    image = env.get("LOUISE_PLATFORM_IMAGE") or ""
    if not _DIGEST.match(image):
        raise Unanswerable(f"the {SERVICE}'s LOUISE_PLATFORM_IMAGE is no image id ({image[:20]!r})")
    args: list[str] = []
    for v in svc.get("volumes") or []:
        src, dst = _volume(v)
        if src and dst:
            args += ["-v", f"{src}:{dst}:ro"]
    user = svc.get("user")
    return args + _user_args(str(user) if user not in (None, "") else None) + _env_args(env) + [image]


def _inspect(container: str) -> dict | None:
    r = subprocess.run(["docker", "inspect", container], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    found = json.loads(r.stdout or "[]")
    return found[0] if found else None


def _app_config() -> dict:
    from truenas_api_client import Client
    with Client() as c:
        return c.call("app.store.config", APP)


def arguments(container: str, *, inspect=_inspect, app_config=_app_config) -> tuple[str, list[str]]:
    """(which source answered, the arguments)."""
    c = inspect(container)
    if c is not None:
        return ("the stopped container", from_inspect(c))
    return ("the app's config (no container)", from_app_config(app_config()))


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: oneoff_worker.py CONTAINER", file=sys.stderr)
        return 2
    try:
        source, args = arguments(argv[1])
    except Unanswerable as e:
        print(f"oneoff_worker: {e}", file=sys.stderr)
        return 2
    print(f"oneoff_worker: from {source}: image {args[-1][:19]}…", file=sys.stderr)
    sys.stdout.write("\0".join(args) + "\0")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
