"""Three devices that are one assistant."""
import json
from pathlib import Path

from conftest import ask, set_settings, settings
from ovos_phal_plugin_sync import CODE_PREFIX

COACH = "ovos-skill-exercise-coach.emkay-voice"


def group(make, storage):
    bedroom = make("bedroom")
    ask(bedroom, "ovos.sync.setup", name="Bedroom", **storage)
    code = ask(bedroom, "ovos.sync.pair")["code"]
    living = make("living")
    ask(living, "ovos.sync.join", code=code, name="Living room")
    work = make("work")
    ask(work, "ovos.sync.join", code=code, name="Work PC")
    return bedroom, living, work


def workouts_today(device):
    return len(ask(device, "ovos.sync.events", ns=COACH, kind="workout")["events"])


def test_the_fourth_workout_of_the_day(make, storage):
    bedroom, living, work = group(make, storage)
    for _ in range(3):
        ask(bedroom, "ovos.sync.event", ns=COACH, kind="workout", data={"program": "morning"})
    bedroom.sync()
    work.sync()
    assert workouts_today(work) == 3
    ask(work, "ovos.sync.event", ns=COACH, kind="workout", data={"program": "desk"})
    assert workouts_today(work) == 4                     # counted at once, before any sync
    events = ask(work, "ovos.sync.events", ns=COACH)["events"]
    assert [e["by"] for e in events] == ["Bedroom"] * 3 + ["Work PC"]
    assert events[-1]["here"] and not events[0]["here"]


def test_offline_is_normal_and_nothing_is_lost(make, storage, tmp_path):
    bedroom, living, work = group(make, storage)
    work.state["storage"] = {"type": "folder", "path": "/proc/no/such/place"}   # the work PC is off the net
    ask(work, "ovos.sync.event", ns=COACH, kind="workout", data={})
    ask(bedroom, "ovos.sync.event", ns=COACH, kind="workout", data={})
    work.sync()
    bedroom.sync()
    assert ask(work, "ovos.sync.status")["state"] == "offline"
    assert workouts_today(work) == 1 and workouts_today(bedroom) == 1
    work.state["storage"] = storage                    # back on the net
    work.sync()
    bedroom.sync()
    living.sync()
    assert workouts_today(work) == workouts_today(bedroom) == workouts_today(living) == 2
    assert ask(work, "ovos.sync.status")["state"] == "ok"


def test_the_storage_sees_only_noise(make, storage):
    bedroom, living, work = group(make, storage)
    ask(bedroom, "ovos.sync.event", ns=COACH, kind="workout", data={"program": "morning"})
    bedroom.sync()
    files = list(Path(storage["path"]).rglob("*.sealed"))
    assert len(files) == 3
    for f in files:
        assert b"workout" not in f.read_bytes() and b"Bedroom" not in f.read_bytes()


def test_a_setting_changed_anywhere_is_changed_everywhere(make, storage):
    bedroom = make("bedroom")
    set_settings(bedroom, COACH, music="funk", __mycroft_skill_firstrun=False)
    ask(bedroom, "ovos.sync.setup", name="Bedroom", **storage)     # the first brings its settings
    work = make("work")
    set_settings(work, COACH, music="piano", volume=3)
    ask(work, "ovos.sync.join", code=ask(bedroom, "ovos.sync.pair")["code"], name="Work PC")
    assert settings(work, COACH)["music"] == "funk"                 # one who joins takes the group's
    assert settings(work, COACH)["volume"] == 3                     # and keeps what the group never said
    set_settings(work, COACH, music="reggae")
    work.sync()
    bedroom.sync()
    assert settings(bedroom, COACH)["music"] == "reggae"
    assert bedroom.bus.last("ovos.sync.changed").data["settings"] == [COACH]
    assert "__mycroft_skill_firstrun" not in work.journal.data["settings"].get(COACH, {})
    bedroom.sync()
    work.sync()
    assert settings(work, COACH)["music"] == "reggae"               # and it does not bounce back


def test_a_setting_kept_to_one_device(make, storage):
    bedroom = make("bedroom", {"local_settings": [f"{COACH}:volume"]})
    ask(bedroom, "ovos.sync.setup", name="Bedroom", **storage)
    work = make("work")
    ask(work, "ovos.sync.join", code=ask(bedroom, "ovos.sync.pair")["code"])
    set_settings(bedroom, COACH, volume=9, music="jazz")
    bedroom.sync()
    work.sync()
    assert settings(work, COACH) == {"music": "jazz"}


def test_language_and_location_follow_you(make, storage):
    bedroom, living, work = group(make, storage)
    conf = work.home / "mycroft.conf"
    conf.write_text(json.dumps({"lang": "da-DK", "listener": {"wake_word": "hey_emkay"}}))
    work.sync()
    bedroom.sync()
    seen = json.loads((bedroom.home / "mycroft.conf").read_text())
    assert seen["lang"] == "da-DK" and "listener" not in seen       # only the person's keys travel


