"""
The gateway waits for an operation at least as long as the operation may run.

The REST client used one 15 s timeout for every call, shorter than what several
tools wrap (commands up to 120 s, setup up to 600 s, disposable HTTP and browser
runners, validating report_finding). It reported "upstream unreachable" for work
that then completed and was recorded; a retried report_finding stored the
finding twice. A timeout after the request was sent now says the outcome is
unknown.
"""
import pytest

from gateway.config import GatewayConfig
from gateway.rest_client import (OPERATION_OVERHEAD_SECONDS, GatewayRestError,
                                  RestClient)
from gateway.server import build_context


class ReadTimeout(Exception):
    """Stands in for requests.exceptions.ReadTimeout (matched by name)."""


class ConnectTimeout(Exception):
    pass


class _HTTP:
    def __init__(self, raise_exc=None):
        self.timeouts = []
        self.raise_exc = raise_exc

    def request(self, method, url, headers=None, json=None, timeout=None):
        self.timeouts.append((method, url.split("8000", 1)[1], timeout))
        if self.raise_exc:
            raise self.raise_exc

        class Resp:
            status_code = 200
            content = b"{}"
            text = "{}"

            @staticmethod
            def json():
                return {}

        return Resp()


def _client(http, **kwargs):
    return RestClient("http://orch:8000", timeout=15.0, http=http, **kwargs)


def test_reads_keep_the_short_timeout():
    http = _HTTP()
    client = _client(http)
    client.digest("k", "a")
    client.budget_status("k", "a")
    assert [t for *_, t in http.timeouts] == [15.0, 15.0]


def test_commands_wait_for_their_own_timeout_plus_overhead():
    http = _HTTP()
    client = _client(http)
    client.exec_command("k", "a", "attacker", "sleep 100", timeout=120)
    client.exec_command("k", "a", "attacker", "id", timeout=1)
    client.setup_run("k", "a", "victim", "make", timeout=600)
    client.mitm_observe("k", "a", seconds=6)
    waits = [t for *_, t in http.timeouts]
    assert waits == [120 + OPERATION_OVERHEAD_SECONDS, 1 + OPERATION_OVERHEAD_SECONDS,
                     600 + OPERATION_OVERHEAD_SECONDS, 6 + OPERATION_OVERHEAD_SECONDS]


def test_runner_backed_and_validating_calls_use_the_slow_timeout():
    http = _HTTP()
    client = _client(http, slow_timeout=90)
    client.http_request("k", "a", "victim", "/")
    client.http_replay("k", "a", "sha256:" + "a" * 64)
    client.browser_visit("k", "a", "victim", "/")
    client.report_finding("k", "a", "title")
    client.submit_poc("k", "a", "print(1)", idempotency_key="i")
    client.transfer_upload("k", "a", "/tmp/x", "")
    client.transfer_download("k", "a", "/tmp/x")
    assert {t for *_, t in http.timeouts} == {90.0}


def test_slow_timeout_never_shortens_the_default():
    http = _HTTP()
    _client(http, slow_timeout=5).http_request("k", "a", "victim", "/")
    assert http.timeouts[0][2] == 15.0


def test_gateway_config_wires_the_slow_timeout():
    ctx = build_context(GatewayConfig(env={"NIDAVELLIR_REST_SLOW_TIMEOUT": "120",
                                           "NIDAVELLIR_AGENT_KEY": "cg_x"}))
    assert ctx.client.slow_timeout == 120.0
    assert ctx.client.timeout == 15.0


def test_read_timeout_says_the_outcome_is_unknown():
    client = _client(_HTTP(raise_exc=ReadTimeout("read timed out")))
    with pytest.raises(GatewayRestError) as info:
        client.report_finding("k", "a", "title")
    message = str(info.value)
    assert "outcome is unknown" in message
    assert "before retrying" in message
    assert "unreachable" not in message


@pytest.mark.parametrize("exc", [ConnectTimeout("connect"), ConnectionRefusedError("refused")])
def test_connect_failures_still_read_as_unreachable(exc):
    client = _client(_HTTP(raise_exc=exc))
    with pytest.raises(GatewayRestError) as info:
        client.http_request("k", "a", "victim", "/")
    assert "upstream unreachable" in str(info.value)


def test_requests_exception_classes_are_classified():
    requests = pytest.importorskip("requests")
    from gateway.rest_client import _is_read_timeout

    assert _is_read_timeout(requests.exceptions.ReadTimeout())
    assert not _is_read_timeout(requests.exceptions.ConnectTimeout())
    assert not _is_read_timeout(requests.exceptions.ConnectionError())
