"""
The research supervisor records what each cycle ran with and how it ended.

The supervisor the long-running campaigns used logged ``rc=$?`` after a
``$(date)`` substitution in the same command, so every cycle read ``rc=0``
(335 of 335), and a brief edited mid-cycle had no visible pickup point. These
tests run ``scripts/research-supervisor.sh`` with a fake agent.
"""
import os
import re
import shutil
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "research-supervisor.sh"

pytestmark = pytest.mark.skipif(shutil.which("timeout") is None or shutil.which("bash") is None,
                                reason="coreutils timeout and bash required")

FAKE_AGENT = textwrap.dedent("""\
    #!/usr/bin/env bash
    # Records each prompt; behaviour comes from the campaign's agent-mode file.
    printf '%s\\n<<END>>\\n' "${@: -1}" >> prompts.txt
    mode=$(cat agent-mode 2>/dev/null || echo ok)
    case $mode in
      ok) exit 0 ;;
      fail) exit 3 ;;
      hang) sleep 30 ;;
    esac
""")


@pytest.fixture
def campaign(tmp_path):
    camp = tmp_path / "campaign"
    camp.mkdir()
    (camp / "BRIEF.md").write_text("brief v1\n")
    agent = tmp_path / "fake-agent"
    agent.write_text(FAKE_AGENT)
    agent.chmod(0o755)
    return camp, agent


def _env(agent, **extra):
    env = os.environ | {"NV_RESEARCH_AGENT": str(agent), "NV_CYCLE_PAUSE": "0",
                        "NV_POLL_SECONDS": "0.2", "NV_RESEARCH_SUFFIX": "RULES"}
    env.pop("NV_RESEARCH_ENV_FILE", None)
    return env | {k: str(v) for k, v in extra.items()}


def _run(camp, agent, **extra):
    return subprocess.run(["bash", str(SCRIPT), str(camp)], env=_env(agent, **extra),
                          text=True, capture_output=True, timeout=60)


def _ends(camp):
    return re.findall(r"=== cycle (\d+) end \S+ rc=(\d+) reason=(\S+) ===",
                      (camp / "log.md").read_text())


def test_cycle_exit_status_is_recorded(campaign):
    camp, agent = campaign
    (camp / "agent-mode").write_text("fail")
    _run(camp, agent, NV_TOTAL_SECONDS=1, NV_CYCLE_SECONDS=10)
    assert _ends(camp)[0] == ("1", "3", "exit")


def test_cycle_timeout_is_recorded(campaign):
    camp, agent = campaign
    (camp / "agent-mode").write_text("hang")
    _run(camp, agent, NV_TOTAL_SECONDS=1, NV_CYCLE_SECONDS=1)
    assert _ends(camp)[0] == ("1", "124", "timeout")


def test_markers_name_the_brief_and_the_prompt_carries_it(campaign):
    camp, agent = campaign
    _run(camp, agent, NV_TOTAL_SECONDS=1, NV_CYCLE_SECONDS=10)
    log = (camp / "log.md").read_text()
    digest = subprocess.check_output(["sha256sum", str(camp / "BRIEF.md")], text=True)[:12]
    assert f"brief={digest} (modified " in log
    assert "brief v1\n\nRULES" in (camp / "prompts.txt").read_text()
    assert "=== supervisor finished" in log


def test_apply_now_ends_the_cycle_and_the_next_uses_the_new_brief(campaign):
    camp, agent = campaign
    (camp / "agent-mode").write_text("hang")
    proc = subprocess.Popen(["bash", str(SCRIPT), str(camp)],
                            env=_env(agent, NV_TOTAL_SECONDS=8, NV_CYCLE_SECONDS=20),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait_for(lambda: (camp / "prompts.txt").exists())
        (camp / "BRIEF.md").write_text("brief v2\n")
        _wait_for(lambda: "brief changed at" in (camp / "log.md").read_text())
        (camp / "agent-mode").write_text("ok")
        (camp / "APPLY_NOW").touch()
        _wait_for(lambda: "brief v2" in (camp / "prompts.txt").read_text())
        (camp / "STOP").touch()
        proc.wait(timeout=30)
    finally:
        proc.kill()
    log = (camp / "log.md").read_text()
    assert "touch APPLY_NOW to apply now" in log
    assert "--- apply-now at" in log
    assert _ends(camp)[0][0] == "1" and _ends(camp)[0][2] == "apply-now"
    assert not (camp / "APPLY_NOW").exists()
    starts = re.findall(r"=== cycle \d+ start \S+ brief=(\w+)", log)
    assert len(starts) >= 2 and starts[0] != starts[1]
    assert "STOP present" in log


def test_one_supervisor_per_campaign(campaign):
    if shutil.which("flock") is None:
        pytest.skip("flock required")
    camp, agent = campaign
    (camp / "agent-mode").write_text("hang")
    first = subprocess.Popen(["bash", str(SCRIPT), str(camp)],
                             env=_env(agent, NV_TOTAL_SECONDS=5, NV_CYCLE_SECONDS=5),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait_for(lambda: (camp / "prompts.txt").exists())
        second = _run(camp, agent, NV_TOTAL_SECONDS=1, NV_CYCLE_SECONDS=1)
        assert second.returncode == 3
        assert "another supervisor" in second.stderr
    finally:
        first.kill()
        first.wait()


def test_refuses_without_an_agent_or_brief(campaign, tmp_path):
    camp, agent = campaign
    env = _env(agent)
    env.pop("NV_RESEARCH_AGENT")
    r = subprocess.run(["bash", str(SCRIPT), str(camp)], env=env, text=True,
                       capture_output=True, timeout=10)
    assert r.returncode != 0 and "NV_RESEARCH_AGENT" in r.stderr
    empty = tmp_path / "empty"
    empty.mkdir()
    r = subprocess.run(["bash", str(SCRIPT), str(empty)], env=_env(agent), text=True,
                       capture_output=True, timeout=10)
    assert r.returncode == 2 and "no BRIEF.md" in r.stderr


def _wait_for(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except FileNotFoundError:
            pass
        time.sleep(0.1)
    raise AssertionError("condition not reached")
