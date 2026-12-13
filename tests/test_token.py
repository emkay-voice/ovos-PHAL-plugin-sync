"""A new token in one place reaches every device (#1): pasted on one device
while the old one still works, the others switch by themselves - and the
devices can see the token running out."""
import time

import pytest

import ovos_phal_plugin_sync as sync
from ovos_phal_plugin_sync import backends
from ovos_phal_plugin_sync.backends import BackendError
from ovos_phal_plugin_sync.backends.folder import FolderBackend
from conftest import ask

VALID = {"old"}


class LockedFolder(FolderBackend):
    """A folder that wants a token, like GitHub: only VALID ones open it."""
    FIELDS = ("path", "token")
    SECRET = ("token",)

    def list(self):
        if self.config.get("token") not in VALID:
            raise BackendError("401 Bad credentials")
        self.expires = time.time() + 5 * 86400        # runs out in five days
        return super().list()


@pytest.fixture
def locked(tmp_path, monkeypatch):
    VALID.clear()
    VALID.add("old")
    known = {"folder": FolderBackend, "locked": LockedFolder}
    monkeypatch.setattr(backends, "known", lambda: known)
    monkeypatch.setattr(sync, "known_backends", lambda: known)
    return {"type": "locked", "path": str(tmp_path / "storage"), "token": "old"}


def test_a_new_token_reaches_every_device(make, locked):
    bedroom = make("bedroom")
    ask(bedroom, "ovos.sync.setup", name="Bedroom", **locked)
    work = make("work")
    ask(work, "ovos.sync.join", code=ask(bedroom, "ovos.sync.pair")["code"], name="Work PC")
    work.sync()
    bedroom.sync()
    status = ask(bedroom, "ovos.sync.status")
    assert status["expires"] and status["expires_soon"]          # five days: warn

    VALID.add("new")                                             # made on GitHub; the old one still works
    assert ask(bedroom, "ovos.sync.storage", token="new")["joined"]
    assert bedroom.state["storage"]["token"] == "new"
    bedroom.sync()
    work.sync()                                                  # with the old one: reads the new
    assert work.state["storage"]["token"] == "new"
    VALID.discard("old")                                         # the old one runs out
    work.sync()
    assert ask(work, "ovos.sync.status")["state"] == "ok"


def test_a_token_that_does_not_work_is_not_used(make, locked):
    bedroom = make("bedroom")
    ask(bedroom, "ovos.sync.setup", name="Bedroom", **locked)
    answer = ask(bedroom, "ovos.sync.storage", token="typo")
    assert answer["error"] == "sync.err.storage" and bedroom.state["storage"]["token"] == "old"
