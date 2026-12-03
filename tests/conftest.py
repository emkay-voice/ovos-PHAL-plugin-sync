"""Devices on fake buses, meeting in a folder: the work PC, the living room
and the bedroom, each with its own skills' settings and mycroft.conf."""
import json

import pytest
from ovos_bus_client.message import Message
from ovos_utils.fakebus import FakeBus

from ovos_phal_plugin_sync import SyncPlugin


class Bus(FakeBus):
    def __init__(self):
        super().__init__()
        self.sent = []

    def emit(self, message):
        self.sent.append(message)
        super().emit(message)

    def last(self, msg_type):
        return next(m for m in reversed(self.sent) if m.msg_type == msg_type)

    def all(self, msg_type):
        return [m for m in self.sent if m.msg_type == msg_type]


def ask(d, msg_type, **data):
    d.bus.emit(Message(msg_type, data))
    return d.bus.last(f"{msg_type}.response").data


@pytest.fixture
def storage(tmp_path):
    return {"type": "folder", "path": str(tmp_path / "storage")}


@pytest.fixture
def make(tmp_path):
    """make(name) is a device; device.skills is what is installed on it."""
    made = []

    def make(name, config=None, skills=None):
        home = tmp_path / name
        (home / "skills").mkdir(parents=True)
        (home / "mycroft.conf").write_text("{}")
        d = SyncPlugin(bus=Bus(), config=dict(config or {}), state=home / "state",
                       settings_dir=home / "skills", user_config=str(home / "mycroft.conf"), auto=False)
        d.home = home
        d.skills = dict(skills or {})
        d._installed = lambda: ({n: {"v": v, "id": f"{n}.test"} for n, v in d.skills.items()},
                                {f"{n}.test": {"skillMetadata": {}} for n in d.skills})
        made.append(d)
        return d

    yield make
    for d in made:
        d.stopping.set()


def settings(device, skill):
    f = device.home / "skills" / skill / "settings.json"
    return json.loads(f.read_text()) if f.exists() else {}


def set_settings(device, skill, **values):
    f = device.home / "skills" / skill / "settings.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(dict(settings(device, skill), **values)))
