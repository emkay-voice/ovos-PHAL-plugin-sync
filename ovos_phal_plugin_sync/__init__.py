"""ovos-PHAL-plugin-sync: several OpenVoiceOS devices that are one assistant.

The assistant on the work PC, the one in the living room and the one in the
bedroom share what is yours - the skills' settings, your language and
location, the skills you install, and what skills want remembered across
devices (three workouts in the bedroom this morning, so the one at work is
number four) - with no server of anybody's in between: the devices meet in a
storage **you** pick (a folder, WebDAV/Nextcloud, a private GitHub
repository), every device writing only its own file, sealed with a secret
only your devices know. Each device works on its own and catches up when it
can reach the storage; being offline is normal, not an error.

For skills, on the bus (answers are ``<type>.response``):

    ovos.sync.event    {"ns", "kind", "data"}       -> {"id"}   remember that it happened
    ovos.sync.events   {"ns", "kind"?, "since"?}    -> {"events": [{"t", "kind", "data", "by", ...}]}
    ovos.sync.set      {"ns", "key", "value"}       -> {}       a shared value, newest wins
    ovos.sync.get      {"ns", "key"?}               -> {"value"} or {"values"}
    ovos.sync.changed  {"ns": [...], "settings": [...], "config": [...]}   (sent when others changed something)

``ns`` is the skill's own name (its skill id). Events are what to count with
- they are never lost or overwritten, whichever device was offline - and
values are for "the last thing I chose".

For the control panel and setting it up:

    ovos.sync.status   {} -> joined, state, storage, devices, what is shared
    ovos.sync.setup    {"type", ...storage, "name"} start a group on this device
    ovos.sync.pair     {} -> {"code"}   the code another device joins with (a QR)
    ovos.sync.code     {} -> {"data"}   the same code as a file
    ovos.sync.join     {"code", "name"}
    ovos.sync.now      {} -> sync now
    ovos.sync.rename   {"device", "name"}
    ovos.sync.leave    {} -> forget the group on this device

Configuration, in mycroft.conf under PHAL.ovos-PHAL-plugin-sync (this
device's own, never shared):

    interval          60 seconds between looks at the storage
    share_settings    true: the skills' settings
    share_config      true: the keys in config_keys
    share_skills      true: installing and removing skills
    config_keys       lang, location, units, time and date formats
    not_here          skills (pip names) this device does not follow
    local_settings    "skill_id:key" or "*:key" lines kept to this device
    keep_days         400: events older than this are let go
"""
import base64
import json
import threading
import time
import uuid
from pathlib import Path

from ovos_bus_client.message import Message
from ovos_plugin_manager.templates.phal import PHALPlugin, PHALValidator
from ovos_utils.log import LOG

from ovos_phal_plugin_sync import crypto, journal, local
from ovos_phal_plugin_sync.backends import BackendError, make as make_backend, known as known_backends

NAME = "ovos-PHAL-plugin-sync"
NAME_MAX = 40
CODE_PREFIX = "OVOS-SYNC-1:"
#: after a change on this device, wait this long for more before writing (s)
SETTLE = 3.0
DEFAULTS = {"interval": 60, "share_settings": True, "share_config": True, "share_skills": True,
            "config_keys": list(local.CONFIG_KEYS), "not_here": [], "local_settings": [], "keep_days": 400}


def default_name() -> str:
    import platform
    node = (platform.node() or "").split(".")[0]
    return node[:NAME_MAX] if node and node not in ("localhost", "emscripten") else "This device"


def state_dir() -> Path:
    from ovos_utils.xdg_utils import xdg_state_home
    return Path(xdg_state_home()) / "ovos-sync"


class SyncValidator(PHALValidator):
    @staticmethod
    def validate(config=None):
        return (config or {}).get("enabled", True) is not False