def test_skills_are_never_copied_by_themselves(make, storage):
    house = make("house", skills={"ovos-skill-home": "0.1.0"})   # a skill only the house has
    ask(house, "ovos.sync.setup", name="House", **storage)
    tablet = make("tablet")
    ask(tablet, "ovos.sync.join", code=ask(house, "ovos.sync.pair")["code"])
    house.skills["ovos-skill-exercise-coach"] = "0.1.0"           # installed on the house now
    house.sync()
    tablet.sync()
    assert not tablet.bus.all("ovos.pip.install")                 # an old tablet gets nothing by itself
    library = ask(tablet, "ovos.sync.status")["library"]
    assert library == [{"skill": "ovos-skill-exercise-coach", "here": False}]   # but it is in the library
    seen = {d["name"]: d for d in ask(tablet, "ovos.sync.status")["devices"]}
    assert set(seen["House"]["here"]) == {"ovos-skill-home", "ovos-skill-exercise-coach"}


def test_install_from_the_library_here(make, storage):
    bedroom, living, work = group(make, storage)
    work.skills["ovos-skill-jamband"] = "0.2.0"
    work.sync()
    bedroom.sync()
    ask(bedroom, "ovos.sync.install", skill="ovos-skill-jamband")
    assert bedroom.bus.last("ovos.pip.install").data == {"packages": ["ovos-skill-jamband"]}
    assert ask(bedroom, "ovos.sync.install", skill="something-else")["error"] == "sync.err.notInLibrary"
    ask(bedroom, "ovos.sync.forget", skill="ovos-skill-jamband")
    bedroom.sync()
    work.sync()
    assert ask(work, "ovos.sync.status")["library"] == []
    assert "ovos-skill-jamband" in work.skills                     # forgotten, not removed


def test_orders_are_carried_out_once_by_the_device_they_are_for(make, storage):
    bedroom, living, work = group(make, storage)
    order = work.journal.add_order(bedroom.me, "install", "ovos-skill-exercise-coach")
    work.journal.add_order(bedroom.me, "uninstall", "ovos-skill-not-there")
    work.sync()
    living.sync()
    assert not living.bus.all("ovos.pip.install")                 # not for the living room
    bedroom.sync()
    bedroom.sync()
    assert [m.data for m in bedroom.bus.all("ovos.pip.install")] == [{"packages": ["ovos-skill-exercise-coach"]}]
    assert not bedroom.bus.all("ovos.pip.uninstall")              # nothing to uninstall
    assert order["id"] in bedroom.journal.data["applied"]
    bedroom.skills["ovos-skill-exercise-coach"] = "0.1.0"         # the install went through
    work.journal.add_order(bedroom.me, "uninstall", "ovos-skill-exercise-coach")
    work.sync()
    bedroom.sync()
    assert bedroom.bus.last("ovos.pip.uninstall").data == {"packages": ["ovos-skill-exercise-coach"]}


def test_old_orders_are_not_carried_out(make, storage):
    bedroom, living, work = group(make, storage)
    order = work.journal.add_order(bedroom.me, "install", "ovos-skill-exercise-coach")
    order["t"] -= 30 * 86400
    work.sync()
    bedroom.sync()
    assert not bedroom.bus.all("ovos.pip.install") and order["id"] in bedroom.journal.data["applied"]


def test_values_newest_wins(make, storage):
    bedroom, living, work = group(make, storage)
    ask(bedroom, "ovos.sync.set", ns=COACH, key="last_program", value="morning")
    bedroom.sync()
    ask(work, "ovos.sync.set", ns=COACH, key="last_program", value="desk")
    work.sync()
    bedroom.sync()
    assert ask(bedroom, "ovos.sync.get", ns=COACH, key="last_program") == {"value": "desk"}
    living.sync()
    assert ask(living, "ovos.sync.get", ns=COACH)["values"] == {"last_program": "desk"}


def test_alone_works_and_keeps_its_events_when_it_joins(make, storage):
    bedroom = make("bedroom")
    ask(bedroom, "ovos.sync.event", ns=COACH, kind="workout", data={})
    assert ask(bedroom, "ovos.sync.status")["state"] == "alone"
    ask(bedroom, "ovos.sync.setup", name="Bedroom", **storage)
    work = make("work")
    ask(work, "ovos.sync.join", code=ask(bedroom, "ovos.sync.pair")["code"])
    assert workouts_today(work) == 1


def test_a_bad_code_or_storage_says_so(make, storage):
    d = make("d")
    assert ask(d, "ovos.sync.join", code="hello")["error"] == "sync.err.code"
    assert ask(d, "ovos.sync.join", code=CODE_PREFIX + "e30")["error"] == "sync.err.code"
    bad = ask(d, "ovos.sync.setup", type="webdav", url="not a url")
    assert bad["error"] == "sync.err.storage"
    assert not d.joined


