"""
Arena capacity: an opt-in live-arena ceiling and a headroom read.

Standing arenas are memory-heavy; one research host settled on "two at most" by
experience, written down nowhere the platform could see. ``ARENA_MAX_LIVE``
(default 0 = off) refuses a new arena at the ceiling with 429 ``arena_ceiling``,
and ``GET /system/capacity`` shows live arenas, host memory and the memory limits
of live arenas before anyone starts another.
"""
import uuid
from types import SimpleNamespace

import pytest

import api
import config
import operations
from database import Database
from tests.research_support import client

SCENARIO = "container_web_pentest"


@pytest.fixture()
def queued(monkeypatch):
    sent = []
    monkeypatch.setattr(api.deploy_lab, "delay", lambda **kw: sent.append(kw))
    yield sent
    db = Database()
    for kw in sent:
        dep = db.get_deployment(kw["instance_id"])
        if dep and dep["status"] in ("pending", "deploying", "active"):
            db.update_deployment(dep["id"], status="destroying")
            db.update_deployment(dep["id"], status="destroyed")


def _deploy(operator):
    return operator.post("/deploy", json={"scenario": SCENARIO, "provider": "mock",
                                          "instance_id": f"cap-{uuid.uuid4().hex[:6]}"})


def test_no_ceiling_by_default(queued):
    assert config.ARENA_MAX_LIVE == 0
    operator = client("operator")
    for _ in range(2):
        r = _deploy(operator)
        assert r.status_code == 200, r.text


def test_ceiling_refuses_new_arenas_and_frees_on_destroy(queued, monkeypatch):
    operator = client("operator")
    live = Database().count_live_deployments()
    monkeypatch.setattr(config, "ARENA_MAX_LIVE", live + 1)
    first = _deploy(operator)
    assert first.status_code == 200, first.text
    refused = _deploy(operator)
    assert refused.status_code == 429
    assert refused.json()["detail"]["code"] == "arena_ceiling"
    assert "/system/capacity" in refused.json()["detail"]["message"]
    assert len(queued) == 1  # nothing was queued for the refused request

    for route, body in (("/arenas/custom", {"instance_id": "cap-custom", "attacker": "kali-cli",
                                            "victims": ["dvwa"], "provider": "mock"}),):
        r = operator.post(route, json=body)
        assert r.status_code == 429, (route, r.text)

    db = Database()
    arena = first.json()["instance_id"]
    db.update_deployment(arena, status="destroying")
    db.update_deployment(arena, status="destroyed")
    again = _deploy(operator)
    assert again.status_code == 200, again.text


def test_capacity_route_is_operator_only_and_degrades_without_docker(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    assert TestClient(api.app).get("/system/capacity").status_code == 401
    assert client("agent").get("/system/capacity").status_code == 403
    monkeypatch.setattr(config, "ARENA_MAX_LIVE", 2)
    doc = client("operator").get("/system/capacity").json()
    assert {"observed_at", "docker", "live_arenas", "max_live", "slots_left", "memory",
            "reserved_mb", "fits_another"} <= set(doc)
    assert doc["live_arenas"] == Database().count_live_deployments()
    assert doc["max_live"] == 2
    snapshot = client("operator").get("/system/operations").json()
    assert snapshot["capacity"]["max_live"] == 2


def test_host_memory_reads_meminfo(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       16265216 kB\nMemFree:          528384 kB\n"
                       "MemAvailable:    4105216 kB\nSwapTotal:      16520192 kB\n"
                       "SwapFree:        9139200 kB\nHugePages_Total:       0\n")
    assert operations.host_memory(str(meminfo)) == {
        "available": True, "total_mb": 15884, "available_mb": 4009,
        "swap_total_mb": 16133, "swap_used_mb": 7208}
    assert operations.host_memory(str(tmp_path / "missing"))["available"] is False
    (tmp_path / "odd").write_text("nothing useful\n")
    assert operations.host_memory(str(tmp_path / "odd")) == {
        "available": False, "reason": "unrecognized meminfo"}


def _container(lab, status, limit_bytes, role="victim"):
    return SimpleNamespace(name=f"c-{lab}-{role}", status=status,
                           labels={operations.LABEL_LAB_ID: lab, "nidavellir.role": role},
                           attrs={"HostConfig": {"Memory": limit_bytes}})


def test_capacity_sums_limits_of_running_containers_in_live_arenas():
    gib = 1024 ** 3
    inventory = {"arenas": [
        {"lab_id": "a", "state": "live", "containers": [
            {"status": "running", "memory_limit_mb": 2560},
            {"status": "running", "memory_limit_mb": 1024},
            {"status": "exited", "memory_limit_mb": 4096}]},
        {"lab_id": "b", "state": "live", "containers": [
            {"status": "running", "memory_limit_mb": 1024},
            {"status": "running", "memory_limit_mb": 0}]},
        {"lab_id": "gone", "state": "leftover", "containers": [
            {"status": "running", "memory_limit_mb": 8192}]},
    ]}
    memory = {"available": True, "available_mb": 4009}
    cap = operations.capacity(live=2, max_live=0, inventory=inventory, memory=memory)
    assert cap["reserved_mb"] == 2560 + 1024 + 1024
    assert cap["largest_arena_mb"] == 3584
    assert cap["unlimited_containers"] == 1
    assert cap["fits_another"] is True
    assert cap["max_live"] is None and cap["slots_left"] is None

    tight = operations.capacity(live=2, max_live=0, inventory=inventory,
                                memory={"available": True, "available_mb": 3000})
    assert tight["fits_another"] is False
    at_ceiling = operations.capacity(live=2, max_live=2, inventory=inventory, memory=memory)
    assert at_ceiling["slots_left"] == 0 and at_ceiling["fits_another"] is False
    unknown = operations.capacity(live=0, max_live=0, inventory={"arenas": []},
                                  memory={"available": False})
    assert unknown["fits_another"] is None

    # The inventory records each container's limit from its HostConfig.
    lister = lambda items: SimpleNamespace(list=lambda **_: items)  # noqa: E731
    docker = SimpleNamespace(containers=lister([_container("x", "running", 2 * gib)]),
                             networks=lister([]), volumes=lister([]), images=lister([]))
    inv = operations.docker_inventory(docker, {})
    assert inv["arenas"][0]["containers"][0]["memory_limit_mb"] == 2048
