"""Offline tests of the shared HTTP client: auth headers, token reuse, retries."""

from types import SimpleNamespace as NS

import pytest

from ercot_data import client as client_mod
from ercot_data.client import ErcotAuthError, ErcotClient

ENV = {"ERCOT_API_SUBSCRIPTION_KEY": "k", "ERCOT_API_USERNAME": "u", "ERCOT_API_PASSWORD": "p"}


class FakeSession:
    def __init__(self, statuses):
        self.statuses, self.gets, self.posts = list(statuses), [], 0

    def post(self, url, data=None, timeout=None, json=None, params=None, headers=None):
        if json is not None:                 # an API POST (bulk download), not the token request
            return self.get(url, params=params, headers=headers, timeout=timeout)
        self.posts += 1
        return NS(status_code=200, json=lambda: {"id_token": f"tok{self.posts}"}, text="")

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append((url, headers))
        status = self.statuses.pop(0)
        resp = NS(status_code=status, headers={}, json=lambda: {"ok": True}, content=b"x")
        def raise_for_status():
            raise RuntimeError(f"HTTP {status}")
        resp.raise_for_status = raise_for_status
        return resp


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(client_mod.time, "sleep", lambda s: None)


def test_missing_credentials():
    with pytest.raises(ErcotAuthError):
        ErcotClient(env={})


def test_headers_and_token_reuse():
    s = FakeSession([200, 200])
    c = ErcotClient(session=s, env=ENV, min_interval=0)
    assert c.get_json("/archive/np6-905-cd") == {"ok": True}
    c.get_json("/archive/np6-905-cd")
    url, headers = s.gets[0]
    assert url == client_mod.API_BASE + "/archive/np6-905-cd"
    assert headers["Ocp-Apim-Subscription-Key"] == "k"
    assert headers["Authorization"] == "Bearer tok1"
    assert s.posts == 1                      # one token for both requests


def test_retries_then_succeeds():
    s = FakeSession([429, 503, 200])
    c = ErcotClient(session=s, env=ENV, min_interval=0)
    c.get_json("/x")
    assert len(s.gets) == 3


def test_401_renews_token_once():
    s = FakeSession([401, 200])
    c = ErcotClient(session=s, env=ENV, min_interval=0)
    c.get_json("/x")
    assert s.posts == 2 and s.gets[1][1]["Authorization"] == "Bearer tok2"


def test_gives_up_after_max_retries():
    s = FakeSession([500] * 3)
    c = ErcotClient(session=s, env=ENV, min_interval=0, max_retries=2)
    with pytest.raises(RuntimeError):
        c.get_json("/x")


def test_key_optional_when_supplied_by_network_secret():
    s = FakeSession([200])
    env = {k: v for k, v in ENV.items() if k != "ERCOT_API_SUBSCRIPTION_KEY"}
    ErcotClient(session=s, env=env, min_interval=0).get_json("/x")
    assert "Ocp-Apim-Subscription-Key" not in s.gets[0][1]


def test_403_is_retried_as_throttling_then_fails():
    s = FakeSession([403, 200])
    ErcotClient(session=s, env=ENV, min_interval=0).get_json("/x")
    assert len(s.gets) == 2
    s = FakeSession([403] * 3)
    with pytest.raises(RuntimeError):
        ErcotClient(session=s, env=ENV, min_interval=0).get_json("/x")
    assert len(s.gets) == 3                  # 1 try + 2 throttling retries, then give up


def test_bulk_download_posts_doc_ids():
    s = FakeSession([200])
    c = ErcotClient(session=s, env=ENV, min_interval=0)
    assert c.download_bulk("NP6-905-CD", [1, 2]) == b"x"
    assert s.gets[0][0] == client_mod.API_BASE + "/archive/np6-905-cd/download"


def test_connection_errors_are_retried():
    import requests

    class Flaky(FakeSession):
        def get(self, url, params=None, headers=None, timeout=None):
            if not self.gets:
                self.gets.append((url, headers))
                raise requests.ConnectionError("connection reset by peer")
            return super().get(url, params, headers, timeout)

    s = Flaky([200])
    assert ErcotClient(session=s, env=ENV, min_interval=0).get_json("/x") == {"ok": True}
    assert len(s.gets) == 2
