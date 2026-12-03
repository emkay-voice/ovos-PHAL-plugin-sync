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
SKILL_GROUPS = ("opm.skill", "ovos.plugin.skill")   # as ovos-plugin-manager names them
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


def pip_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name or "").lower()


def _settingsmeta(module: str):
    """A skill's settingsmeta.json (or .yaml) beside its code, without importing it."""
    from importlib.util import find_spec
    try:
        spec = find_spec(module.split(".")[0])
        folder = Path(spec.origin).parent if spec and spec.origin else None
    except (ImportError, ValueError):
        return None
    for name in ("settingsmeta.json", "settingsmeta.yaml", "settingsmeta.yml"):
        f = folder / name if folder else None
        if f is None or not f.is_file():
            continue
        try:
            if name.endswith(".json"):
                return json.loads(f.read_text(encoding="utf-8"))
            import yaml
            return yaml.safe_load(f.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def installed_skills() -> tuple:
    """What is installed: ({pip name: {"v": version, "id": skill id}},
    {skill id: settingsmeta}) - read from the packages, nothing imported."""
    here, meta = {}, {}
    for group in SKILL_GROUPS:
        try:
            eps = metadata.entry_points(group=group)
        except Exception:
            continue
        for ep in eps:
            dist = getattr(ep, "dist", None)
            name = pip_name(dist.metadata["Name"]) if dist is not None else ""
            if not PIP_NAME.match(name) or name in here:
                continue
            here[name] = {"v": dist.version, "id": ep.name}
            form = _settingsmeta(ep.value.split(":")[0])
            if isinstance(form, dict):
                meta[ep.name] = form
    return here, meta
