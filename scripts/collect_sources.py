"""Corresponding source for the published images, and the check that they may be published.

    python scripts/collect_sources.py inventory IMAGE --out inventory.json
    python scripts/collect_sources.py fetch inventory.json ... --out sources/

`inventory` reads an image's filesystem without running it (`docker create` and
`docker export`, so any architecture works on any host) and records:

  * every Debian source package behind its installed packages (dpkg status),
  * every Alpine package origin (apk database),
  * every Python distribution and its declared licence (dist-info METADATA),
  * every native library bundled inside a Python wheel (`*.libs` directories).

It fails, and the release stops before any image is tagged, when the image holds
software that may not be redistributed (Google Chrome, Chrome for Testing, the
Widevine module), or a wheel-bundled library nobody has reviewed (VENDORED).

`fetch` downloads, and checks against the archive's own hashes:

  * the Debian source package (.dsc and its files) for every Debian package,
  * the Alpine aports directory and upstream distfiles for every Alpine package,
  * the source distribution of every Python package whose licence is not plainly
    permissive (the same rule as scripts/license_inventory.py),

and writes SOURCES.json, naming every file with its SHA-256 and the images that
need it. The release publishes the result as ghcr.io/halonyx-io/dethrottled-sources:<version>
beside the images (see docs/OPERATIONS.md and THIRD-PARTY-NOTICES.md).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from license_inventory import KNOWN, needs_review

# Never in a published image: not ours to redistribute.
FORBIDDEN = (
    (re.compile(r"(^|/)opt/google/"), "Google Chrome"),
    (re.compile(r"(^|/)ms-playwright/chromium"),
     "Chrome for Testing (Patchright's chromium download)"),
    (re.compile(r"widevine", re.I), "the Widevine content decryption module"),
)
# Native libraries that Python wheels bundle (`<package>.libs/`), each reviewed.
# A library not listed here fails the inventory until someone checks its licence.
VENDORED = {
    # Pillow
    "libXau": "MIT", "libavif": "BSD-2-Clause", "libbrotlicommon": "MIT",
    "libbrotlidec": "MIT", "libfreetype": "FTL (chosen over GPL-2.0)", "libharfbuzz": "MIT",
    "libjpeg": "IJG and BSD-3-Clause", "liblcms2": "MIT", "liblzma": "0BSD",
    "libopenjp2": "BSD-2-Clause", "libpng16": "libpng-2.0", "libsharpyuv": "BSD-3-Clause",
    "libtiff": "libtiff", "libwebp": "BSD-3-Clause", "libwebpdemux": "BSD-3-Clause",
    "libwebpmux": "BSD-3-Clause", "libxcb": "MIT", "libzstd": "BSD-3-Clause",
    # numpy (2.5.5 bundles neither libgfortran nor the LGPL libquadmath)
    "libscipy_openblas64_": "BSD-3-Clause",
    # CTranslate2 (faster-whisper)
    "libctranslate2": "MIT", "libgomp": "GPL-3.0 with the GCC Runtime Library Exception",
}
WHEEL_LIB = re.compile(
    r"site-packages/([^/]+)\.libs/(lib[^/]+?)(?:-[0-9a-f]{8})?(?:-[0-9a-f]{8})?\.so")
METADATA = re.compile(r"site-packages/([^/]+)\.dist-info/METADATA$")
USER_AGENT = "dethrottled-collect-sources/1 (+https://github.com/halonyx-io/dethrottled)"
# The tor image's own base: the same shell that built its packages expands the APKBUILDs.
ALPINE = ("alpine:3.22@sha256:"
          "49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f")


def export(image):
    """Yield (name, member, file) for every member of the image's filesystem."""
    created = subprocess.run(["docker", "create", image], capture_output=True, text=True,
                             check=True).stdout.strip()
    try:
        process = subprocess.Popen(["docker", "export", created], stdout=subprocess.PIPE)
        with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
            for member in archive:
                yield member.name.lstrip("./"), member, archive
        if process.wait():
            raise SystemExit(f"{image}: docker export failed")
    finally:
        subprocess.run(["docker", "rm", created], capture_output=True)


def _read(member, archive):
    handle = archive.extractfile(member)
    return handle.read().decode("utf-8", "replace") if handle else ""


def _stanzas(text):
    return [dict(re.findall(r"^([A-Za-z0-9-]+):[ \t]*(.*)$", block, re.M))
            for block in text.split("\n\n") if block.strip()]


