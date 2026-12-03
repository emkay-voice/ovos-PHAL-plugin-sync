"""Skills that aren't on PyPI: made in Emkay Blocks (a sealed package in the
storage), or from GitHub (#2)."""
import hashlib
import io
import zipfile
from pathlib import Path

from conftest import ask
from test_devices import group
from ovos_phal_plugin_sync import crypto

SKILL = "ovos-skill-good-night"


def wheel(version="0.1.0+b20261203221500"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ovos_skill_good_night/__init__.py", "# made with Emkay Blocks\n")
    return f"ovos_skill_good_night-{version}-py3-none-any.whl", buf.getvalue()


def put_package(device, storage, name, blob):
    """What my.emkay.ai does: the wheel, sealed, next to the devices' files."""
    sha = hashlib.sha256(blob).hexdigest()
    file = f"pkg-{sha}.sealed"
    device._backend().write(file, crypto.seal(device.state["secret"], blob))
    return {"file": file, "wheel": name, "sha256": sha}


def test_a_skill_made_in_blocks_goes_on_the_bedroom_emkay(make, storage):
    bedroom, living, work = group(make, storage)
    name, blob = wheel()
    pkg = put_package(work, storage, name, blob)
    order = work.journal.add_order(bedroom.me, "install", SKILL, package=pkg)
    work.journal.set_flat("library", SKILL, {"want": True, "package": pkg})
    work.sync()
    living.sync()                                               # the package is no device's file
    assert not living.bus.all("ovos.pip.install") and len(living.view["devices"]) == 3
    bedroom.sync()
    path = Path(bedroom.bus.last("ovos.pip.install").data["packages"][0])
    assert path.name == name and path.read_bytes() == blob
    assert order["id"] in bedroom.journal.data["applied"]
    # a newer version is installed even though the skill is there now
    bedroom.skills[SKILL] = "0.1.0+b20261203221500"
    name2, blob2 = wheel("0.1.0+b20261204080000")
    work.journal.add_order(bedroom.me, "install", SKILL, package=put_package(work, storage, name2, blob2))
    work.sync()
    bedroom.sync()
    assert Path(bedroom.bus.last("ovos.pip.install").data["packages"][0]).name == name2
    assert [p.name for p in path.parent.iterdir()] == [name2]   # only the newest is kept
    # and from the library, on the living room's own page
    ask(living, "ovos.sync.install", skill=SKILL)
    assert Path(living.bus.last("ovos.pip.install").data["packages"][0]).read_bytes() == blob


def test_a_package_that_is_not_what_it_says_is_not_installed(make, storage):
    bedroom, living, work = group(make, storage)
    name, blob = wheel()
    pkg = put_package(work, storage, name, blob)
    bad = [dict(pkg, sha256="0" * 64, file="pkg-" + "0" * 64 + ".sealed"),       # another file
           dict(pkg, wheel="ovos_skill_other-0.1.0-py3-none-any.whl"),         # another skill
           dict(pkg, file="../" + pkg["file"])]                                # not a package's name
    for p in bad:
        work.journal.add_order(bedroom.me, "install", SKILL, package=p)
    # sealed with another group's secret
    other = crypto.new_secret()
    sha = hashlib.sha256(blob).hexdigest()
    work._backend().write(f"pkg-{sha}.sealed", crypto.seal(other, blob))
    work.journal.add_order(bedroom.me, "install", SKILL, package=pkg)
    work.sync()
    bedroom.sync()
    # never PyPI's skill of the same name instead
    assert not bedroom.bus.all("ovos.pip.install")


def test_a_skill_from_github(make, storage):
    bedroom, living, work = group(make, storage)
    source = "git+https://github.com/emkay-voice/ovos-skill-good-night"
    work.journal.add_order(bedroom.me, "install", SKILL, source=source)
    work.journal.add_order(bedroom.me, "install", SKILL, source="git+https://example.com/x/y")
    work.sync()
    bedroom.sync()
    assert [m.data for m in bedroom.bus.all("ovos.pip.install")] == [{"packages": [source]}]
