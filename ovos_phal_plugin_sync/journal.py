"""What one member has to say, and what all of them say together.

Every member writes **only its own file** in the shared storage, and reads
everybody else's. No two write the same file, so there is nothing to lock
and nothing to overwrite, and the dumbest storage will do (a folder, WebDAV,
a GitHub repository). One that has been offline for a day simply has more to
say when it comes back.

A member is a device (an assistant) or a page that looks after the devices
(``kind`` "device" or "page", e.g. my.emkay.ai). Its file holds:

    device, name, kind, seen  who it is and when it last wrote
    events      [{"id", "t", "ns", "kind", "data"}]    what happened: appended, never changed
    values      {ns: {key: {"v", "t"}}}                a skill's shared values
    settings    {skill_id: {key: {"v", "t"}}}          the skills' settings
    config      {key: {"v", "t"}}                      shared mycroft.conf keys
    library     {pip name: {"want": bool, "t", "source"?, "package"?}}   the skills the person has, to put on devices
                (one that isn't on PyPI: its GitHub address, or its sealed package in the storage)
    removed     {member id: {"t"}}                     members taken off the list (until they write again)
    orders      [{"id", "t", "to", "do", "skill", "source"?, "package"?}]   install/uninstall a skill on one device
    applied     [order id, ...]                        orders this device has carried out
    here        {pip name: {"v": version, "id": skill id}}   (a device) what is installed on it now
    meta        {skill id: settingsmeta}               (a device) its skills' settings forms

Put together (merge):

- events and orders are the union of everybody's, by id, in time order - so
  a workout done on the bedroom Emkay and one done at work are both counted,
  however late the work PC comes online;
- values, settings, config, library and removed: the newest change wins, per key (the
  time, then the member id so every member picks the same one);
- here, meta and applied stay each device's own: they say what it is.
"""
import copy
import time

VERSION = 1
KEEP_APPLIED = 300


def empty(device: str, name: str, kind: str = "device") -> dict:
    return {"v": VERSION, "device": device, "name": name, "kind": kind, "seen": 0, "seq": 0,
            "events": [], "values": {}, "settings": {}, "config": {}, "library": {},
            "orders": [], "applied": [], "here": {}, "meta": {}, "removed": {}}


class Journal:
    """This member's own file, changed only through these methods."""

    def __init__(self, data: dict):
        self.data = data
        for key, value in empty("", "").items():   # files from before a field existed
            self.data.setdefault(key, copy.deepcopy(value))
        self.data.pop("skills", None)               # 0.0.1a1's automatic installs, gone
        self.dirty = False

    @property
    def device(self) -> str:
        return self.data["device"]

    def _next_id(self) -> str:
        self.data["seq"] += 1
        return f"{self.device}:{self.data['seq']}"

    def add_event(self, ns: str, kind: str, data: dict, t: float = None) -> dict:
        event = {"id": self._next_id(), "t": t or time.time(), "ns": ns, "kind": kind, "data": data or {}}
        self.data["events"].append(event)
        self.dirty = True
        return event

    def add_order(self, to: str, do: str, skill: str, **how) -> dict:
        """how: source (a GitHub address) or package ({"file", "wheel", "sha256"}), for a skill not on PyPI."""
        order = {"id": self._next_id(), "t": time.time(), "to": to, "do": do, "skill": skill,
                 **{k: v for k, v in how.items() if k in ("source", "package") and v}}
        self.data["orders"].append(order)
        self.dirty = True
        return order

    def applied(self, order_id: str):
        self.data["applied"] = (self.data["applied"] + [order_id])[-KEEP_APPLIED:]
        self.dirty = True

    def set(self, section: str, group: str, key: str, value, t: float = None):
        """One value in values/settings (group = ns or skill id)."""
        self.data[section].setdefault(group, {})[key] = {"v": value, "t": t or time.time()}
        self.dirty = True

    def set_flat(self, section: str, key: str, entry: dict):
        """One value in config/library."""
        self.data[section][key] = dict(entry, t=entry.get("t") or time.time())
        self.dirty = True

    def describe(self, here: dict, meta: dict):
        """What is installed on this device now, and its settings forms."""
        if here != self.data["here"] or meta != self.data["meta"]:
            self.data["here"], self.data["meta"] = here, meta
            self.dirty = True

    def forget_before(self, t: float):
        """Events and orders older than ``t`` go, so the file does not grow forever."""
        for section in ("events", "orders"):
            keep = [e for e in self.data[section] if e["t"] >= t]
            if len(keep) != len(self.data[section]):
                self.data[section] = keep
                self.dirty = True

    def stamped(self) -> dict:
        self.data["seen"] = time.time()
        return self.data


