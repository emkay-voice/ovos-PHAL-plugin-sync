"""The GitHub storage against a fake of GitHub's contents API."""
import base64
import json

import pytest

from ovos_phal_plugin_sync.backends import BackendError, github, make


class FakeGitHub:
    def __init__(self):
        self.files = {}   # path -> (sha, bytes)
        self.n = 0

    def __call__(self, method, url, headers=None, json=None, timeout=None, **kw):
        assert headers["Authorization"] == "Bearer tok"
        path = url.split("/contents/", 1)[1] if "/contents/" in url else None
        if path is None:
            return Resp(200 if "/repos/anna/x" in url else 404, {})
        if method == "GET" and path in self.files:
            sha, data = self.files[path]
            return Resp(200, {"sha": sha, "content": base64.b64encode(data).decode()})
        if method == "GET":
            found = [{"name": p.rsplit("/", 1)[1], "sha": s} for p, (s, _) in self.files.items()
                     if p.rsplit("/", 1)[0] == path]
            return Resp(200 if found else 404, found)
        if method == "PUT":
            if path in self.files and json.get("sha") != self.files[path][0]:
                return Resp(409, {})
            self.n += 1
            self.files[path] = (f"sha{self.n}", base64.b64decode(json["content"]))
            return Resp(201, {"content": {"sha": f"sha{self.n}"}})
        raise AssertionError(method)


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


@pytest.fixture
def gh(monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(github.requests, "request", fake)
    return fake


def test_github_round_trip_and_updates(gh):
    b = make({"type": "github", "repo": "https://github.com/anna/x", "token": "tok"}, "g1")
    assert b.list() == {} and b.describe() == "github.com/anna/x"
    b.write("dev1.sealed", b"one")
    b.write("dev1.sealed", b"two")                       # an update needs the file's sha: it has it
    other = make({"type": "github", "repo": "anna/x", "token": "tok"}, "g1")
    assert set(other.list()) == {"dev1.sealed"}
    assert other.read("dev1.sealed") == b"two"
    assert list(gh.files) == ["ovos-sync/g1/dev1.sealed"]


def test_github_an_old_sha_is_read_again(gh):
    a = make({"type": "github", "repo": "anna/x", "token": "tok"}, "g1")
    a.write("dev1.sealed", b"one")
    gh.files["ovos-sync/g1/dev1.sealed"] = ("changed", b"x")
    a.write("dev1.sealed", b"two")
    assert gh.files["ovos-sync/g1/dev1.sealed"][1] == b"two"


def test_github_says_when_the_repository_is_not_there(gh):
    with pytest.raises(BackendError, match="no such repository"):
        make({"type": "github", "repo": "anna/nope", "token": "tok"}, "g1").list()
    with pytest.raises(BackendError):
        make({"type": "github", "repo": "nope", "token": "tok"}, "g1")
