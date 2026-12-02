"""
Every Set-Cookie reaches the agent.

In the Gitea campaign the PoC relay returned only the last ``Set-Cookie``
(``dict(getheaders())``), so a web login that clears a pre-auth cookie and sets
the session cookie lost the session, and the agent moved logins to curl through
``run_command``. ``http_request`` joined repeated values with ", ", which is
ambiguous because cookie ``Expires`` dates contain commas. Both now return the
values as a list; ``headers`` is unchanged for existing scripts.
"""
import base64
import importlib.util
import json
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

from providers.docker_local import DockerLocalProvider

ROOT = Path(__file__).resolve().parent.parent
RELAY = ROOT / "cyber-range/services/scenario-orchestrator/infra/poc-runner/relay.py"

COOKIES = ["i_like_gitea=; Path=/; Max-Age=0",
           "gitea_session=abc123; Path=/; Expires=Wed, 21 Oct 2026 07:28:00 GMT; HttpOnly"]


def _relay():
    spec = importlib.util.spec_from_file_location("poc_relay", RELAY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Login(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - http.server API
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(303)
        for cookie in COOKIES:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def test_relay_returns_every_set_cookie():
    server = HTTPServer(("127.0.0.1", 0), _Login)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    relay = _relay()
    ours, theirs = socket.socketpair()
    request = json.dumps({"path": "/user/login", "method": "POST", "headers": {},
                          "body_b64": base64.b64encode(b"user=a").decode()}).encode()
    ours.sendall(struct.pack("!I", len(request)) + request)
    args = SimpleNamespace(host="127.0.0.1", port=server.server_address[1],
                           scheme="http", timeout=5)
    try:
        relay.handle(theirs, args)
        size = struct.unpack("!I", relay.read_exact(ours, 4))[0]
        response = json.loads(relay.read_exact(ours, size))
    finally:
        ours.close()
        theirs.close()
        server.server_close()
    assert response["status"] == 303
    assert response["set_cookies"] == COOKIES
    assert [v for n, v in response["header_list"] if n.lower() == "set-cookie"] == COOKIES
    assert response["headers"]["Set-Cookie"] == COOKIES[-1]  # unchanged for old scripts


def test_http_request_keeps_set_cookies_as_a_list():
    raw = ("HTTP/1.1 303 See Other\r\n"
           + "".join(f"Set-Cookie: {c}\r\n" for c in COOKIES)
           + "Location: /\r\nContent-Length: 0\r\n\r\n").encode("latin-1")
    parsed = DockerLocalProvider._parse_http_transaction("http://t/", raw, 5)
    assert parsed["set_cookies"] == COOKIES
    assert parsed["headers"]["set-cookie"] == ", ".join(COOKIES)  # unchanged
    none = DockerLocalProvider._parse_http_transaction(
        "http://t/", b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n", 1)
    assert none["set_cookies"] == []


def test_http_route_stores_set_cookies(monkeypatch):
    import uuid

    import api
    from database import Database
    from tests.research_support import bind, client

    arena = f"cookie-{uuid.uuid4().hex[:8]}"
    db = Database()
    db.create_deployment(arena, arena, "custom", provider=None, actor="test")
    db.update_deployment(arena, status="deploying", actor="test")
    db.update_deployment(arena, status="active", actor="test", outputs={
        "node_victim_name": "nv-victim", "node_victim_private_ip": "172.30.0.2",
        "node_victim_ports": {"80": "49000"}})
    operator, agent = client("operator"), client("agent")
    bind(operator, arena, agent, stance="attacker")
    raw = ("HTTP/1.1 200 OK\r\n" + "".join(f"Set-Cookie: {c}\r\n" for c in COOKIES)
           + "Content-Length: 2\r\n\r\nok").encode("latin-1")

    def fake_http(_self, arena_id, node, ip, port, scheme, path, params, **options):
        return DockerLocalProvider._parse_http_transaction(f"http://{ip}:{port}{path}", raw, 3)

    monkeypatch.setattr(api.Orchestrator, "http_request", fake_http)
    r = agent.post(f"/arenas/{arena}/http/request", json={"node": "victim", "path": "/"})
    assert r.status_code == 200, r.text
    assert r.json()["set_cookies"] == COOKIES
    stored = agent.get(f"/arenas/{arena}/http/transactions/{r.json()['transaction_digest']}")
    assert stored.status_code == 200, stored.text
    assert stored.json()["transaction"]["response"]["set_cookies"] == COOKIES