def inventory(image):
    found = {"image": image, "debian": {}, "alpine": {}, "python": {}, "wheel_libraries": {},
             "forbidden": [], "unreviewed_libraries": []}
    texts = {}
    for name, member, archive in export(image):
        for pattern, label in FORBIDDEN:
            if pattern.search(name) and len(found["forbidden"]) < 20:
                found["forbidden"].append(f"{label}: /{name}")
        if not member.isfile():
            continue
        if name in {"var/lib/dpkg/status", "lib/apk/db/installed", "etc/alpine-release",
                    "etc/os-release"}:
            texts[name] = _read(member, archive)
        elif METADATA.search(name):
            meta = _read(member, archive)
            fields = dict(re.findall(r"^(Name|Version|License-Expression|License):[ \t]*(.*)$",
                                     meta.split("\n\n")[0], re.M))
            classifiers = re.findall(r"^Classifier: License :: (.*)$", meta, re.M)
            licence = (fields.get("License-Expression") or
                       (fields.get("License") if len(fields.get("License", "")) < 120 else "") or
                       "; ".join(c.split("::")[-1].strip() for c in classifiers))
            if fields.get("Name"):
                found["python"][fields["Name"]] = {"version": fields.get("Version", ""),
                                                   "license": licence.strip()}
        elif (match := WHEEL_LIB.search(name)):
            library = match.group(2)
            found["wheel_libraries"].setdefault(match.group(1), []).append(library)
            if library not in VENDORED:
                found["unreviewed_libraries"].append(f"{match.group(1)}.libs/{library}")
    for stanza in _stanzas(texts.get("var/lib/dpkg/status", "")):
        if "installed" not in stanza.get("Status", ""):
            continue
        source, version = stanza["Package"], stanza["Version"]
        if stanza.get("Source"):
            parts = stanza["Source"].split()
            source = parts[0]
            if len(parts) > 1:
                version = parts[1].strip("()")
        found["debian"].setdefault(source, version)
    if "etc/alpine-release" in texts:
        found["alpine_release"] = texts["etc/alpine-release"].strip()
    for stanza in _stanzas(re.sub(r"^(\w):", r"\1-:", texts.get("lib/apk/db/installed", ""),
                                  flags=re.M)):
        if stanza.get("o-") and stanza.get("V-"):
            found["alpine"].setdefault(stanza["o-"], {"version": stanza["V-"],
                                                     "license": stanza.get("L-", "")})
    os_release = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', texts.get("etc/os-release", ""), re.M))
    found["os"] = os_release.get("PRETTY_NAME", "")
    return found


# ---- fetching -------------------------------------------------------------------------

REFUSED = object()  # a site that turned the request away (a bot shield), not a 404


def get(url, attempts=4, refusal=False, headers=None):
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, **(headers or {})})
            with urllib.request.urlopen(request, timeout=300) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if refusal and exc.code in (403, 418, 429):
                return REFUSED
            error = exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            error = exc
        time.sleep(2 ** attempt)
    raise SystemExit(f"{url}: {error}")


def save(path, data, sha256=None, sha512=None):
    if sha256 and hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit(f"{path.name}: SHA-256 does not match the archive's")
    if sha512 and hashlib.sha512(data).hexdigest() != sha512:
        raise SystemExit(f"{path.name}: SHA-512 does not match the archive's")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"name": str(path), "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def debian_source(source, version, out):
    plain = version.split(":", 1)[-1]
    prefix = source[:4] if source.startswith("lib") and len(source) > 3 else source[0]
    target = out / "debian" / f"{source}_{plain}"
    bases = [f"https://deb.debian.org/debian/pool/{component}/{prefix}/{source}/"
             for component in ("main", "contrib", "non-free", "non-free-firmware")]
    bases.insert(1, f"https://deb.debian.org/debian-security/pool/updates/main/{prefix}/{source}/")
    for base in bases:
        dsc = get(base + f"{source}_{plain}.dsc")
        if dsc is None:
            continue
        files = [save(target / f"{source}_{plain}.dsc", dsc)]
        block = re.search(r"^Checksums-Sha256:\n((?:[ \t].*\n?)+)", dsc.decode(), re.M)
        for line in block.group(1).strip().splitlines():
            sha, _size, name = line.split()
            data = get(base + name)
            if data is None:
                raise SystemExit(f"{source} {version}: {name} is missing beside its .dsc")
            files.append(save(target / name, data, sha256=sha))
        return files
    # Not in the current archive any more: snapshot.debian.org keeps every version.
    listing = get(f"https://snapshot.debian.org/mr/package/{urllib.parse.quote(source)}/"
                  f"{urllib.parse.quote(version)}/srcfiles?fileinfo=1")
    if listing is None:
        raise SystemExit(f"{source} {version}: no source in the archive or in snapshot")
    listing = json.loads(listing)
    files = []
    for entry in listing["result"]:
        name = listing["fileinfo"][entry["hash"]][0]["name"]
        data = get(f"https://snapshot.debian.org/file/{entry['hash']}")
        if hashlib.sha1(data).hexdigest() != entry["hash"]:
            raise SystemExit(f"{name}: SHA-1 does not match snapshot.debian.org's")
        files.append(save(target / name, data))
    return files


