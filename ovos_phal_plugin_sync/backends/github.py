"""A private GitHub repository, through GitHub's API.

It works from a browser as well as from a device (GitHub's API allows any
page to call it), and costs nothing. Make a **private** repository and a
fine-grained token for that repository only, with *Contents: read and
write*. The files are sealed, so even the repository shows only noise.

Each write is a commit, so the repository is also a history.
"""
import base64
from urllib.parse import quote

import requests

from ovos_phal_plugin_sync.backends import Backend, BackendError

API = "https://api.github.com"
TIMEOUT = 20


class GitHubBackend(Backend):
    FIELDS = ("repo", "token")
    SECRET = ("token",)

    def __init__(self, config, folder):
        super().__init__(config, folder)
        repo = (config.get("repo") or "").strip().strip("/")
        if repo.startswith("https://github.com/"):
            repo = repo[len("https://github.com/"):]
        if repo.count("/") != 1 or not config.get("token"):
            raise BackendError("GitHub needs owner/repository and a token")
        self.repo = repo
        self.dir = f"{config.get('path', 'ovos-sync').strip('/')}/{folder}"
        self.headers = {"Authorization": f"Bearer {config['token']}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"}
        self.shas = {}
        self.expires = None             # when the token runs out, once GitHub has said

    def _url(self, name=""):
        path = self.dir + ("/" + name if name else "")
        return f"{API}/repos/{self.repo}/contents/{quote(path)}"

    def _call(self, method, url, **kw):
        try:
            r = requests.request(method, url, headers=self.headers, timeout=TIMEOUT, **kw)
        except requests.RequestException as e:
            raise BackendError(str(e)) from e
        # GitHub says on every answer when a fine-grained token runs out
        # ("2027-01-12 10:00:00 +0100"): kept, so the devices can warn (#1)
        when = (getattr(r, "headers", None) or {}).get("github-authentication-token-expiration")
        if when:
            try:
                from datetime import datetime
                self.expires = datetime.strptime(when.replace(" UTC", " +0000"), "%Y-%m-%d %H:%M:%S %z").timestamp()
            except ValueError:
                pass
        return r

    def list(self):
        r = self._call("GET", self._url())
        if r.status_code == 404:
            if self._call("GET", f"{API}/repos/{self.repo}").status_code == 404:
                raise BackendError("GitHub: no such repository, or the token may not see it")
            return {}
        if r.status_code != 200:
            raise BackendError(f"GitHub said {r.status_code}: {r.text[:200]}")
        self.shas = {f["name"]: f["sha"] for f in r.json() if f.get("name", "").endswith(".sealed")}
        return dict(self.shas)

    def read(self, name):
        r = self._call("GET", self._url(name))
        if r.status_code != 200:
            raise BackendError(f"GitHub said {r.status_code} for {name}")
        body = r.json()
        self.shas[name] = body.get("sha")
        if body.get("content"):
            return base64.b64decode(body["content"])
        # over 1 MB the API leaves the content out; fetch the blob instead
        blob = self._call("GET", f"{API}/repos/{self.repo}/git/blobs/{body['sha']}")
        return base64.b64decode(blob.json()["content"])

    def write(self, name, data):
        body = {"message": f"{name.split('.')[0]}", "content": base64.b64encode(data).decode()}
        if name in self.shas:
            body["sha"] = self.shas[name]
        r = self._call("PUT", self._url(name), json=body)
        if r.status_code == 409 or r.status_code == 422:  # our sha was old: read it and try once more
            self.list()
            if name in self.shas:
                body["sha"] = self.shas[name]
            r = self._call("PUT", self._url(name), json=body)
        if r.status_code not in (200, 201):
            raise BackendError(f"GitHub said {r.status_code} writing {name}: {r.text[:200]}")
        self.shas[name] = r.json()["content"]["sha"]

    def describe(self):
        return f"github.com/{self.repo}"
