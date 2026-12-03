"""What one device has to say, and what all of them say together.

Every device writes **only its own file** in the shared storage, and reads
everybody else's. No two devices ever write the same file, so there is
nothing to lock and nothing to overwrite, and the dumbest storage will do (a
folder, WebDAV, a GitHub repository). A device that has been offline for a
day simply has more to say when it comes back.

A device's file holds:

    device, name, seen      who it is and when it last wrote
    events                  what happened: appended, never changed
                            [{"id", "t", "ns", "kind", "data"}]
    values                  {ns: {key: {"v", "t"}}}   a skill's shared values
    settings                {skill_id: {key: {"v", "t"}}}  skills' settings
    config                  {"lang": {"v", "t"}, ...}  shared mycroft.conf keys
    skills                  {pip name: {"want": bool, "t"}}  installed or removed

Put together (merge):

- events are the union of everybody's, by id, in time order - so a workout
  done on the bedroom Emkay and one done at work are both counted, however
  late the work PC comes online;
- values, settings, config and skills: the newest change wins, per key (the
  time, then the device id so every device picks the same one).
"""
import copy
import itertools
import time

VERSION = 1
LWW = ("values", "settings", "config", "skills")


def empty(device: str, name: str) -> dict:
    return {"v": VERSION, "device": device, "name": name, "seen": 0, "seq": 0,
            "events": [], "values": {}, "settings": {}, "config": {}, "skills": {}}


class Journal:
    """This device's own file, changed only through these methods."""

    def __init__(self, data: dict):
        self.data = data
        self.dirty = False

    @property
    def device(self) -> str:
        return self.data["device"]

    def add_event(self, ns: str, kind: str, data: dict, t: float = None) -> dict:
        self.data["seq"] += 1
        event = {"id": f"{self.device}:{self.data['seq']}", "t": t or time.time(),
                 "ns": ns, "kind": kind, "data": data or {}}
        self.data["events"].append(event)
        self.dirty = True
        return event

    def set(self, section: str, group: str, key: str, value, t: float = None):
        """One value in values/settings (group = ns or skill id)."""
        self.data[section].setdefault(group, {})[key] = {"v": value, "t": t or time.time()}
        self.dirty = True

    def set_flat(self, section: str, key: str, entry: dict):
        """One value in config/skills."""
        self.data[section][key] = dict(entry, t=entry.get("t") or time.time())
        self.dirty = True

    def forget_before(self, t: float):
        """Events older than ``t`` go, so the file does not grow forever."""
        keep = [e for e in self.data["events"] if e["t"] >= t]
        if len(keep) != len(self.data["events"]):
            self.data["events"] = keep
            self.dirty = True

    def stamped(self) -> dict:
        self.data["seen"] = time.time()
        return self.data


def _newer(a: dict, a_dev: str, b: dict, b_dev: str) -> bool:
    return (a.get("t", 0), a_dev) > (b.get("t", 0), b_dev)


def merge(files: list) -> dict:
    """All the devices' files as one view."""
    out = {"events": [], "values": {}, "settings": {}, "config": {}, "skills": {}, "devices": []}
    seen_ids = set()
    winner = {}  # (section, group, key) -> device that wrote what is there
    for f in sorted(files, key=lambda f: f.get("device", "")):
        dev = f.get("device", "")
        out["devices"].append({"device": dev, "name": f.get("name", dev), "seen": f.get("seen", 0),
                               "events": len(f.get("events", []))})
        for e in f.get("events", []):
            if e.get("id") not in seen_ids:
                seen_ids.add(e.get("id"))
                out["events"].append(dict(e, device=dev, by=f.get("name", dev)))
        for section in ("values", "settings"):
            for group, entries in f.get(section, {}).items():
                for key, entry in entries.items():
                    have = out[section].setdefault(group, {}).get(key)
                    if have is None or _newer(entry, dev, have, winner[(section, group, key)]):
                        out[section][group][key] = copy.deepcopy(entry)
                        winner[(section, group, key)] = dev
        for section in ("config", "skills"):
            for key, entry in f.get(section, {}).items():
                have = out[section].get(key)
                if have is None or _newer(entry, dev, have, winner[(section, "", key)]):
                    out[section][key] = copy.deepcopy(entry)
                    winner[(section, "", key)] = dev
    out["events"].sort(key=lambda e: (e.get("t", 0), e.get("id", "")))
    out["winners"] = winner
    return out


def events(view: dict, ns: str, kind: str = None, since: float = None) -> list:
    return [e for e in view["events"] if e.get("ns") == ns and (kind is None or e.get("kind") == kind)
            and (since is None or e.get("t", 0) >= since)]


def namespaces(view: dict) -> list:
    """What is shared, per namespace, for the control panel."""
    by_ns = {}
    for ns, group in itertools.groupby(sorted(view["events"], key=lambda e: e.get("ns", "")),
                                       key=lambda e: e.get("ns", "")):
        group = list(group)
        by_ns[ns] = {"ns": ns, "events": len(group), "last": max(e.get("t", 0) for e in group), "values": 0}
    for ns, entries in view["values"].items():
        row = by_ns.setdefault(ns, {"ns": ns, "events": 0, "last": 0, "values": 0})
        row["values"] = len(entries)
        row["last"] = max([row["last"]] + [e.get("t", 0) for e in entries.values()])
    return sorted(by_ns.values(), key=lambda r: r["ns"])
