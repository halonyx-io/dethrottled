"""The source collector's inventory: what a published image may hold, read offline."""
import importlib.util
import io
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("collect_sources",
                                              ROOT / "scripts" / "collect_sources.py")
collect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collect)

STATUS = """Package: zlib1g
Status: install ok installed
Source: zlib (1:1.3.dfsg+really1.3.1-1)
Version: 1:1.3.dfsg+really1.3.1-1+b1

Package: bash
Status: install ok installed
Version: 5.2.37-2

Package: gone
Status: deinstall ok config-files
Version: 1.0
"""
APK = """P:busybox
V:1.37.0-r20
o:busybox
L:GPL-2.0-only

P:busybox-binsh
V:1.37.0-r20
o:busybox
L:GPL-2.0-only
"""
SITE = "usr/local/lib/python3.12/site-packages/"


def _image(files, monkeypatch):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    buffer.seek(0)

    def export(image):
        with tarfile.open(fileobj=buffer, mode="r|") as archive:
            for member in archive:
                yield member.name, member, archive
    monkeypatch.setattr(collect, "export", export)
    return collect.inventory("test-image")


def test_debian_sources_use_the_source_version_and_skip_removed_packages(monkeypatch):
    found = _image({"var/lib/dpkg/status": STATUS}, monkeypatch)
    assert found["debian"] == {"zlib": "1:1.3.dfsg+really1.3.1-1", "bash": "5.2.37-2"}
    assert found["forbidden"] == [] and found["unreviewed_libraries"] == []


def test_alpine_origins_and_python_licences(monkeypatch):
    found = _image({
        "lib/apk/db/installed": APK, "etc/alpine-release": "3.22.8\n",
        SITE + "tld-0.13.2.dist-info/METADATA":
            "Name: tld\nVersion: 0.13.2\nLicense: MPL-1.1 OR GPL-2.0-only OR LGPL-2.1-or-later\n",
        SITE + "requests-2.32.5.dist-info/METADATA":
            "Name: requests\nVersion: 2.32.5\nLicense-Expression: Apache-2.0\n",
    }, monkeypatch)
    assert found["alpine"] == {"busybox": {"version": "1.37.0-r20", "license": "GPL-2.0-only"}}
    assert found["alpine_release"] == "3.22.8"
    assert collect.needs_review(found["python"]["tld"]["license"])
    assert not collect.needs_review(found["python"]["requests"]["license"])


def test_google_browsers_widevine_and_unreviewed_wheel_libraries_are_refused(monkeypatch):
    found = _image({
        "opt/google/chrome/chrome": "x",
        "ms-playwright/chromium-1243/chrome-linux/chrome": "x",
        "ms-playwright/chromium-1243/chrome-linux/WidevineCdm/LICENSE": "x",
        SITE + "av.libs/libx264-d6533a8d.so.165": "x",
        SITE + "numpy.libs/libscipy_openblas64_-f48b354e.so": "x",
    }, monkeypatch)
    labels = " ".join(found["forbidden"])
    assert "Google Chrome" in labels and "Chrome for Testing" in labels and "Widevine" in labels
    assert found["unreviewed_libraries"] == ["av.libs/libx264"]
    assert found["wheel_libraries"]["numpy"] == ["libscipy_openblas64_"]
