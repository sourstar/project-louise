"""tests/test_deploy_oneoff_worker.py — the runbook reads the node's identity
before the key may move from a one-off container of the worker as
configured when the worker is not running (deploy/16f/oneoff_worker.py).
München, 2026-12-14: a deploy from a stopped app stopped at step 5's
`docker exec` into a worker that was not there; RULE 1 lets the node be
stopped at any time."""
from __future__ import annotations

import importlib.util
import os
import stat
import sys
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_PATH = ROOT / "deploy" / "16f" / "oneoff_worker.py"
SCRIPT = ROOT / "deploy" / "16f" / "deploy-louise-madlad-t5.sh"
_spec = importlib.util.spec_from_file_location("oneoff_worker", _PATH)
ow = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ow)

OLD = "sha256:" + "85" * 32
SECRET = "s3cret-token-value"


def an_inspect() -> dict:
    return {
        "Image": OLD,
        "Mounts": [
            {"Type": "bind", "Source": "/mnt/ssd4/louise/data", "Destination": "/data", "RW": True},
            {"Type": "bind", "Source": "/mnt/ssd4/louise/config", "Destination": "/config", "RW": False},
            {"Type": "volume", "Name": "louise-private", "Source": "/var/lib/docker/volumes/x/_data",
             "Destination": "/run/louise/private", "RW": True},
            {"Type": "tmpfs", "Destination": "/tmp"},
        ],
        "Config": {"User": "568:568",
                   "Env": [f"ADMIN_TOKEN={SECRET}", "NODE_KEY_PATH=/run/louise/private/node.key",
                           "DATA_DIR=/data", "PATH=/usr/bin"]},
    }


def an_app_config(*, env_as_list: bool = False, image: str = OLD) -> dict:
    env = {"ADMIN_TOKEN": SECRET, "NODE_KEY_PATH": "/run/louise/private/node.key",
           "LOUISE_PLATFORM_IMAGE": image}
    return {"services": {"worker": {
        "image": "louise-rag:local",
        "user": "568:568",
        "environment": [f"{k}={v}" for k, v in env.items()] if env_as_list else env,
        "volumes": ["/mnt/ssd4/louise/data:/data",
                    {"type": "bind", "source": "/mnt/ssd4/louise/config", "target": "/config", "read_only": True},
                    {"type": "tmpfs", "target": "/tmp"}],
    }}}


def test_the_stopped_container_gives_its_image_mounts_read_only_user_and_key_path_alone():
    args = ow.from_inspect(an_inspect())
    assert args[-1] == OLD, "the image the worker ran, last"
    assert args == ["-v", "/mnt/ssd4/louise/data:/data:ro", "-v", "/mnt/ssd4/louise/config:/config:ro",
                    "-v", "louise-private:/run/louise/private:ro", "--user", "568:568",
                    "-e", "NODE_KEY_PATH=/run/louise/private/node.key", OLD]
    assert not any(SECRET in a or "ADMIN_TOKEN" in a for a in args), "invariant 8: paths only"


@pytest.mark.parametrize("env_as_list", [False, True])
def test_with_no_container_the_app_config_answers_the_same(env_as_list):
    args = ow.from_app_config(an_app_config(env_as_list=env_as_list))
    assert args == ["-v", "/mnt/ssd4/louise/data:/data:ro", "-v", "/mnt/ssd4/louise/config:/config:ro",
                    "--user", "568:568", "-e", "NODE_KEY_PATH=/run/louise/private/node.key", OLD]
    assert not any(SECRET in a or "ADMIN_TOKEN" in a for a in args)


def test_a_config_naming_no_image_id_is_refused_not_guessed():
    with pytest.raises(ow.Unanswerable, match="LOUISE_PLATFORM_IMAGE"):
        ow.from_app_config(an_app_config(image="louise-rag:local"))
    with pytest.raises(ow.Unanswerable, match="no worker service"):
        ow.from_app_config({"services": {}})
    with pytest.raises(ow.Unanswerable, match="no image"):
        ow.from_inspect({"Mounts": []})


def test_the_container_first_the_config_only_when_it_is_gone():
    asked = []
    src, args = ow.arguments("w", inspect=lambda c: an_inspect(), app_config=lambda: asked.append(1) or {})
    assert src == "the stopped container" and args[-1] == OLD and not asked
    src, args = ow.arguments("w", inspect=lambda c: None, app_config=lambda: an_app_config())
    assert src.startswith("the app's config") and args[-1] == OLD


def _stub(bin_dir: Path, name: str, body: str) -> None:
    p = bin_dir / name
    p.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)


def _identity_before_block() -> str:
    """The runbook's lines from IDPY= to the `identity before` echo."""
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("IDPY="))
    end = next(i for i, l in enumerate(lines) if l.startswith('echo "identity before:'))
    return "\n".join(lines[start:end + 1])


@pytest.mark.parametrize("running", [True, False])
def test_the_runbook_reads_the_identity_before_from_a_running_or_a_stopped_worker(tmp_path, running):
    """The block itself, under `set -euo pipefail`, with `docker` stubbed:
    a running worker is asked by exec; a stopped one by a one-off run of its
    own image with its own mounts, no network, and no secret on the line."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    import json
    inspect_json = json.dumps([an_inspect()])
    _stub(bin_dir, "docker", f"""
printf '%s\\n' "$*" >> {log}
case "$1" in
  inspect)
    if [ "$2" = -f ]; then echo {"true" if running else "false"}; else echo '{inspect_json}'; fi ;;
  exec|run) echo "louise:ed25519:abc 0f0f" ;;
esac
""")
    (tmp_path / "src").symlink_to(ROOT)
    script = f"set -euo pipefail\nROOT={tmp_path}\n{_identity_before_block()}\necho \"GOT=$ID_BEFORE\"\n"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert "GOT=louise:ed25519:abc 0f0f" in r.stdout
    calls = log.read_text(encoding="utf-8").splitlines()
    if running:
        assert any(c.startswith("exec ix-louise-rag-worker-1 python -c") for c in calls), calls
        assert not any(c.startswith("run ") for c in calls)
    else:
        run = next(c for c in calls if c.startswith("run "))
        assert run.startswith("run --rm --network none --entrypoint python -v /mnt/ssd4/louise/data:/data:ro")
        assert f"-e NODE_KEY_PATH=/run/louise/private/node.key {OLD} -c from app.bundles import keys" in run
        assert SECRET not in log.read_text(encoding="utf-8")
        assert not any(c.startswith("exec ") for c in calls)


def test_a_stopped_worker_with_no_image_stops_the_deploy_saying_why(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "docker", 'case "$1" in inspect) [ "$2" = -f ] && exit 1; exit 1 ;; esac\n')
    # no container and no TrueNAS client here: the config cannot answer
    _stub(bin_dir, "python3", f'exec {sys.executable} -c "import sys; sys.exit(2)"\n')
    (tmp_path / "src").symlink_to(ROOT)
    script = f"set -euo pipefail\nROOT={tmp_path}\n{_identity_before_block()}\n"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert r.returncode == 1
    assert "the identity before cannot be read" in r.stdout
