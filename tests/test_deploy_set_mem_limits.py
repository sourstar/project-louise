"""tests/test_deploy_set_mem_limits.py — the runbook's step that puts #89's
memory caps on the live app's web and worker (deploy/16f/set_mem_limits.py).
The 2026-10-30 14:14 OOM was global because no container had a cap."""
import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "deploy" / "16f" / "set_mem_limits.py"
_spec = importlib.util.spec_from_file_location("set_mem_limits", _PATH)
sml = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sml)


def a_config():
    return {"services": {
        "web": {"environment": {"ADMIN_TOKEN": "s3cret"}, "restart": "unless-stopped"},
        "worker": {"environment": {"ADMIN_TOKEN": "s3cret"}, "restart": "unless-stopped"},
        "gpu-probe": {"command": ["x"]}}}


def test_both_services_are_capped_and_nothing_else_moves():
    cfg = a_config()
    assert sml.apply(cfg) == {"web": (None, None), "worker": (None, None)}
    assert cfg["services"]["web"] == {"environment": {"ADMIN_TOKEN": "s3cret"}, "restart": "unless-stopped",
                                      "mem_limit": "12g", "memswap_limit": "12g"}
    assert cfg["services"]["worker"]["mem_limit"] == cfg["services"]["worker"]["memswap_limit"] == "24g"
    assert cfg["services"]["gpu-probe"] == {"command": ["x"]}


def test_idempotent():
    cfg = a_config()
    sml.apply(cfg)
    assert sml.apply(cfg) == {"web": ("12g", "12g"), "worker": ("24g", "24g")}


def test_the_values_are_the_repository_yaml_s():
    text = (Path(__file__).resolve().parents[1] / "deploy" / "truenas-app.yaml").read_text(encoding="utf-8")
    for cap in sml.LIMITS.values():
        assert f"mem_limit: {cap}" in text and f"memswap_limit: {cap}" in text


def test_a_config_it_does_not_recognise_is_left_untouched():
    with pytest.raises(ValueError, match="services"):
        sml.apply({})
    cfg = a_config()
    del cfg["services"]["worker"]
    with pytest.raises(ValueError, match="worker"):
        sml.apply(cfg)
    assert "mem_limit" not in cfg["services"]["web"]


def test_both_services_get_the_arena_cap_and_the_token_stays():
    """The web too since 2026-11-22 (operator: "less than 1GB")."""
    cfg = a_config()
    web_before = dict(cfg["services"]["web"]["environment"])
    assert sml.apply_env(cfg) == {"worker": {"MALLOC_ARENA_MAX": None}, "web": {"MALLOC_ARENA_MAX": None}}
    assert cfg["services"]["worker"]["environment"] == {"ADMIN_TOKEN": "s3cret", "MALLOC_ARENA_MAX": "2"}
    assert cfg["services"]["web"]["environment"] == {**web_before, "MALLOC_ARENA_MAX": "2"}
    assert sml.apply_env(cfg) == {"worker": {"MALLOC_ARENA_MAX": "2"}, "web": {"MALLOC_ARENA_MAX": "2"}}, \
        "idempotent"


def test_a_list_environment_stays_a_list_and_a_stale_value_is_replaced():
    cfg = a_config()
    cfg["services"]["worker"]["environment"] = ["ADMIN_TOKEN=s3cret", "MALLOC_ARENA_MAX=8"]
    assert sml.apply_env(cfg)["worker"] == {"MALLOC_ARENA_MAX": "8"}
    assert cfg["services"]["worker"]["environment"] == ["ADMIN_TOKEN=s3cret", "MALLOC_ARENA_MAX=2"]


def test_the_arena_cap_is_the_repository_yaml_s():
    text = (Path(__file__).resolve().parents[1] / "deploy" / "truenas-app.yaml").read_text(encoding="utf-8")
    worker = text.split("\n  worker:\n", 1)[1].split("\n  # ", 1)[0]
    for k, v in sml.ENV["worker"].items():
        assert f"{k}: '{v}'" in worker
    web = text.split("\n  web:\n", 1)[1].split("\n  worker:\n", 1)[0]
    for k, v in sml.ENV["web"].items():
        assert f"{k}: '{v}'" in web


def test_both_services_get_the_open_file_limit_and_other_limits_stay():
    """2026-11-16: the chunker pilot's tantivy writers died three times on
    EMFILE at Docker's default soft nofile of 1024."""
    cfg = a_config()
    cfg["services"]["web"]["ulimits"] = {"nproc": 4096}
    assert sml.apply_ulimits(cfg) == {"web": {"nofile": None}, "worker": {"nofile": None}}
    assert cfg["services"]["web"]["ulimits"] == {"nproc": 4096, "nofile": {"soft": 65536, "hard": 524288}}
    assert cfg["services"]["worker"]["ulimits"] == {"nofile": {"soft": 65536, "hard": 524288}}
    assert "ulimits" not in cfg["services"]["gpu-probe"]
    assert sml.apply_ulimits(cfg) == {"web": {"nofile": sml.NOFILE}, "worker": {"nofile": sml.NOFILE}}, "idempotent"


def test_the_open_file_limit_is_the_repository_yaml_s():
    text = (Path(__file__).resolve().parents[1] / "deploy" / "truenas-app.yaml").read_text(encoding="utf-8")
    assert text.count(f"soft: {sml.NOFILE['soft']}") == 2 and text.count(f"hard: {sml.NOFILE['hard']}") == 2


def test_the_worker_is_pinned_and_nothing_else_is():
    cfg = a_config()
    assert sml.apply_cpuset(cfg) == {"worker": None}
    assert cfg["services"]["worker"]["cpuset"] == "2,8,3,9,4,10,5,11"
    assert "cpuset" not in cfg["services"]["web"] and "cpuset" not in cfg["services"]["gpu-probe"]
    assert sml.apply_cpuset(cfg) == {"worker": "2,8,3,9,4,10,5,11"}    # idempotent


def test_the_pin_is_the_repository_yaml_s():
    text = (Path(__file__).resolve().parents[1] / "deploy" / "truenas-app.yaml").read_text(encoding="utf-8")
    for cpus in sml.CPUSET.values():
        assert f'cpuset: "{cpus}"' in text


def test_a_missing_service_is_refused_for_the_pin():
    with pytest.raises(ValueError):
        sml.apply_cpuset({"services": {"web": {}}})
