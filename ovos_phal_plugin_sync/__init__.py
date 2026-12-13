"""ovos-PHAL-plugin-sync: several OpenVoiceOS devices that are one assistant.

The assistant on the work PC, the one in the living room and the one in the
bedroom share what is yours - the skills' settings, your language and
location, and what skills want remembered across devices (three workouts in
the bedroom this morning, so the one at work is number four) - with no
server of anybody's in between. They are synced, not connected: each may be
a different kind of device (an old tablet, a strong PC), so skills are not
copied between them; the person's **library** of skills is shared, and a
skill goes on a device when it is ordered to (from my.emkay.ai, or "install
here" on the device's own page). The devices meet in a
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
    ovos.sync.leave    {} -> forget the group on this device (and off the others' list)
    ovos.sync.remove   {"device"} -> take another device off the list
    ovos.sync.install  {"skill"} -> install a skill of the library here
    ovos.sync.forget   {"skill"} -> take a skill out of the library

Configuration, in mycroft.conf under PHAL.ovos-PHAL-plugin-sync (this
device's own, never shared):

    interval          60 seconds between looks at the storage
    share_settings    true: the skills' settings
    share_config      true: the keys in config_keys
    follow_orders     true: install and uninstall skills when told to from my.emkay.ai
    config_keys       lang, location, units, time and date formats
    local_settings    "skill_id:key" or "*:key" lines kept to this device
    keep_days         400: events older than this are let go
    join_url          "": the join code as it is; a distribution can make it a
                      link, e.g. "https://my.emkay.ai/#join=" - the code after
                      "#" never leaves the browser that opens it
"""
import base64
import hashlib
import json
import re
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
DEFAULTS = {"interval": 60, "share_settings": True, "share_config": True, "follow_orders": True,
            "config_keys": list(local.CONFIG_KEYS), "local_settings": [], "keep_days": 400, "join_url": ""}
#: orders older than this are not carried out any more (a device that was
#: away for a month should not start installing what was asked back then)
ORDER_DAYS = 14
#: warn this long before the storage's token runs out (#1)
EXPIRES_SOON = 21 * 86400

# A skill that isn't on PyPI comes with its order and its library entry
# (emkay-voice/ovos-PHAL-plugin-sync#2): a GitHub address, which OVOS' pip
# (and Emkay's) installs as it is, or a package – a skill made in Emkay
# Blocks, its wheel sealed with the group's secret in the storage, next to
# the devices' files: {"file": "pkg-<sha256>.sealed", "wheel": "<name>-<version>-py3-none-any.whl", "sha256"}
GITHUB = re.compile(r"^git\+https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}?(?:\.git)?"
                    r"(?:@[A-Za-z0-9._/-]{1,200})?$")
PACKAGE_FILE = re.compile(r"^pkg-[0-9a-f]{64}\.sealed$")
WHEEL = re.compile(r"^([A-Za-z0-9_.]+)-([A-Za-z0-9_.+!]+)-py3-none-any\.whl$")
#: a package is a skill, not a library: no bigger than this
PACKAGE_MAX = 20_000_000


def canonical(name: str) -> str:
    """A project's name as pip compares them: "ovos_skill_X" is "ovos-skill-x"."""
    return re.sub(r"[-_.]+", "-", name).lower()


