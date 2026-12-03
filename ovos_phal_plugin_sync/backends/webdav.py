"""WebDAV: Nextcloud, ownCloud, most NAS boxes.

For Nextcloud use an app password and the address
``https://<cloud>/remote.php/dav/files/<user>/<a folder>``. From a browser
(Emkay) the server must also allow the page's origin (CORS); Nextcloud does
not by default.
"""
import re
from urllib.parse import unquote

import requests

from ovos_phal_plugin_sync.backends import Backend, BackendError

TIMEOUT = 20


class WebDAVBackend(Backend):
    FIELDS = ("url", "user", "password")
    SECRET = ("password",)

    def __init__(self, config, folder):
        super().__init__(config, folder)
        if not config.get("url", "").startswith(("https://", "http://")):
            raise BackendError("WebDAV needs an http(s) address")
        self.base = config["url"].rstrip("/") + "/" + folder + "/"
        self.auth = (config.get("user", ""), config.get("password", "")) if config.get("user") else None

    def _call(self, method, url, **kw):
        try:
            r = requests.request(method, url, auth=self.auth, timeout=TIMEOUT, **kw)
        except requests.RequestException as e:
            raise BackendError(str(e)) from e
        return r

    def list(self):
        r = self._call("PROPFIND", self.base, headers={"Depth": "1"})
        if r.status_code == 404:
            parent = self.base.rstrip("/").rsplit("/", 1)[0] + "/"
            self._call("MKCOL", parent)
            made = self._call("MKCOL", self.base)
            if made.status_code not in (201, 405):
                raise BackendError(f"WebDAV: could not make the folder ({made.status_code})")
            return {}
        if r.status_code not in (207, 200):
            raise BackendError(f"WebDAV said {r.status_code}")
        found = {}
        for resp in re.findall(r"<(?:\w+:)?response\b.*?</(?:\w+:)?response>", r.text, re.S):
            href = re.search(r"<(?:\w+:)?href>([^<]+)<", resp)
            if not href:
                continue
            name = unquote(href.group(1).rstrip("/").rsplit("/", 1)[-1])
            if name.endswith(".sealed"):
                tag = re.search(r"<(?:\w+:)?getetag>([^<]+)<", resp) or re.search(
                    r"<(?:\w+:)?getlastmodified>([^<]+)<", resp)
                found[name] = tag.group(1) if tag else ""
        return found

    def read(self, name):
        r = self._call("GET", self.base + name)
        if r.status_code != 200:
            raise BackendError(f"WebDAV said {r.status_code} for {name}")
        return r.content

    def write(self, name, data):
        r = self._call("PUT", self.base + name, data=data,
                       headers={"Content-Type": "application/octet-stream"})
        if r.status_code not in (200, 201, 204):
            raise BackendError(f"WebDAV said {r.status_code} writing {name}")

    def describe(self):
        return re.sub(r"//[^/@]*@", "//", self.config["url"])
