"""The page in ovos-control-panel, described in controlpanel.json: the file, its
words in every language, and what it asks of the plugin's answers."""
import json
import re
from pathlib import Path

import pytest

from conftest import ask

PKG = Path(__file__).resolve().parents[1] / "ovos_phal_plugin_sync"
TEXT = (PKG / "controlpanel.json").read_text(encoding="utf-8")
PAGE = json.loads(TEXT)
MESSAGES = {"ovos.sync.status", "ovos.sync.now", "ovos.sync.leave", "ovos.sync.rename", "ovos.sync.pair",
            "ovos.sync.code", "ovos.sync.form", "ovos.sync.install", "ovos.sync.forget", "ovos.sync.join", "ovos.sync.setup", "ovos.sync.reload", "ovos.sync.remove",
            "ovos.sync.storage"}


def test_own_messages_and_an_icon():
    assert PAGE["controlpanel"] == 1 and PAGE["bus"] == "ovos.sync."
    assert (PKG / PAGE["icon"]).read_text().startswith("<svg")
    sent = set(re.findall(r'"(?:query|send|download|reload)": "([^"]+)"', TEXT))
    assert sent == MESSAGES


def test_every_language_has_every_word():
    files = {p.parent.name: json.loads(p.read_text(encoding="utf-8")) for p in (PKG / "locale").glob("*/controlpanel.json")}
    assert len(files) == 14
    keys = set(files["en-US"])
    for lang, table in files.items():
        assert set(table) == keys, lang
        assert all(v.strip() for v in table.values()), lang
        for k, v in table.items():   # the same values in every language
            assert set(re.findall(r"\{[^}]+\}", v)) == set(re.findall(r"\{[^}]+\}", files["en-US"][k])), (lang, k)
    used = set(re.findall(r'"(sync\.[\w.]+)"', TEXT))
    labelled = {k for k in keys if re.match(r"sync\.(state|err)\.", k)}
    assert used | labelled == keys, "every word is used, and every one used is there"


def test_the_answers_have_what_the_page_shows(make, storage):
    d = make("d")
    ask(d, "ovos.sync.event", ns="x", kind="y", data={})
    ask(d, "ovos.sync.setup", name="D", **storage)
    d.skills["ovos-skill-jamband"] = "0.2.0"
    d.sync()
    status = ask(d, "ovos.sync.status")
    rows = {**status["devices"][0], **status["spaces"][0], **status["library"][0]}
    texts = TEXT + (PKG / "locale/en-US/controlpanel.json").read_text()
    for field in re.findall(r"\{(\w+)[@}:]", texts) + re.findall(r'"(?:when|items|key|by)": "!?(\w+)"', TEXT):
        assert field in status or field in rows, field
    for state in ("alone", "waiting", "ok", "offline"):
        assert f"sync.state.{state}" in texts
    form = ask(d, "ovos.sync.form")
    assert form["type"] == "folder" and form["name"] == "D"


def test_the_form_never_shows_a_token(make, tmp_path):
    d = make("d")
    d.state["storage"] = {"type": "github", "repo": "anna/x", "token": "github_pat_secret"}
    d.state["secret"] = "x"
    assert "token" not in ask(d, "ovos.sync.form")


def test_the_panel_reads_it():
    described = pytest.importorskip("ovos_webui.described")
    page, _ = described.check(PAGE, "ovos-PHAL-plugin-sync")
    assert [b["type"] for b in page["blocks"]] == ["text", "status", "list", "list", "qr", "form", "form", "actions", "text", "text",
                                                   "text", "list", "form", "form"]


def test_the_simple_part_on_top(make):
    top = [b for b in PAGE["blocks"] if not b.get("advanced")]
    assert [b["type"] for b in top] == ["text", "status", "list", "list", "qr", "form", "form"]
    assert {b["save"]["send"] for b in top if b.get("show") == "!joined"} == {"ovos.sync.join", "ovos.sync.setup"}
    assert ask(make("d"), "ovos.sync.form")["joined"] is False and PAGE["group"] == "device"


def test_a_device_that_never_wrote_is_not_from_1970(make):
    d = make("d")
    assert ask(d, "ovos.sync.status")["devices"][0]["seen"] > 1_700_000_000


def test_the_panel_takes_the_page():
    """ovos-control-panel reads the page with its own checker, and leaves out a
    page it refuses – /sync is then Not Found (a form with "show" and no
    "query" did that in 0.1.4). Checked here with the panel's own reader."""
    described = pytest.importorskip("ovos_webui.described")
    page, _ = described.check(PAGE, "ovos-PHAL-plugin-sync")
    assert len(page["blocks"]) == len(PAGE["blocks"])
