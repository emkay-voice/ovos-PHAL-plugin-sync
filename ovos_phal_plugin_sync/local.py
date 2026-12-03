"""This device's side: the skills' settings, the shared keys of mycroft.conf,
and which skills are installed - read so changes can be shared, and written
when another device changed them."""
import json
import os
import re
from importlib import metadata
from pathlib import Path

#: mycroft.conf keys that describe the person rather than the device
CONFIG_KEYS = ("lang", "secondary_langs", "location", "time_format", "date_format",
               "system_unit", "temperature_unit", "windspeed_unit", "precipitation_unit")
SKILL_GROUPS = ("opm.skills", "ovos.plugin.skill")
PIP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def skills_dir() -> Path:
    from ovos_config.meta import get_xdg_base
    from ovos_utils.xdg_utils import xdg_config_home
    return Path(xdg_config_home()) / get_xdg_base() / "skills"


class Settings:
    """settings.json of every skill, as {skill_id: {key: value}}."""

    def __init__(self, root: Path = None):
        self.root = Path(root) if root else skills_dir()

    def read(self) -> dict:
        out = {}
        if not self.root.is_dir():
            return out
        for f in self.root.glob("*/settings.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                out[f.parent.name] = data
        return out

    def write(self, skill_id: str, changes: dict):
        """Change some keys, keep the rest; the skill sees the file change
        (ovos-workshop watches it) and reads its settings again."""
        f = self.root / skill_id / "settings.json"
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.update(changes)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(".settings.json.sync")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f)


def _get(d: dict, dotted: str):
    for part in dotted.split("."):
        if not isinstance(d, dict) or part not in d:
            return None
        d = d[part]
    return d


def _nest(dotted: str, value) -> dict:
    out = value
    for part in reversed(dotted.split(".")):
        out = {part: out}
    return out


class Config:
    """The keys of the user's mycroft.conf that are shared (only what the user
    set there, never OVOS' defaults)."""

    def __init__(self, keys=CONFIG_KEYS, path: str = None, bus=None):
        self.keys = tuple(keys)
        self.path = path
        self.bus = bus

    def _user(self) -> dict:
        try:
            if self.path:
                return json.loads(Path(self.path).read_text(encoding="utf-8"))
            from ovos_config.models import MycroftUserConfig
            return dict(MycroftUserConfig())
        except Exception:
            return {}

    def read(self) -> dict:
        user = self._user()
        return {k: v for k in self.keys if (v := _get(user, k)) is not None}

    def write(self, key: str, value):
        from ovos_config.config import update_mycroft_config
        update_mycroft_config(_nest(key, value), path=self.path, bus=self.bus)


def installed_skills() -> dict:
    """{pip name: version} of the installed skills."""
    out = {}
    for group in SKILL_GROUPS:
        try:
            eps = metadata.entry_points(group=group)
        except Exception:
            continue
        for ep in eps:
            dist = getattr(ep, "dist", None)
            if dist is not None and PIP_NAME.match(dist.metadata["Name"] or ""):
                out[dist.metadata["Name"].lower().replace("_", "-")] = dist.version
    return out