class SyncPlugin(PHALPlugin):
    validator = SyncValidator

    def __init__(self, bus=None, config=None, state=None, settings_dir=None, user_config=None, auto=True):
        self._auto = auto                      # False in tests: no thread, sync() by hand
        self.dir = Path(state) if state else state_dir()
        self.lock = threading.RLock()
        self.poke = threading.Event()
        self.stopping = threading.Event()
        self.last_sync = 0
        self.problem = ""                      # a key of the page's words, or ""
        self.problem_detail = ""
        self._settings_dir = settings_dir
        self._user_config = user_config
        self.state = self._load("state.json") or {}
        if not self.state.get("device"):
            # a device is a group of one until it joins others: skills can use
            # the events and values from the start, and keep them when it joins
            self.state.update(device=uuid.uuid4().hex[:12], name=default_name())
            self._save("state.json", self.state)
        self.journal = journal.Journal(self._load("journal.json") or
                                       journal.empty(self.state["device"], self.state["name"]))
        # the others' files as last read (file name -> {"tag", "data"}), so
        # what they said still counts while the storage cannot be reached
        self.others = (self._load("others.json") or {}) if self.joined else {}
        self._asked = set()                    # skills asked for since start
        self._remerge()
        if config is None:
            from ovos_config import Configuration
            config = Configuration().get("PHAL", {}).get(NAME, {})
        # everything is in place before the template starts the thread (run)
        super().__init__(bus=bus, name=NAME, config=dict(DEFAULTS, **config))
        self.handlers = [("ovos.sync.status", self.handle_status), ("ovos.sync.setup", self.handle_setup),
                         ("ovos.sync.pair", self.handle_pair), ("ovos.sync.code", self.handle_code),
                         ("ovos.sync.join", self.handle_join), ("ovos.sync.now", self.handle_now),
                         ("ovos.sync.rename", self.handle_rename), ("ovos.sync.leave", self.handle_leave),
                         ("ovos.sync.reload", self.handle_reload), ("ovos.sync.form", self.handle_form),
                         ("ovos.sync.event", self.handle_event), ("ovos.sync.events", self.handle_events),
                         ("ovos.sync.set", self.handle_set), ("ovos.sync.get", self.handle_get)]
        for topic, handler in self.handlers:
            self.bus.on(topic, handler)

    # -- files of this device -------------------------------------------------

    def _load(self, name):
        try:
            return json.loads((self.dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _save(self, name, data):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f".{name}.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.dir / name)
        if name == "state.json":
            try:
                (self.dir / name).chmod(0o600)   # it holds the secret
            except OSError:
                pass

    @property
    def joined(self) -> bool:
        return bool(self.state.get("secret"))

    @property
    def me(self) -> str:
        return self.state["device"]

    def _own_file(self) -> str:
        return f"{self.me}.sealed"

    def _remerge(self):
        self.view = journal.merge([self.journal.data] + [o["data"] for o in self.others.values()])

    def _backend(self):
        return make_backend(self.state["storage"], crypto.group_id(self.state["secret"]))

    def _settings(self):
        return local.Settings(self._settings_dir)

    def _config(self):
        return local.Config(self.config["config_keys"], path=self._user_config, bus=self.bus)

    def _installed(self) -> dict:
        return local.installed_skills()

    def _kept_here(self, skill_id, key) -> bool:
        lines = set(self.config.get("local_settings") or [])
        return key.startswith("__") or f"{skill_id}:{key}" in lines or f"*:{key}" in lines

    # -- the loop --------------------------------------------------------------

    def run(self):
        if not self._auto:
            return
        while not self.stopping.is_set():
            if self.joined:
                self.sync()
            self.poke.wait(max(10, int(self.config.get("interval", 60))))
            if self.poke.is_set():
                self.poke.clear()
                self.stopping.wait(SETTLE)

    def shutdown(self):
        self.stopping.set()
        self.poke.set()
        for topic, handler in self.handlers:
            self.bus.remove(topic, handler)
        super().shutdown()

    def soon(self):
        self.poke.set()

    # -- this device's changes ------------------------------------------------

    def _current(self, section, group, key):
        """What the group says now, or None."""
        entries = self.view[section].get(group, {}) if section in ("values", "settings") else self.view[section]
        entry = entries.get(key)
        return entry if entry is None else entry.get("want" if section == "skills" else "v")

    def scan(self, record=True, record_skills=True):
        """Note what changed here since the last look, as this device's own
        changes. A change that only repeats what the group already says (a
        setting another device made, written here) is not noted again."""
        snap = self.state.setdefault("snap", {"settings": {}, "config": {}, "skills": {}})
        if self.config.get("share_settings"):
            for skill, values in self._settings().read().items():
                old = snap["settings"].setdefault(skill, {})
                for key, value in values.items():
                    if self._kept_here(skill, key) or old.get(key, object()) == value:
                        continue
                    old[key] = value
                    if record and self._current("settings", skill, key) != value:
                        self.journal.set("settings", skill, key, value)
        if self.config.get("share_config"):
            for key, value in self._config().read().items():
                if snap["config"].get(key, object()) == value:
                    continue
                snap["config"][key] = value
                if record and self._current("config", "", key) != value:
                    self.journal.set_flat("config", key, {"v": value})
        if self.config.get("share_skills"):
            now = self._installed()
            before = snap["skills"]
            for name in set(now) | set(before):
                here = name in now
                if (name in before) == here:
                    continue
                if record and record_skills and self._current("skills", "", name) != here:
                    self.journal.set_flat("skills", name, {"want": here})
                if here:
                    before[name] = now[name]
                else:
                    before.pop(name, None)
        self._save("state.json", self.state)

    # -- the others' changes -------------------------------------------------

    def apply(self):
        """Make this device what the group says, where another device said it
        last. Returns what changed here, for ovos.sync.changed."""
        snap = self.state["snap"]
        changed = {"settings": [], "config": []}
        if self.config.get("share_settings"):
            here = self._settings().read()
            for skill, entries in self.view["settings"].items():
                todo = {}
                for key, entry in entries.items():
                    if self.view["winners"][("settings", skill, key)] == self.me or self._kept_here(skill, key):
                        continue
                    if here.get(skill, {}).get(key, object()) != entry["v"]:
                        todo[key] = entry["v"]
                if todo:
                    self._settings().write(skill, todo)
                    snap["settings"].setdefault(skill, {}).update(todo)
                    changed["settings"].append(skill)
        if self.config.get("share_config"):
            here = self._config().read()
            for key, entry in self.view["config"].items():
                if key not in self.config["config_keys"] or self.view["winners"][("config", "", key)] == self.me:
                    continue
                if here.get(key, object()) != entry["v"]:
                    self._config().write(key, entry["v"])
                    snap["config"][key] = entry["v"]
                    changed["config"].append(key)
        if self.config.get("share_skills"):
            installed = self._installed()
            for name, entry in self.view["skills"].items():
                if (self.view["winners"][("skills", "", name)] == self.me or name in self.config["not_here"]
                        or not local.PIP_NAME.match(name) or (name, entry["want"]) in self._asked):
                    continue
                if entry["want"] and name not in installed:
                    self._asked.add((name, True))
                    self.bus.emit(Message("ovos.pip.install", {"packages": [name]}))
                elif not entry["want"] and name in installed:
                    self._asked.add((name, False))
                    self.bus.emit(Message("ovos.pip.uninstall", {"packages": [name]}))
        return changed

    def sync(self):
        """Look at the storage once: read what is new from the others, take
        it in, and write this device's own file if it has something new."""
        if not self.joined:
            return
        with self.lock:
            before_ids = {e["id"] for e in self.view["events"]}
            before_values = json.dumps(self.view["values"], sort_keys=True, default=str)
            self.scan()
            keep = float(self.config.get("keep_days") or 400) * 86400
            self.journal.forget_before(time.time() - keep)
            try:
                backend = self._backend()
                files = backend.list()
                for name, tag in files.items():
                    if name == self._own_file() or self.others.get(name, {}).get("tag") == tag:
                        continue
                    try:
                        data = json.loads(crypto.unseal(self.state["secret"], backend.read(name)))
                    except (crypto.SealError, ValueError) as e:
                        LOG.warning(f"{NAME}: {name} is not one of ours: {e}")
                        continue
                    if isinstance(data, dict) and data.get("device") and data.get("device") != self.me:
                        self.others[name] = {"tag": tag, "data": data}
                self._save("others.json", self.others)
                if self._own_file() not in files:
                    self.journal.dirty = True        # new here, or the storage was emptied
                self._remerge()
                changed = self.apply()
                if self.journal.dirty:
                    sealed = crypto.seal(self.state["secret"],
                                         json.dumps(self.journal.stamped(), ensure_ascii=False).encode())
                    backend.write(self._own_file(), sealed)
                    self.journal.dirty = False
                self.problem, self.problem_detail = "", ""
                self.last_sync = time.time()
            except BackendError as e:
                self.problem, self.problem_detail = "storage", str(e)[:300]
                LOG.info(f"{NAME}: the storage could not be reached: {e}")
                self._remerge()
                changed = {"settings": [], "config": []}
            self._save("journal.json", self.journal.data)
            self._remerge()
            new_ns = sorted({e["ns"] for e in self.view["events"]
                             if e["id"] not in before_ids and e["device"] != self.me})
            if json.dumps(self.view["values"], sort_keys=True, default=str) != before_values:
                new_ns = sorted(set(new_ns) | {ns for ns, entries in self.view["values"].items()
                                               if any(self.view["winners"][("values", ns, k)] != self.me
                                                      for k in entries)})
            if new_ns or changed["settings"] or changed["config"]:
                self.bus.emit(Message("ovos.sync.changed", {"ns": new_ns, **changed}))

    # -- starting, joining, leaving -----------------------------------------

    def _storage_from(self, data: dict) -> dict:
        cls = known_backends().get(data.get("type", ""))
        if cls is None:
            raise BackendError("unknown storage")
        return {"type": data["type"], **{k: str(data.get(k) or "").strip() for k in cls.FIELDS}}

    def _start_group(self, secret, storage, name, own_settings):
        """Use this group from now on; check the storage answers first."""
        make_backend(storage, crypto.group_id(secret)).list()
        with self.lock:
            name = (name or "").strip()[:NAME_MAX] or self.state.get("name") or default_name()
            self.state.update(secret=secret, storage=storage, name=name,
                              snap={"settings": {}, "config": {}, "skills": {}})
            self.journal.data["name"] = name
            self.journal.dirty = True
            self.others = {}
            # the one who starts the group brings its settings; one who joins
            # takes the group's. Installed skills are never pushed at others:
            # only installing and removing from now on is shared.
            self.scan(record=own_settings, record_skills=False)
            self._save("journal.json", self.journal.data)
            self._remerge()

    def _answer(self, message, data):
        self.bus.emit(message.response(data))

    def handle_setup(self, message):
        try:
            storage = self._storage_from(message.data)
            self._start_group(crypto.new_secret(), storage, message.data.get("name"), own_settings=True)
        except BackendError as e:
            return self._answer(message, {"error": "sync.err.storage", "detail": str(e)[:300]})
        self._now()
        self._answer(message, self.status())

    def join_code(self) -> str:
        raw = json.dumps({"s": self.state["secret"], "st": self.state["storage"]}, separators=(",", ":"))
        return CODE_PREFIX + base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")

    def handle_pair(self, message):
        if not self.joined:
            return self._answer(message, {"error": "sync.err.alone"})
        self._answer(message, {"code": self.join_code()})

    def handle_code(self, message):
        if not self.joined:
            return self._answer(message, {"error": "sync.err.alone"})
        text = self.join_code() + "\n"
        self._answer(message, {"data": base64.b64encode(text.encode()).decode()})

    def handle_join(self, message):
        code = "".join((message.data.get("code") or "").split())
        try:
            if not code.startswith(CODE_PREFIX):
                raise ValueError
            body = code[len(CODE_PREFIX):]
            raw = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
            secret, storage = raw["s"], raw["st"]
            crypto.group_id(secret)
        except (ValueError, KeyError, TypeError, crypto.SealError):
            return self._answer(message, {"error": "sync.err.code"})
        try:
            self._start_group(secret, storage, message.data.get("name"), own_settings=False)
        except BackendError as e:
            return self._answer(message, {"error": "sync.err.storage", "detail": str(e)[:300]})
        self._now()
        self._answer(message, self.status())

    def handle_leave(self, message):
        with self.lock:
            for key in ("secret", "storage", "snap"):
                self.state.pop(key, None)
            self.others = {}
            self._save("state.json", self.state)
            self._save("others.json", {})
            self._remerge()
        self._answer(message, self.status())

    def handle_rename(self, message):
        name = (message.data.get("name") or "").strip()[:NAME_MAX]
        if not name or message.data.get("device", self.me) != self.me:
            return self._answer(message, {"error": "sync.err.rename"})
        with self.lock:
            self.state["name"] = self.journal.data["name"] = name
            self.journal.dirty = True
            self._save("state.json", self.state)
            self._save("journal.json", self.journal.data)
            self._remerge()
        self.soon()
        self._answer(message, {})

    def _now(self):
        if self._auto:
            self.soon()
        else:
            self.sync()

    def handle_now(self, message):
        if self._auto:
            threading.Thread(target=self.sync, daemon=True).start()
        else:
            self.sync()
        self._answer(message, self.status())

    def handle_reload(self, message):
        self.config = dict(DEFAULTS, **(message.data.get("config") or {}))
        self.soon()

    def status(self) -> dict:
        state = "alone" if not self.joined else ("offline" if self.problem else ("ok" if self.last_sync else "waiting"))
        storage = ""
        if self.joined:
            try:
                storage = self._backend().describe()
            except BackendError:
                storage = self.state["storage"].get("type", "")
        devices = [dict(d, me=d["device"] == self.me) for d in self.view["devices"]]
        devices.sort(key=lambda d: (not d["me"], d["name"].lower()))
        return {"joined": self.joined, "alone": not self.joined, "state": state, "name": self.state["name"],
                "device": self.me, "storage": storage, "last": self.last_sync, "problem": self.problem,
                "detail": self.problem_detail, "devices": devices, "others": len(devices) - 1,
                "spaces": journal.namespaces(self.view)}

    def handle_status(self, message):
        self._answer(message, self.status())

    def handle_form(self, message):
        """What the start and join forms show: this device's name, and the
        storage in use without its password or token."""
        storage = dict(self.state.get("storage") or {"type": "github"})
        cls = known_backends().get(storage.get("type"))
        for key in getattr(cls, "SECRET", ()):
            storage.pop(key, None)
        self._answer(message, dict(storage, name=self.state["name"]))

    # -- for skills --------------------------------------------------------

    def handle_event(self, message):
        ns, kind = message.data.get("ns"), message.data.get("kind")
        if not ns or not kind:
            return self._answer(message, {"error": "ns and kind are needed"})
        with self.lock:
            event = self.journal.add_event(str(ns), str(kind), message.data.get("data") or {})
            self._save("journal.json", self.journal.data)
            self._remerge()
        self.soon()
        self._answer(message, {"id": event["id"]})

    def handle_events(self, message):
        found = journal.events(self.view, message.data.get("ns"), message.data.get("kind"),
                               message.data.get("since"))
        self._answer(message, {"events": [dict(e, here=e["device"] == self.me) for e in found]})

    def handle_set(self, message):
        ns, key = message.data.get("ns"), message.data.get("key")
        if not ns or not key:
            return self._answer(message, {"error": "ns and key are needed"})
        with self.lock:
            self.journal.set("values", str(ns), str(key), message.data.get("value"))
            self._save("journal.json", self.journal.data)
            self._remerge()
        self.soon()
        self._answer(message, {})

    def handle_get(self, message):
        entries = self.view["values"].get(message.data.get("ns"), {})
        if message.data.get("key"):
            entry = entries.get(message.data["key"])
            return self._answer(message, {"value": entry["v"] if entry else None})
        self._answer(message, {"values": {k: e["v"] for k, e in entries.items()}})
