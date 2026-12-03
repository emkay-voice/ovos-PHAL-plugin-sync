# Design

How ovos-PHAL-plugin-sync is built, why, and what is still open.

## OpenVoiceOS, not Emkay

It started as "My Emkay": an Emkay on the work PC, one in the living room and
one in the bedroom that are one Emkay, without Emkay Home or Home Assistant
(the work PC can't always reach home). Nothing about that is Emkay's, so it
is a plain OVOS PHAL plugin:

- it talks on the bus and reads files every OVOS has (`settings.json`,
  mycroft.conf, the installed packages);
- it installs and removes skills with OVOS' own `ovos.pip.install` /
  `ovos.pip.uninstall`;
- its page is a `controlpanel.json` the stock control panel draws.

Emkay can call it "My Emkay" in its own menu. Emkay Home, a Raspberry Pi with
OVOS and an Emkay in a browser can be in the same group.

## One file per device

The storage holds one sealed file per device, in a folder named by the group:

```
ovos-sync/<group id>/<device id>.sealed
```

A device writes only its own file and reads the others'. That rules out the
hard parts of syncing: no locks, no lost writes when two devices write at
once, and the storage needs no logic – list, read, write is all a backend has
to do. A device that was offline writes everything it has when it is back.

The group id is derived from the secret (an HMAC), so one storage can hold
several groups and the folder name gives nothing away.

## What a device's file holds, and how they are put together

```
device, name, seen
events     [{"id": "<device>:<seq>", "t", "ns", "kind", "data"}]   appended, never changed
values     {ns: {key: {"v", "t"}}}
settings   {skill_id: {key: {"v", "t"}}}
config     {key: {"v", "t"}}
skills     {pip name: {"want": bool, "t"}}
```

- **Events** are merged as the union by id – a grow-only set, the simplest
  CRDT there is. That is what makes counting right whatever was offline.
- **Values, settings, config, skills** are last-writer-wins registers per
  key: the newest time wins, ties broken by device id so every device picks
  the same. Clocks on phones and PCs are good enough for "what did I choose
  last"; for counting, use events.

### No echo

A setting another device changed is written here, then seen by the next
scan of this device. A change is only noted as this device's own when it
differs from what the group already says, so nothing bounces back and forth.
The same holds for skills: when another device installed one and it is
installed here, this device does not announce it again.

### Skills: a library and orders, not copies

The devices are synced, not connected, and they differ: an old tablet in
the bedroom cannot run what the work PC can. So no skill is ever installed
anywhere by itself. Instead:

- the person has a **library** (newest change wins per skill): every skill
  installed on one of the devices after it joined, and what is added from
  my.emkay.ai;
- an **order** says "install / uninstall this skill on that device". Any
  member can write one (my.emkay.ai does); the device it is for carries it
  out once, through OVOS' own `ovos.pip.install`, and lists it as `applied`.
  Orders older than 14 days are let go, so a device that was away for a month
  does not start installing old wishes;
- every device describes what is installed on it (`here`) and its skills'
  settings forms (`meta`, from settingsmeta), so my.emkay.ai can show them;
- a skill that isn't on PyPI comes with its order and its library entry
  (emkay-voice/blocks#67): a `source` (a GitHub address, which pip installs
  as it is) or a `package` – the wheel of a skill made in Emkay Blocks,
  sealed like the members' files and put in the storage as
  `pkg-<sha256 of the wheel>.sealed`, with `{"file", "wheel", "sha256"}` in
  the order. The device fetches it, checks that it opens with the group's
  secret, that it is the wheel the order names and that the wheel is the
  skill the order is for, keeps it in its state folder and gives its path to
  `ovos.pip.install`. Such an order is a new version, so it is carried out
  even if the skill is there; and when the package is not what it says, the
  order is let go – a PyPI package of the same name is never installed
  instead. A package file is no member's file: merging skips them.

## Sealing

Every file is encrypted and authenticated with the group's secret before it
leaves the device (encrypt-then-MAC: HMAC-SHA256 as a key stream in counter
mode under a random nonce, and an HMAC-SHA256 tag over all of it). Only the
standard library is used, so it runs unchanged in a browser (Pyodide) and on
a Pi with nothing native to build. The first byte is the format version, so
it can move to AES-GCM when a browser build has `cryptography`.

The secret is 32 random bytes. It travels only in the join code – a QR code
on the page, or a file the user asks for – together with the storage's
address and token, since the joining device needs both.

## Backends

| | works from a browser | notes |
|---|---|---|
| `github` | yes (GitHub's API allows any page) | the default in the panel; a private repo + a fine-grained token for it alone |
| `webdav` | only if the server allows the page (CORS) | Nextcloud, ownCloud, NAS |
| `folder` | no | a NAS share, a Syncthing folder, Emkay Home's disk |

Another package can bring one: an entry point in the group
`ovos.sync.backend` naming a class with `list`, `read`, `write`, `describe`.

## Open

- **my.emkay.ai** ([emkay-voice/my](https://github.com/emkay-voice/my)) is a
  member of kind "page": devices, their skills, the library, orders.
- **Emkay**: ship it in Emkay's build; a "My Emkay" entry in Emkay's menu;
  scanning the join code with the camera (Emkay already reads QR cards).
- **Emkay Home as the meeting place**: Emkay Home could serve WebDAV under
  its own address, so a house with Home needs no GitHub – but the work PC
  then needs to reach Home, which is the case this started from.
- **Google Drive, OneDrive, Dropbox**: their "app folders" would be the
  easiest for most people, but each needs an app registered with them
  (OAuth). We don't run services, so this is only worth it if it can be done
  without one.
- **Removing a device for good** (a lost phone): today you would start a new
  group. Later: a new secret handed to the remaining devices.
- **Several people** on one device (the living room is everybody's): today a
  group is one person. Emkay Home is the place for a household.
- **The coach first**: ovos-skill-exercise-coach counting workouts across
  devices is the first real user of the events.
- **How often**: 60 seconds and a few seconds after a change is a guess;
  GitHub allows 5000 calls an hour, so it is far from a limit.