def is_package_file(name: str) -> bool:
    """A sealed package in the storage, not a device's file."""
    return bool(PACKAGE_FILE.match(name))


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
        self.stopping = threading.Event()
        self._timer = None
        self._timer_lock = threading.Lock()
        self.last_sync = 0
        self.expires = None                    # when the storage's token runs out, if it says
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
                         ("ovos.sync.set", self.handle_set), ("ovos.sync.get", self.handle_get),
                         ("ovos.sync.install", self.handle_install), ("ovos.sync.forget", self.handle_forget),
                         ("ovos.sync.remove", self.handle_remove), ("ovos.sync.storage", self.handle_storage)]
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
        """The template starts this as a thread. It only plans the first look:
        the looks themselves are timers, not a thread that waits, so the
        plugin also runs where there are no threads (Emkay in a browser,
        where a Timer is a call on the page's event loop)."""
        if self._auto:
            self._plan(1)

    def _plan(self, seconds):
        """Look at the storage in `seconds` (instead of when planned before)."""
        with self._timer_lock:
            if self.stopping.is_set():
                return
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(seconds, self._look)
            self._timer.daemon = True
            self._timer.start()

    def _look(self):
        try:
            if self.joined:
                self.sync()
        except Exception as e:   # a failed look must not end the looking
            LOG.error(f"{NAME}: sync failed: {e!r}")
        self._plan(max(10, int(self.config.get("interval", 60))))

    def shutdown(self):
        self.stopping.set()
        with self._timer_lock:
            if self._timer is not None:
                self._timer.cancel()
        for topic, handler in self.handlers:
            self.bus.remove(topic, handler)
        super().shutdown()

    def soon(self):
        """Something changed here: write it in a moment (more may follow)."""
        if self._auto:
            self._plan(SETTLE)

    # -- this device's changes ------------------------------------------------

    def _current(self, section, group, key):
        """What the group says now, or None."""
        entries = self.view[section].get(group, {}) if section in ("values", "settings") else self.view[section]
        entry = entries.get(key)
        return entry if entry is None else entry.get("want" if section == "library" else "v")

    def scan(self, record=True):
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
        # what is installed here, for my.emkay.ai; a skill installed here
        # after the device joined goes in the person's library too, so it
        # can be put on the other devices (it is never put there by itself)
        here, meta = self._installed()
        self.journal.describe(here, meta)
        for name in set(here) - set(snap["skills"]):
            if record and self._current("library", "", name) is not True:
                self.journal.set_flat("library", name, {"want": True})
        snap["skills"] = {name: info.get("v") for name, info in here.items()}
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
        if self.config.get("follow_orders"):
            self.carry_out_orders()
        return changed

    def carry_out_orders(self):
        """Install or uninstall what this device was told to, once each.
        The order counts as carried out when it was sent on to OVOS' own
        installer (ovos.pip.install); whether it worked shows in what the
        device then has installed."""
        here = self.journal.data["here"]
        too_old = time.time() - ORDER_DAYS * 86400
        for order in self.view["orders"]:
            if order.get("to") != self.me or order["id"] in self.view["applied"]:
                continue
            skill = order.get("skill", "")
            if order.get("t", 0) >= too_old and local.PIP_NAME.match(skill):
                if order.get("do") == "install" and (order.get("package") or order.get("source")):
                    # one with a package or a GitHub address is a new version: installed even if here –
                    # and never a package of the same name from PyPI instead
                    spec = self.install_spec(skill, order)
                    if spec:
                        self.bus.emit(Message("ovos.pip.install", {"packages": [spec]}))
                elif order.get("do") == "install" and skill not in here:
                    self.bus.emit(Message("ovos.pip.install", {"packages": [skill]}))
                elif order.get("do") == "uninstall" and skill in here:
                    self.bus.emit(Message("ovos.pip.uninstall", {"packages": [skill]}))
            self.journal.applied(order["id"])
            self.view["applied"].add(order["id"])

    def install_spec(self, skill: str, entry: dict):
        """What to give OVOS' installer for a skill that isn't on PyPI – its
        GitHub address, or the path of its package's wheel, fetched from the
        storage and opened here – or None for one that is (its name).
        A package that can't be fetched now raises BackendError, so the order
        waits for the next look; one that isn't what it says is left out."""
        source = str(entry.get("source") or "")
        if GITHUB.match(source):
            return source
        pkg = entry.get("package")
        if not isinstance(pkg, dict):
            return None
        wheel, file, sha = str(pkg.get("wheel") or ""), str(pkg.get("file") or ""), str(pkg.get("sha256") or "")
        m = WHEEL.match(wheel)
        if not m or not is_package_file(file) or file != f"pkg-{sha}.sealed" or canonical(m.group(1)) != canonical(skill):
            LOG.warning(f"{NAME}: the package for {skill} is not one I can install: {pkg}")
            return None
        path = self.dir / "packages" / wheel
        if not (path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == sha):
            sealed = self._backend().read(file)
            if len(sealed) > PACKAGE_MAX * 2:
                LOG.warning(f"{NAME}: the package for {skill} is too big")
                return None
            try:
                blob = crypto.unseal(self.state["secret"], sealed)
            except crypto.SealError as e:
                LOG.warning(f"{NAME}: the package for {skill} is not ours: {e}")
                return None
            if hashlib.sha256(blob).hexdigest() != sha:
                LOG.warning(f"{NAME}: the package for {skill} is not the one ordered")
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
            # only the newest of a skill is kept here
            for old in path.parent.glob(f"{m.group(1)}-*.whl"):
                old.unlink()
            path.write_bytes(blob)
        return str(path)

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
                    if name == self._own_file() or self.others.get(name, {}).get("tag") == tag or is_package_file(name):
                        continue
                    try:
                        data = json.loads(crypto.unseal(self.state["secret"], backend.read(name)))
                    except (crypto.SealError, ValueError) as e:
                        LOG.warning(f"{NAME}: {name} is not one of ours: {e}")
                        continue
                    if isinstance(data, dict) and data.get("device") and data.get("device") != self.me:
                        self.others[name] = {"tag": tag, "data": data}
                self._save("others.json", self.others)
                self.expires = getattr(backend, "expires", None)
                self._take_newer_storage()
                if self._own_file() not in files:
                    self.journal.dirty = True        # new here, or the storage was emptied
                self._remerge()
                if self.view["removed"].get(self.me, {}).get("t", -1) >= self.journal.data["seen"]:
                    self.journal.dirty = True        # taken off the list, but in use: back on it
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
            installed = {n: info.get("v") for n, info in self._installed()[0].items()}
            self.state.update(secret=secret, storage=storage, name=name,
                              snap={"settings": {}, "config": {}, "skills": installed})
            self.journal.data["name"] = name
            self.journal.dirty = True
            self.others = {}
            # the one who starts the group brings its settings; one who joins
            # takes the group's. What is installed is only described, never
            # put in the library: only what is installed from now on is.
            self.scan(record=own_settings)
            self._save("journal.json", self.journal.data)
            self._remerge()

    # -- a new token or password, in one place (#1) ------------------------

    def _take_newer_storage(self):
        """A member changed the storage's token or password while the old one
        still worked: its sealed file says so ({"t", "st"} under "storage").
        Take the newest that is newer than ours - once it is checked to work -
        and say it on in our own file, so a device that reads only ours gets it
        too. Nothing to join again, and the key stays the same."""
        mine = self.state.get("storage_t", 0)
        newest = None
        for other in self.others.values():
            entry = (other.get("data") or {}).get("storage")
            if isinstance(entry, dict) and entry.get("t", 0) > mine and isinstance(entry.get("st"), dict) \
                    and (newest is None or entry["t"] > newest["t"]):
                newest = entry
        if newest is None or newest["st"] == self.state["storage"]:
            return
        try:
            make_backend(newest["st"], crypto.group_id(self.state["secret"])).list()
        except BackendError as e:
            LOG.warning(f"{NAME}: a new token for the storage doesn't work here: {e}")
            return
        self._use_storage(newest["st"], newest["t"])
        LOG.info(f"{NAME}: the storage's token was changed on another device: using it")

    def _use_storage(self, storage, when):
        self.state["storage"] = storage
        self.state["storage_t"] = when
        self.journal.data["storage"] = {"t": when, "st": storage}
        self.journal.dirty = True
        self._save("state.json", self.state)

    def handle_storage(self, message):
        """A new token (GitHub) or password (WebDAV) for the same storage,
        pasted on one device while the old one still works: checked, used
        here, and handed to the others in this device's sealed file."""
        if not self.joined:
            return self._answer(message, {"error": "sync.err.alone"})
        current = dict(self.state["storage"])
        cls = known_backends().get(current.get("type", ""))
        secrets = getattr(cls, "SECRET", ()) if cls else ()
        new = {k: str(message.data.get(k) or "").strip() for k in secrets if str(message.data.get(k) or "").strip()}
        if not new:
            return self._answer(message, {"error": "sync.err.storage", "detail": "nothing new"})
        storage = {**current, **new}
        try:
            make_backend(storage, crypto.group_id(self.state["secret"])).list()
        except BackendError as e:
            return self._answer(message, {"error": "sync.err.storage", "detail": str(e)[:300]})
        with self.lock:
            self._use_storage(storage, time.time())
        self._now()
        self._answer(message, self.status())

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
        self._answer(message, {"code": (self.config.get("join_url") or "") + self.join_code()})

    def handle_code(self, message):
        if not self.joined:
            return self._answer(message, {"error": "sync.err.alone"})
        text = self.join_code() + "\n"
        self._answer(message, {"data": base64.b64encode(text.encode()).decode()})

    def handle_join(self, message):
        code = "".join((message.data.get("code") or "").split())
        if "join=" in code:                     # the code as a link (join_url)
            from urllib.parse import unquote
            code = unquote(code.split("join=", 1)[1].split("&", 1)[0])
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

    def handle_remove(self, message):
        """Take a device off the list. What it did (its events) still counts;
        if it is still in use, it is back on the list when it writes again."""
        device = message.data.get("device", "")
        if not device or device == self.me:
            return self._answer(message, {"error": "sync.err.remove"})
        with self.lock:
            self.journal.set_flat("removed", device, {})
            self._save("journal.json", self.journal.data)
            self._remerge()
        self.soon()
        self._answer(message, {})

    def handle_leave(self, message):
        with self.lock:
            if self.joined:
                # off the others' list too: say so in this device's own file
                # before forgetting the group, if the storage can be reached
                self.journal.set_flat("removed", self.me, {"t": time.time() + 1})
                try:
                    sealed = crypto.seal(self.state["secret"], json.dumps(self.journal.data, ensure_ascii=False).encode())
                    self._backend().write(self._own_file(), sealed)
                except BackendError as e:
                    LOG.info(f"{NAME}: could not tell the others this device left: {e}")
                self.journal.data["removed"].pop(self.me, None)
                self._save("journal.json", self.journal.data)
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
        """Sync now, and answer when it is done (the voice says how it went)."""
        def now():
            self.sync()
            self._answer(message, self.status())
        if self._auto:
            threading.Thread(target=now, daemon=True).start()
        else:
            now()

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
        for d in devices:
            if d["me"] and not d["seen"]:
                # this device has not written yet: it is in step with itself
                d["seen"] = self.last_sync or time.time()
        devices.sort(key=lambda d: (not d["me"], d["name"].lower()))
        expires = getattr(self, "expires", None)
        soon = bool(expires and expires - time.time() < EXPIRES_SOON)
        return {"joined": self.joined, "alone": not self.joined, "state": state, "name": self.state["name"],
                "expires": expires, "expires_soon": soon,
                "device": self.me, "storage": storage, "last": self.last_sync, "problem": self.problem,
                "detail": self.problem_detail, "devices": devices, "others": len(devices) - 1,
                "spaces": journal.namespaces(self.view), "library": self.library()}

    def library(self) -> list:
        """The person's skills, and whether each is on this device."""
        here = self.journal.data["here"]
        return sorted(({"skill": name, "here": name in here} for name, entry in self.view["library"].items()
                       if entry.get("want")), key=lambda r: (r["here"], r["skill"]))

    def handle_install(self, message):
        """Install a skill of the person's library on this device."""
        skill = message.data.get("skill", "")
        entry = self.view["library"].get(skill)
        if entry is None or not local.PIP_NAME.match(skill):
            return self._answer(message, {"error": "sync.err.notInLibrary"})
        spec = skill
        if entry.get("package") or entry.get("source"):
            # made in Emkay Blocks, or from GitHub: as it came, never PyPI's of the same name
            try:
                spec = self.install_spec(skill, entry)
            except BackendError as e:
                return self._answer(message, {"error": "sync.err.storage", "detail": str(e)[:300]})
            if not spec:
                return self._answer(message, {"error": "sync.err.notInLibrary"})
        self.bus.emit(Message("ovos.pip.install", {"packages": [spec]}))
        self._answer(message, {})

    def handle_forget(self, message):
        """Take a skill out of the library (it stays where it is installed)."""
        skill = message.data.get("skill", "")
        with self.lock:
            self.journal.set_flat("library", skill, {"want": False})
            self._save("journal.json", self.journal.data)
            self._remerge()
        self.soon()
        self._answer(message, {})

    def handle_status(self, message):
        self._answer(message, self.status())

    def handle_form(self, message):
        """What the start and join forms show: this device's name, and the
        storage in use without its password or token."""
        storage = dict(self.state.get("storage") or {"type": "github"})
        cls = known_backends().get(storage.get("type"))
        for key in getattr(cls, "SECRET", ()):
            storage.pop(key, None)
        # joined: the forms to join or start sharing are only shown while not
        self._answer(message, dict(storage, name=self.state["name"], joined=self.joined))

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
