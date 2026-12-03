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


def test_skills_from_before_the_group_are_not_pushed(make, storage):
    house = make("house", skills={"ovos-skill-home": "0.1.0"})   # a skill only the house has
    ask(house, "ovos.sync.setup", name="House", **storage)
    living = make("living")
    ask(living, "ovos.sync.join", code=ask(house, "ovos.sync.pair")["code"])
    house.sync()
    living.sync()
    assert not living.bus.all("ovos.pip.install")


def test_installing_and_removing_from_now_on_is_shared(make, storage):
    bedroom, living, work = group(make, storage)
    for d in (bedroom, living, work):
        d.sync()
    bedroom.skills["ovos-skill-exercise-coach"] = "0.1.0"   # installed on the bedroom one now
    bedroom.sync()
    living.sync()
    assert living.bus.last("ovos.pip.install").data == {"packages": ["ovos-skill-exercise-coach"]}
    living.sync()
    assert len(living.bus.all("ovos.pip.install")) == 1     # asked once
    living.skills["ovos-skill-exercise-coach"] = "0.1.0"    # the install went through
    living.sync()
    assert "ovos-skill-exercise-coach" not in living.journal.data["skills"]   # no echo
    del bedroom.skills["ovos-skill-exercise-coach"]          # removed again
    bedroom.sync()
    living.sync()
    assert living.bus.last("ovos.pip.uninstall").data == {"packages": ["ovos-skill-exercise-coach"]}


def test_a_device_can_say_not_here(make, storage):
    bedroom = make("bedroom")
    ask(bedroom, "ovos.sync.setup", name="Bedroom", **storage)
    work = make("work", {"not_here": ["ovos-skill-jamband"]})
    ask(work, "ovos.sync.join", code=ask(bedroom, "ovos.sync.pair")["code"])
    bedroom.sync()
    bedroom.skills["ovos-skill-jamband"] = "0.2.0"
    bedroom.sync()
    work.sync()
    assert not work.bus.all("ovos.pip.install")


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