def _expand(directory):
    """The APKBUILD is shell: let an Alpine shell expand its version and sources."""
    script = ('CARCH=x86_64; . ./APKBUILD; printf "%s\\n" "$pkgver-r$pkgrel"; '
              'printf "%s\\n" $source; echo ---; printf "%s\\n" "$sha512sums"')
    return subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "-v", f"{directory}:/a:ro", "-w", "/a",
         ALPINE, "sh", "-c", script], capture_output=True, text=True, check=True).stdout


def _github(url):
    token = os.environ.get("GITHUB_TOKEN")
    return get(url, headers={"Authorization": f"Bearer {token}"} if token else None)


def _aports_archive(ref, repo, origin):
    """The aports directory as a tarball: from Alpine's GitLab, or, when GitLab turns
    the request away (it answers CI runners 418), from its official GitHub mirror."""
    archive = get(f"https://gitlab.alpinelinux.org/alpine/aports/-/archive/{ref}/"
                  f"aports-{ref}.tar.gz?path={repo}/{origin}", refusal=True)
    if archive is not REFUSED:
        return archive
    listing = _github(f"https://api.github.com/repos/alpinelinux/aports/contents/"
                      f"{repo}/{origin}?ref={ref}")
    if listing is None:
        return None
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as packed:
        for entry in json.loads(listing):
            if entry.get("type") != "file":
                continue
            data = get(entry["download_url"])
            info = tarfile.TarInfo(f"aports-{ref}/{repo}/{origin}/{entry['name']}")
            info.size = len(data)
            packed.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _aports_history(repo, origin, stable):
    history = get("https://gitlab.alpinelinux.org/api/v4/projects/alpine%2Faports/"
                  f"repository/commits?path={repo}/{origin}&ref_name={stable}&per_page=30",
                  refusal=True)
    if history is not REFUSED:
        return [commit["id"] for commit in json.loads(history or "[]")]
    history = _github(f"https://api.github.com/repos/alpinelinux/aports/commits?"
                      f"path={repo}/{origin}&sha={stable}&per_page=30")
    return [commit["sha"] for commit in json.loads(history or "[]")]


def alpine_source(origin, version, release, out):
    """The aports directory that built this exact version, and its upstream files.

    Alpine updates packages on its stable branch between point releases, so the
    release tag is tried first, then the branch, then that package's earlier
    commits on the branch. Anything else is refused rather than guessed.
    """
    branch = "v" + ".".join(release.split(".")[:2])
    stable = ".".join(release.split(".")[:2]) + "-stable"
    target = out / "alpine" / f"{origin}-{version}"
    built = []

    def refs():
        yield "v" + release
        yield stable
        for repo in ("main", "community"):
            yield from _aports_history(repo, origin, stable)[1:]

    for ref in refs():
        for repo in ("main", "community"):
            archive = _aports_archive(ref, repo, origin)
            if archive is None:
                continue
            with tempfile.TemporaryDirectory() as work:
                with tarfile.open(fileobj=io.BytesIO(archive)) as unpacked:
                    unpacked.extractall(work, filter="data")
                apkbuild = next(Path(work).rglob(f"{repo}/{origin}/APKBUILD"), None)
                if apkbuild is None:
                    continue
                expanded = _expand(apkbuild.parent)
            head, _, sums = expanded.partition("---\n")
            lines = head.split()
            if lines[0] != version:
                built.append(f"{ref[:12]}: {lines[0]}")
                break
            files = [save(target / f"aports-{ref}-{repo}-{origin}.tar.gz", archive)]
            hashes = dict(line.split()[::-1] for line in sums.split("\n") if line.strip())
            for entry in lines[1:]:
                if "://" not in entry:
                    continue  # a patch or file shipped in the aports directory above
                name, _, url = entry.partition("::") if "::" in entry else (
                    entry.rsplit("/", 1)[-1], "", entry)
                data = (get(f"https://distfiles.alpinelinux.org/distfiles/{branch}/{name}")
                        or get(url))
                if data is None:
                    raise SystemExit(f"{origin} {version}: {name} is not downloadable")
                files.append(save(target / name, data, sha512=hashes.get(name)))
            return files
    raise SystemExit(f"{origin} {version}: aports builds {', '.join(built) or 'nothing'}; "
                     "rebuild the image so it matches its source, never ship a guess")


