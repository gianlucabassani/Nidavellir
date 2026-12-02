"""
R2 near-match candidates: the same bug family written in other words.

The root-cause fingerprint is exact, so in a long-running Gitea campaign all 61
findings came back ``independent``. Clusters (one "team detached but still
allowlisted" bug across several features, transfers leaving stale access) were
linked by the agent by hand with ``variant_of``. ``dedup_lookup`` now also
returns ``similar``: earlier findings of the lineage whose normalised root cause
overlaps (mean token Jaccard >= 0.2), ids and scores only. The exact relation is
unchanged and nothing is linked automatically. Synthetic text only.
"""
import uuid

import pytest

import research_integrity as ri
from tests.research_support import active_arena, bind, client

TEAM_PUSH = {
    "invariant": "a team detached from a repository loses every repository permission",
    "owner_lifetime": "the team allowlist entry lives as long as the branch protection rule",
    "source": "DELETE /api/v1/repos/{owner}/{repo}/teams/{team} removes the team link",
    "sink": "branch protection push allowlist still lists the detached team id",
    "missing_check": "team removal does not prune the protection allowlists",
    "oracle": "member of detached team pushes to the protected branch",
}
# Same family, other feature and other wording.
TEAM_TAG = {
    "invariant": "a detached team keeps no repository permission at all",
    "owner_lifetime": "tag protection entry lives until the rule is edited",
    "source": "DELETE /api/v1/repos/{owner}/{repo}/teams/{team} detaches the team",
    "sink": "protected tag allowlist keeps the detached team id",
    "missing_check": "team detach does not prune tag protection allowlists",
    "oracle": "member of detached team creates a protected tag",
}
UNRELATED = {
    "invariant": "an anonymous visitor cannot read private issue comments",
    "owner_lifetime": "comment visibility follows the repository visibility",
    "source": "GET /api/v1/repos/{owner}/{repo}/issues/comments lists comments",
    "sink": "comment search index returns rows from private repositories",
    "missing_check": "indexer query skips the visibility filter",
    "oracle": "anonymous request returns a private comment body",
}


def _normalised(parts):
    return ri.fingerprint(parts)["normalised"]


def _event(finding_id, parts, lineage="program:x", lab="a1"):
    fp = ri.fingerprint(parts)
    return {"lab_id": lab, "payload": {"finding_id": finding_id, "root_cause": {
        **fp, "lineage": lineage}}}


def test_similarity_separates_a_family_from_an_unrelated_bug():
    family = ri.similarity(_normalised(TEAM_PUSH), _normalised(TEAM_TAG))["score"]
    unrelated = ri.similarity(_normalised(TEAM_PUSH), _normalised(UNRELATED))["score"]
    assert family >= ri.SIMILAR_THRESHOLD > unrelated
    assert ri.similarity(_normalised(TEAM_PUSH), _normalised(TEAM_PUSH))["score"] == 1.0


def test_candidates_exclude_exact_matches_other_lineages_and_respect_the_limit():
    events = [_event("same", TEAM_PUSH), _event("family", TEAM_TAG),
              _event("other-lineage", TEAM_TAG, lineage="program:y"),
              _event("unrelated", UNRELATED)]
    fp = ri.fingerprint(TEAM_PUSH)
    found = ri.similar_findings(events, "program:x", fp["normalised"], fp["fingerprint"])
    assert [c["finding_id"] for c in found] == ["family"]
    assert set(found[0]["parts"]) == set(ri.SIMILAR_PARTS)
    many = [_event(f"f{i}", {**TEAM_TAG, "oracle": f"o{i}", "owner_lifetime": f"l{i}"})
            for i in range(9)]
    assert len(ri.similar_findings(many, "program:x", fp["normalised"],
                                   fp["fingerprint"])) == ri.SIMILAR_LIMIT


@pytest.fixture()
def arena_pair():
    operator, agent = client("operator"), client("agent")
    arena = active_arena()
    bind(operator, arena, agent)
    lineage = f"program:sim-{uuid.uuid4().hex[:6]}"
    r = operator.post(f"/arenas/{arena}/research-mode",
                      json={"enabled": True, "reason": "t", "lineage": lineage})
    assert r.status_code == 200
    return arena, agent


def test_dedup_lookup_returns_similar_and_findings_store_them(arena_pair):
    arena, agent = arena_pair
    first = agent.post(f"/arenas/{arena}/findings",
                       json={"title": "Detached team keeps push", "root_cause": TEAM_PUSH})
    assert first.status_code == 200, first.text
    agent.post(f"/arenas/{arena}/findings",
               json={"title": "Comment index leak", "root_cause": UNRELATED})

    lookup = agent.post(f"/arenas/{arena}/dedup/lookup", json=TEAM_TAG).json()
    assert lookup["relation"] == "independent"  # exact relation unchanged
    assert [c["finding_id"] for c in lookup["similar"]] == [first.json()["finding_id"]]
    assert "title" not in str(lookup["similar"])

    second = agent.post(f"/arenas/{arena}/findings",
                        json={"title": "Detached team keeps tag", "root_cause": TEAM_TAG})
    from database import Database
    stored = next(e["payload"] for e in Database().list_events(
        lab_id=arena, limit=None, types=("finding",))
        if e["payload"]["finding_id"] == second.json()["finding_id"])
    assert stored["dedup"]["relation"] == "independent"
    assert [c["finding_id"] for c in stored["dedup"]["similar"]] == [first.json()["finding_id"]]
