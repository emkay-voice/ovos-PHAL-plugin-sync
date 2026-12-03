"""Three devices, one assistant - the idea, run for real on this machine.

The bedroom, the living room and the work PC, each a real SyncPlugin on its
own bus, meeting in a folder (as they would in a GitHub repository or a
Nextcloud). The work PC is offline for a while. Run from the repository root:

    python tools/three_devices.py
"""
import json
import tempfile
from pathlib import Path

from ovos_bus_client.message import Message
from ovos_utils.fakebus import FakeBus

from ovos_phal_plugin_sync import SyncPlugin

COACH = "ovos-skill-exercise-coach.emkay-voice"
root = Path(tempfile.mkdtemp(prefix="ovos-sync-demo-"))
storage = {"type": "folder", "path": str(root / "storage")}


def device(name):
    home = root / name
    (home / "skills").mkdir(parents=True)
    (home / "mycroft.conf").write_text("{}")
    d = SyncPlugin(bus=FakeBus(), config={}, state=home / "state", settings_dir=home / "skills",
                   user_config=str(home / "mycroft.conf"), auto=False)
    d.home, d._installed = home, lambda: ({}, {})
    return d


def ask(d, msg_type, **data):
    answer = d.bus.wait_for_response(Message(msg_type, data), f"{msg_type}.response", timeout=5)
    return answer.data


def workouts(d):
    return ask(d, "ovos.sync.events", ns=COACH, kind="workout")["events"]


def say(d, text):
    print(f"  {d.state['name']:<12} {text}")


bedroom, living, work = device("bedroom"), device("living"), device("work")
print(f"\nThe storage: {storage['path']}\n")

print("Setting up")
ask(bedroom, "ovos.sync.setup", name="Bedroom", **storage)
code = ask(bedroom, "ovos.sync.pair")["code"]
say(bedroom, f"started sharing; its code is {len(code)} characters (shown as a QR in the panel)")
ask(living, "ovos.sync.join", code=code, name="Living room")
ask(work, "ovos.sync.join", code=code, name="Work PC")
say(living, "joined")
say(work, "joined")

print("\nMorning: three workouts in the bedroom; the work PC is off the net")
work.state["storage"] = {"type": "folder", "path": "/proc/not/reachable"}
for program in ("wake up", "stretch", "core"):
    ask(bedroom, "ovos.sync.event", ns=COACH, kind="workout", data={"program": program})
bedroom.sync()
work.sync()
say(bedroom, f"{len(workouts(bedroom))} workouts today")
say(work, f"{len(workouts(work))} workouts known - state: {ask(work, 'ovos.sync.status')['state']}")

print("\nAt work, still offline: a desk workout")
ask(work, "ovos.sync.event", ns=COACH, kind="workout", data={"program": "desk"})
say(work, f"counted here at once: {len(workouts(work))}")

print("\nThe work PC is back on the net")
work.state["storage"] = storage
work.sync()
n = workouts(work)
say(work, f"\"That was workout number {len(n)} today.\"  ({', '.join(e['by'] for e in n)})")

print("\nAt work you change the coach's music to reggae")
f = work.home / "skills" / COACH / "settings.json"
f.parent.mkdir(parents=True)
f.write_text(json.dumps({"music": "reggae"}))
work.sync()
bedroom.sync()
living.sync()
for d in (bedroom, living):
    seen = json.loads((d.home / "skills" / COACH / "settings.json").read_text())
    say(d, f"the coach's music is now {seen['music']}")

print("\nWhat the storage holds")
for p in sorted(Path(storage["path"]).rglob("*.sealed")):
    print(f"  {p.name}: {p.read_bytes()[:24].hex()}...  (sealed - nothing readable)")
print()
for d in (bedroom, living, work):
    d.stopping.set()