def python_source(name, version, out):
    meta = get(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/json")
    if meta is None:
        raise SystemExit(f"{name} {version}: not on PyPI")
    sdists = [u for u in json.loads(meta)["urls"] if u["packagetype"] == "sdist"]
    if not sdists:
        raise SystemExit(f"{name} {version}: PyPI has no source distribution")
    entry = sdists[0]
    return [save(out / "python" / entry["filename"], get(entry["url"]),
                 sha256=entry["digests"]["sha256"])]


def fetch(paths, out):
    inventories = [json.loads(Path(p).read_text()) for p in paths]
    out.mkdir(parents=True, exist_ok=True)
    wanted = {"debian": {}, "alpine": {}, "python": {}}
    for found in inventories:
        image = found["image"]
        for source, version in found["debian"].items():
            wanted["debian"].setdefault((source, version), []).append(image)
        for origin, row in found["alpine"].items():
            wanted["alpine"].setdefault((origin, row["version"], found["alpine_release"]),
                                        []).append(image)
        for name, row in found["python"].items():
            if name.lower().replace("_", "-") in KNOWN or not needs_review(row["license"]):
                continue
            wanted["python"].setdefault((name, row["version"], row["license"]), []).append(image)
    manifest = {"images": [f["image"] for f in inventories], "debian": [], "alpine": [],
                "python": []}
    for (source, version), images in sorted(wanted["debian"].items()):
        files = debian_source(source, version, out)
        manifest["debian"].append({"source": source, "version": version,
                                   "images": sorted(set(images)), "files": files})
        print(f"debian {source} {version}: {len(files)} files", file=sys.stderr)
    for (origin, version, release), images in sorted(wanted["alpine"].items()):
        files = alpine_source(origin, version, release, out)
        manifest["alpine"].append({"origin": origin, "version": version, "release": release,
                                   "images": sorted(set(images)), "files": files})
        print(f"alpine {origin} {version}: {len(files)} files", file=sys.stderr)
    for (name, version, licence), images in sorted(wanted["python"].items()):
        files = python_source(name, version, out)
        manifest["python"].append({"name": name, "version": version, "license": licence,
                                   "images": sorted(set(images)), "files": files})
        print(f"python {name} {version}: {licence}", file=sys.stderr)
    for section in ("debian", "alpine", "python"):
        for row in manifest[section]:
            for item in row["files"]:
                item["name"] = str(Path(item["name"]).relative_to(out))
    manifest["bytes"] = sum(f["bytes"] for s in ("debian", "alpine", "python")
                            for r in manifest[s] for f in r["files"])
    (out / "SOURCES.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(f"{len(manifest['debian'])} Debian, {len(manifest['alpine'])} Alpine and "
          f"{len(manifest['python'])} Python source packages, "
          f"{manifest['bytes'] / 1e6:.0f} MB", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    one = sub.add_parser("inventory")
    one.add_argument("image")
    one.add_argument("--out", required=True)
    two = sub.add_parser("fetch")
    two.add_argument("inventories", nargs="+")
    two.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.action == "fetch":
        fetch(args.inventories, args.out)
        return 0
    found = inventory(args.image)
    Path(args.out).write_text(json.dumps(found, indent=1, sort_keys=True) + "\n")
    print(f"{args.image}: {len(found['debian'])} Debian source packages, "
          f"{len(found['alpine'])} Alpine origins, {len(found['python'])} Python "
          f"distributions, {sum(map(len, found['wheel_libraries'].values()))} wheel-bundled "
          "libraries", file=sys.stderr)
    problems = ([f"not redistributable: {f}" for f in found["forbidden"]]
                + [f"wheel-bundled library nobody has reviewed: {lib} (add it to VENDORED "
                   "in scripts/collect_sources.py once its licence is checked)"
                   for lib in found["unreviewed_libraries"]])
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
