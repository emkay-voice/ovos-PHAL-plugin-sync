"""A folder the device can write to: a mounted NAS share, a folder Syncthing
or the Nextcloud client keeps in step, or a disk on Emkay Home."""
import os
from pathlib import Path

from ovos_phal_plugin_sync.backends import Backend, BackendError


class FolderBackend(Backend):
    FIELDS = ("path",)

    def __init__(self, config, folder):
        super().__init__(config, folder)
        if not config.get("path"):
            raise BackendError("a folder needs a path")
        self.root = Path(os.path.expanduser(config["path"])) / folder

    def list(self):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            return {p.name: p.stat().st_mtime_ns for p in self.root.glob("*.sealed")}
        except OSError as e:
            raise BackendError(str(e)) from e

    def read(self, name):
        try:
            return (self.root / name).read_bytes()
        except OSError as e:
            raise BackendError(str(e)) from e

    def write(self, name, data):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self.root / f".{name}.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, self.root / name)
        except OSError as e:
            raise BackendError(str(e)) from e

    def describe(self):
        return str(Path(self.config["path"]))
