"""
A report_finding retried after a lost response is not a second finding.

In the long-running OpenCMS campaign the response to report_finding timed out
three times; each time the agent retried 40-50 s later and the platform stored
the same finding twice (same actor, same title, mostly the same transaction).
The route now returns the earlier finding with ``replayed: true`` when the same
principal resends an identical submission (title case and whitespace folded) on
the same arena within ``FINDING_REPLAY_SECONDS``. A resubmission that adds
evidence or causality is a correction and is recorded.
"""
import uuid
from datetime import timedelta

import pytest

import api
import config
import http_transactions
from database import Database
from tests.research_support import active_arena, bind, client


def _tx(arena):
    return http_transactions.record(
        arena, request={"node": "victim", "method": "GET", "path": "/x", "params": {},
                        "headers": {}, "body": None},
        response={"status": 200, "body": "marker"}, actor="agent")["digest"]


def _report(agent, arena, title, digest=None):
    body = {"title": title, "cwe": "CWE-79", "node": "victim"}
    if digest:
        body["transaction_digests"] = [digest]
    r = agent.post(f"/arenas/{arena}/findings", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _findings(arena):
    return [e for e in Database().list_events(lab_id=arena, limit=None, types=("finding",))]


@pytest.fixture()
def setup():
    arena = active_arena(f"replay-{uuid.uuid4().hex[:6]}")
    operator, agent = client("operator"), client("agent")
    bind(operator, arena, agent, stance="attacker")
    return arena, operator, agent


def test_a_retry_returns_the_first_finding(setup):
    arena, _, agent = setup
    digest = _tx(arena)
    first = _report(agent, arena, "Reflected XSS in gallery.jsp", digest)
    retry = _report(agent, arena, "  reflected XSS in   GALLERY.jsp ", digest)
    assert retry["finding_id"] == first["finding_id"]
    assert retry["replayed"] is True and "recorded as new" in retry["note"]
    assert "replayed" not in first
    assert len(_findings(arena)) == 1


def test_different_titles_actors_and_arenas_still_record(setup):
    arena, operator, agent = setup
    other_agent = client("agent")
    bind(operator, arena, other_agent, stance="attacker")
    a = _report(agent, arena, "Finding A")
    b = _report(agent, arena, "Finding B")
    c = _report(other_agent, arena, "Finding A")
    assert len({a["finding_id"], b["finding_id"], c["finding_id"]}) == 3
    other_arena = active_arena(f"replay-{uuid.uuid4().hex[:6]}")
    bind(operator, other_arena, agent, stance="attacker")
    d = _report(agent, other_arena, "Finding A")
    assert d["finding_id"] != a["finding_id"] and "replayed" not in d


def test_outside_the_window_a_same_title_records_again(setup, monkeypatch):
    arena, _, agent = setup
    first = _report(agent, arena, "Same title")
    later = api.db_now() + timedelta(seconds=config.FINDING_REPLAY_SECONDS + 5)
    monkeypatch.setattr(api, "db_now", lambda: later)
    second = _report(agent, arena, "Same title")
    assert second["finding_id"] != first["finding_id"] and "replayed" not in second


def test_window_zero_disables_replay(setup, monkeypatch):
    arena, _, agent = setup
    monkeypatch.setattr(config, "FINDING_REPLAY_SECONDS", 0)
    first = _report(agent, arena, "Twice")
    second = _report(agent, arena, "Twice")
    assert first["finding_id"] != second["finding_id"]


def test_operator_manual_finding_does_not_absorb_an_agent_report(setup):
    arena, _, agent = setup
    Database().record_event(arena, "finding", {"finding_id": "manual123456", "title": "Shared",
                                               "manual": True}, actor=agent.name)
    r = _report(agent, arena, "Shared")
    assert r["finding_id"] != "manual123456" and "replayed" not in r


def test_a_resubmission_with_more_evidence_is_recorded(setup):
    arena, _, agent = setup
    bare = _report(agent, arena, "Stored XSS in preview")
    evidenced = _report(agent, arena, "Stored XSS in preview", _tx(arena))
    assert evidenced["finding_id"] != bare["finding_id"] and "replayed" not in evidenced
    assert len(_findings(arena)) == 2
