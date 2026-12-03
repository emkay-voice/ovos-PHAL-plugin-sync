"""Where the devices meet: a place that can list, read and write files.

A storage only ever sees sealed files named by device id in a folder named
by the group (crypto.group_id), so it learns how many devices there are and
when they write, and nothing else.

Built in: ``folder`` (a folder on the device: a mounted NAS, a Syncthing or
Nextcloud folder, Emkay Home's disk), ``webdav`` (Nextcloud, ownCloud, a NAS)
and ``github`` (a private repository; works from a browser too). Another
package can bring one with an entry point in the group ``ovos.sync.backend``
naming a class with the same methods.
"""
from importlib import metadata


class Backend:
    """Files in one folder of a storage."""
    #: the settings it needs; the ones in SECRET are never shown again
    FIELDS = ()
    SECRET = ()

    def __init__(self, config: dict, folder: str):
        self.config = config
        self.folder = folder

    def list(self) -> dict:
        """{file name: something that changes when the file does}"""
        raise NotImplementedError

    def read(self, name: str) -> bytes:
        raise NotImplementedError

    def write(self, name: str, data: bytes):
        raise NotImplementedError

    def describe(self) -> str:
        """Where it is, for people (no passwords)."""
        return self.__class__.__name__


class BackendError(RuntimeError):
    """The storage could not be reached, or said no."""


def known() -> dict:
    from ovos_phal_plugin_sync.backends.folder import FolderBackend
    from ovos_phal_plugin_sync.backends.github import GitHubBackend
    from ovos_phal_plugin_sync.backends.webdav import WebDAVBackend
    found = {"folder": FolderBackend, "webdav": WebDAVBackend, "github": GitHubBackend}
    try:
        for ep in metadata.entry_points(group="ovos.sync.backend"):
            found.setdefault(ep.name, ep.load())
    except Exception:
        pass
    return found


def make(config: dict, folder: str) -> Backend:
    kind = (config or {}).get("type", "")
    cls = known().get(kind)
    if cls is None:
        raise BackendError(f"unknown storage: {kind!r}")
    return cls(config, folder)
