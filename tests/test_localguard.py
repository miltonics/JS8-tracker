"""The web API answers only the tracker's own page (TODO item 40)."""

import pytest

import localguard

pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

LOCAL = {"Host": "127.0.0.1:5000"}


@pytest.fixture
def client(backend_module, temp_db):
    return TestClient(backend_module.app)


def test_no_cors_for_other_sites(client):
    r = client.options("/api/tx/prepare", headers={**LOCAL, "Origin": "https://evil.example",
                                                   "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in r.headers
    r = client.get("/api/stations", headers={**LOCAL, "Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.parametrize("host", ["attacker.example", "attacker.example:5000", "127.0.0.1.evil.example",
                                  "user@127.0.0.1", ""])
def test_foreign_or_missing_host_refused(client, host):
    assert client.get("/", headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("host", ["127.0.0.1:5000", "localhost:5000", "LOCALHOST", "[::1]:5000"])
def test_own_host_allowed(client, host):
    assert client.get("/api/stations", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {"Origin": "null"},
                                     {"Sec-Fetch-Site": "cross-site"},
                                     {"Origin": "http://localhost.evil.example:5000"}])
def test_changes_from_other_sites_refused(client, headers):
    r = client.post("/api/tx/prepare", headers={**LOCAL, **headers}, json={"text": "HELLO"})
    assert r.status_code == 403


def test_own_page_and_local_tools_can_post(client):
    own = client.post("/api/tx/prepare", headers={**LOCAL, "Origin": "http://127.0.0.1:5000",
                                                  "Sec-Fetch-Site": "same-origin"}, json={"text": "HELLO"})
    tool = client.post("/api/tx/prepare", headers=LOCAL, json={"text": "HELLO"})   # curl: no Origin
    assert own.status_code not in (400, 403) and tool.status_code not in (400, 403)


def test_hostname_parsing():
    assert localguard.hostname("[::1]:5000") == "::1"
    assert localguard.hostname("LocalHost:5000") == "localhost"
    assert localguard.hostname(None) is None and localguard.hostname("a b") is None
    assert not localguard.origin_ok("file:///etc/passwd")