def test_rename_and_leave(make, storage):
    bedroom, living, work = group(make, storage)
    ask(work, "ovos.sync.rename", device=work.me, name="Office")
    assert ask(work, "ovos.sync.rename", device=bedroom.me, name="x")["error"] == "sync.err.rename"
    work.sync()
    bedroom.sync()
    names = [d["name"] for d in ask(bedroom, "ovos.sync.status")["devices"]]
    assert names == ["Bedroom", "Living room", "Office"]
    status = ask(work, "ovos.sync.leave")
    assert status["alone"] and status["devices"] == [dict(status["devices"][0])] and "secret" not in work.state


def test_survives_a_restart(make, storage, tmp_path):
    bedroom, living, work = group(make, storage)
    ask(bedroom, "ovos.sync.event", ns=COACH, kind="workout", data={})
    bedroom.sync()
    work.sync()
    from ovos_phal_plugin_sync import SyncPlugin
    from conftest import Bus
    again = SyncPlugin(bus=Bus(), config={}, state=work.home / "state", settings_dir=work.home / "skills",
                       user_config=str(work.home / "mycroft.conf"), auto=False)
    assert again.me == work.me and workouts_today(again) == 1       # even before it reaches the storage


def test_the_code_as_a_link(make, storage):
    bedroom = make("bedroom", {"join_url": "https://my.example/#join="})
    ask(bedroom, "ovos.sync.setup", name="Bedroom", **storage)
    link = ask(bedroom, "ovos.sync.pair")["code"]
    assert link.startswith("https://my.example/#join=" + CODE_PREFIX)
    work = make("work")
    assert ask(work, "ovos.sync.join", code=link)["joined"]


def test_skills_are_found_where_ovos_registers_them():
    from ovos_plugin_manager.utils import PluginTypes
    from ovos_phal_plugin_sync import local
    assert PluginTypes.SKILL.value in local.SKILL_GROUPS


def test_it_looks_with_timers_not_a_waiting_thread(tmp_path, storage, monkeypatch):
    """Emkay has no threads: a Timer is a call on the page's event loop, and
    a thread that waits forever would hold the page. So: timers only."""
    import threading
    from conftest import Bus
    from ovos_phal_plugin_sync import SyncPlugin
    planned = []

    class Timer:
        def __init__(self, seconds, fn):
            self.seconds, self.fn, self.daemon = seconds, fn, False
        def start(self):
            planned.append(self)
        def cancel(self):
            planned.remove(self)
    monkeypatch.setattr(threading, "Timer", Timer)
    home = tmp_path / "d"
    (home / "skills").mkdir(parents=True)
    d = SyncPlugin(bus=Bus(), config={"interval": 30}, state=home / "state", settings_dir=home / "skills",
                   user_config=str(home / "x.json"), auto=True)
    d._installed = lambda: ({}, {})
    d.run()
    assert [t.seconds for t in planned] == [1]
    d.soon()
    assert [t.seconds for t in planned] == [3.0]          # replaced, not added
    planned[0].fn()
    assert [t.seconds for t in planned] == [30]           # and the next look planned
    d.shutdown()
    assert planned == []


def test_a_device_taken_off_the_list(make, storage):
    bedroom, living, work = group(make, storage)
    ask(bedroom, "ovos.sync.event", ns=COACH, kind="workout", data={})
    for d in (bedroom, living, work):
        d.sync()
    assert ask(work, "ovos.sync.remove", device=work.me)["error"] == "sync.err.remove"
    ask(work, "ovos.sync.remove", device=bedroom.me)   # the old tablet is gone
    work.sync()
    living.sync()
    names = lambda d: sorted(x["name"] for x in ask(d, "ovos.sync.status")["devices"])
    assert names(living) == names(work) == ["Living room", "Work PC"]
    assert workouts_today(living) == 1                 # what it did still counts


def test_one_taken_off_by_mistake_comes_back_when_it_syncs(make, storage):
    bedroom, living, work = group(make, storage)
    ask(work, "ovos.sync.remove", device=bedroom.me)
    work.sync()
    bedroom.sync()                                      # it is in use: it writes again
    work.sync()
    assert "Bedroom" in [x["name"] for x in ask(work, "ovos.sync.status")["devices"]]


def test_leaving_takes_it_off_the_others_list(make, storage):
    bedroom, living, work = group(make, storage)
    work.sync()
    ask(work, "ovos.sync.leave")
    bedroom.sync()
    assert "Work PC" not in [x["name"] for x in ask(bedroom, "ovos.sync.status")["devices"]]
    assert ask(work, "ovos.sync.status")["alone"]