def _newer(a: dict, a_dev: str, b: dict, b_dev: str) -> bool:
    return (a.get("t", 0), a_dev) > (b.get("t", 0), b_dev)


def merge(files: list) -> dict:
    """All the members' files as one view."""
    out = {"events": [], "orders": [], "values": {}, "settings": {}, "config": {}, "library": {}, "removed": {},
           "devices": [], "meta": {}, "applied": set()}
    seen_ids = set()
    winner = {}  # (section, group, key) -> member that wrote what is there
    for f in sorted(files, key=lambda f: f.get("device", "")):
        dev, name = f.get("device", ""), f.get("name", f.get("device", ""))
        here = f.get("here", {})
        out["devices"].append({"device": dev, "name": name, "kind": f.get("kind", "device"),
                               "seen": f.get("seen", 0), "events": len(f.get("events", [])),
                               "skills": len(here), "here": here})
        out["meta"][dev] = f.get("meta", {})
        out["applied"].update(f.get("applied", []))
        for section in ("events", "orders"):
            for e in f.get(section, []):
                if e.get("id") not in seen_ids:
                    seen_ids.add(e.get("id"))
                    out[section].append(dict(e, device=dev, by=name))
        for section in ("values", "settings"):
            for group, entries in f.get(section, {}).items():
                for key, entry in entries.items():
                    have = out[section].setdefault(group, {}).get(key)
                    if have is None or _newer(entry, dev, have, winner[(section, group, key)]):
                        out[section][group][key] = copy.deepcopy(entry)
                        winner[(section, group, key)] = dev
        for section in ("config", "library", "removed"):
            for key, entry in f.get(section, {}).items():
                have = out[section].get(key)
                if have is None or _newer(entry, dev, have, winner[(section, "", key)]):
                    out[section][key] = copy.deepcopy(entry)
                    winner[(section, "", key)] = dev
    for section in ("events", "orders"):
        out[section].sort(key=lambda e: (e.get("t", 0), e.get("id", "")))
    # a member taken off the list is not shown; what it did still counts. One
    # that writes again after it was removed is in use, and is shown again
    out["devices"] = [d for d in out["devices"]
                      if d["seen"] > out["removed"].get(d["device"], {}).get("t", -1)]
    out["winners"] = winner
    return out


def events(view: dict, ns: str, kind: str = None, since: float = None) -> list:
    return [e for e in view["events"] if e.get("ns") == ns and (kind is None or e.get("kind") == kind)
            and (since is None or e.get("t", 0) >= since)]


def namespaces(view: dict) -> list:
    """What is shared, per namespace, for the control panel."""
    by_ns = {}
    for e in view["events"]:
        row = by_ns.setdefault(e.get("ns", ""), {"ns": e.get("ns", ""), "events": 0, "last": 0, "values": 0})
        row["events"] += 1
        row["last"] = max(row["last"], e.get("t", 0))
    for ns, entries in view["values"].items():
        row = by_ns.setdefault(ns, {"ns": ns, "events": 0, "last": 0, "values": 0})
        row["values"] = len(entries)
        row["last"] = max([row["last"]] + [e.get("t", 0) for e in entries.values()])
    return sorted(by_ns.values(), key=lambda r: r["ns"])
