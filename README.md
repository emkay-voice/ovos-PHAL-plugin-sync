# <img src='https://raw.githubusercontent.com/emkay-voice/ovos-PHAL-plugin-sync/main/res/icon.png' width='50' height='50' style='vertical-align:bottom'/> ovos-PHAL-plugin-sync

Several OpenVoiceOS devices that are **one assistant** – the one on the work
PC, the one in the living room and the one in the bedroom – without Home
Assistant, without a server of anybody's, and without them having to be on
the same network.

> Events, values, the skills' settings, language/location/units and
> installing/removing skills are shared; storages: a folder, WebDAV and a
> private GitHub repository; a page in the control panel with a QR code to
> add devices. See [docs/DESIGN.md](https://github.com/emkay-voice/ovos-PHAL-plugin-sync/blob/main/docs/DESIGN.md) for what is still open.

Made for [Emkay](https://github.com/emkay-voice/emkay) – where it is "My
Emkay" – and works with any OpenVoiceOS: it is a plain PHAL plugin that
talks on the bus, nothing in it is Emkay's.

## The idea

You do three workouts with the exercise coach in the bedroom in the morning.
At work you start a workout on the PC, and the coach says *"that's number four
today"*. You change the coach's music at work – the bedroom has it too.

They are **synced, not connected** – and they can be very different: an old
tablet in the bedroom cannot take what the work PC can. So skills are not
copied between them. Your skills are kept in a **library**, and you choose
which device gets which – from [my.emkay.ai](https://github.com/emkay-voice/my)
or with *Install here* on the device's own page.

- **You choose where the devices meet**: a private GitHub repository (free,
  works everywhere, also in a browser – the default), your own Nextcloud or
  NAS over WebDAV, or a folder all of them can reach.
- **Every device writes only its own file** there, and reads the others'. Two
  devices never write the same file, so there is nothing to lock and nothing
  to overwrite, and the simplest storage will do.
- **Everything is sealed** with a secret only your devices know (encrypted
  and authenticated). The storage sees how many devices there are and when
  they write – nothing else. A file nobody with the secret made is refused.
- **Offline is normal.** Each device works on its own and catches up when it
  can reach the storage. The work PC that can only sometimes get out is not a
  problem, it is the case this is built for.
- **Nothing gets lost.** What happened (a workout) is an *event*: appended,
  never overwritten, so a device that was offline all morning still adds its
  own when it comes back. What you *chose* (a setting) is a value: the newest
  change wins.

## Adding a device

On the first device, open the control panel's **My devices** page and start
sharing – with the help on the page for making a private GitHub repository
and a token for it. Then **Show the code**: a QR code. On the next device,
scan it (or download the code as a file and paste it in) under **Join**.
The code is the key to everything you share, so it is never shown as text on
the page, only as a QR code or a file you ask for.

Who starts the group brings their settings; a device that joins takes the
group's, and keeps its own events.

## When the token runs out

GitHub says when a token runs out, and the page shows it – a few weeks before,
it says so. Make a new token for the same repository and paste it under
**A new token or password** (Advanced) on any one device, while the old one
still works: it is checked, used there, and handed to the others inside that
device's sealed file. Each device that syncs in time switches by itself;
nothing is joined again and the key stays the same. The same goes for a new
WebDAV password. A device that missed the window can't read anything new and
needs the code again.

Not yet: locking out a lost device (a new key as well as a new token) – a
lost phone still has both, so that needs a key per device to hand the new
one over (#1).

## What is shared

| | | |
|---|---|---|
| The skills' **settings** | `settings.json` of every skill | newest change wins, per setting |
| Language, location, units | `lang`, `location`, `time_format`, `date_format`, `system_unit`, … in mycroft.conf | newest change wins |
| Your **library** of skills | a skill installed on any device (after it joined) or added from my.emkay.ai | never installed anywhere by itself |
| **Orders** | "install / uninstall this skill on the bedroom device", from my.emkay.ai | carried out once, by that device only, within 14 days |
| Skills **not on PyPI** | one made in [Emkay Blocks](https://blocks.emkay.ai) (its wheel, sealed, in the storage as `pkg-<sha256>.sealed`) or a GitHub address, with its order and in the library | the device fetches, checks and opens it, and installs it the normal OVOS way – never a PyPI package of the same name instead |
| What **skills** share | events and values on the bus, below | events: all of them; values: newest wins |

Kept to each device, always: microphone and speaker, wake word, voices,
the listener, PHAL plugins' settings – anything that is about the device and
not about you. Settings whose name starts with `__` are never shared, and a
device can keep more to itself (`local_settings`).

## For skills

On the bus; every query is answered as `<type>.response`. `ns` is the
skill's own name, usually its skill id.

```
ovos.sync.event    {"ns", "kind", "data"}       -> {"id"}       something happened
ovos.sync.events   {"ns", "kind"?, "since"?}    -> {"events": [{"id", "t", "kind", "data", "by", "device", "here"}]}
ovos.sync.set      {"ns", "key", "value"}       -> {}           remember a value
ovos.sync.get      {"ns", "key"?}               -> {"value"} or {"values": {...}}
ovos.sync.changed  {"ns": [...], "settings": [...], "config": [...]}   another device changed something
```

It works on a device that shares with nobody too, so a skill can use it
always: it then simply remembers on the one device, and when the device
joins others, what it remembered comes along.

The exercise coach, counting today's workouts on all your devices:

```python
import time
from ovos_bus_client.message import Message

def workouts_today(self):
    midnight = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    answer = self.bus.wait_for_response(
        Message("ovos.sync.events", {"ns": self.skill_id, "kind": "workout", "since": midnight}),
        "ovos.sync.events.response", timeout=2)
    return len(answer.data["events"]) if answer else None   # None: no sync plugin

def workout_done(self, program):
    self.bus.emit(Message("ovos.sync.event",
                          {"ns": self.skill_id, "kind": "workout", "data": {"program": program}}))
```

## The control panel

The **My devices** page, in the everyday part of the menu. On top: whether
this device shares and where, the devices with their names (rename this one),
your skills (*Install here*), **Add another device** (the QR code), and – only
while this device doesn't share yet – **Join** and **Start sharing**. Folded
away under **Advanced**: the code as a file, help choosing a storage, what the
skills share, and what this device shares. A panel that doesn't know the fold
yet shows it all as one page.

## Configuration

In mycroft.conf under `PHAL.ovos-PHAL-plugin-sync` – this device's own, never
shared. The page writes it.

| key | default | |
|---|---|---|
| `interval` | `60` | seconds between looks at the storage (a change here is written within seconds) |
| `share_settings` | `true` | the skills' settings |
| `share_config` | `true` | the keys in `config_keys` |
| `follow_orders` | `true` | install and uninstall skills when ordered to from my.emkay.ai |
| `config_keys` | language, location, units, formats | which mycroft.conf keys travel |
| `local_settings` | `[]` | `skill_id:key` or `*:key`: settings kept to this device |
| `keep_days` | `400` | events older than this are let go |
| `join_url` | `""` | makes the join code a link: Emkay sets `https://app.emkay.ai/#join=`, so scanning the QR code with a phone's camera opens its Emkay, which joins; copied, the link can still be pasted under Join, and my.emkay.ai logs in with it. The code is after `#`, so it never leaves the browser that opens it |

The group's secret and the storage's token or password are kept in the
plugin's own state file (`~/.local/state/ovos-sync/state.json`, readable only
by the user), never in mycroft.conf, so they never show in the panel.

## Try it

```
pip install -e ".[test]"
python tools/three_devices.py     # three devices, a workout counted across them, one offline
pytest tests
```

## Goes with

- [my.emkay.ai](https://github.com/emkay-voice/my) – My Emkay: your devices,
  the skills on each, your library of skills and their settings, from any
  browser. One more member of the group, with no server of its own.
- [ovos-skill-my-devices](https://github.com/emkay-voice/ovos-skill-my-devices)
  – *"sync with my other devices"*, *"when did you last sync?"*, *"which
  devices are you together with?"*

## Questions and ideas

Ask, share an idea or show what you made in [Emkay's discussions](https://github.com/orgs/emkay-voice/discussions) – reading needs no account. Something that doesn't work goes in this repo's [issues](https://github.com/emkay-voice/ovos-PHAL-plugin-sync/issues).

## License

Apache-2.0. Made by [emkay-voice](https://github.com/emkay-voice), maintained by Andreas Lorensen.
