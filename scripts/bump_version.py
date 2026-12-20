"""Set the release version everywhere it is restated.

    python scripts/bump_version.py X.Y.Z

The number lives in src/dethrottled/__init__.py; these restate it and must
agree (tests/test_review_fixes.py and scripts/check_docs.py fail when one does
not): pyproject.toml, the README's "This checkout is" line and PyPI badge, every
`${DETHROTTLED_VERSION:-X}` image default in the compose files, and the server
and package versions in server.json (the MCP registry entry).

It does not write release notes. Add the release to src/dethrottled/changelog.py
(tests/test_changelog.py requires an entry for the new version), then run
`python scripts/docs_reference.py` to regenerate docs/CHANGELOG.md.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace(path, pattern, replacement, expected=None):
    text = path.read_text(encoding="utf-8")
    new, count = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if count == 0 or (expected is not None and count != expected):
        raise SystemExit(f"{path.relative_to(ROOT)}: expected {expected or 'some'} "
                         f"match(es) of {pattern!r}, found {count}")
    path.write_text(new, encoding="utf-8")
    return count


def main(argv):
    if len(argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", argv[1]):
        raise SystemExit(__doc__)
    version = argv[1]
    changed = {
        "src/dethrottled/__init__.py": replace(
            ROOT / "src/dethrottled/__init__.py", r'^__version__ = "[^"]+"',
            f'__version__ = "{version}"', 1),
        "pyproject.toml": replace(ROOT / "pyproject.toml", r'^version = "[^"]+"',
                                  f'version = "{version}"', 1),
        "README.md": replace(ROOT / "README.md", r"This checkout is \*\*[^*]+\*\*",
                             f"This checkout is **{version}**", 1),
    }
    # A static badge: its URL changes with each release, so GitHub's image cache
    # shows the new version at once (a live PyPI badge is cached for 6 hours).
    changed["README.md badge"] = replace(
        ROOT / "README.md", r"badge/PyPI-v[0-9.]+-22d3ee\" alt=\"PyPI version [0-9.]+\"",
        f'badge/PyPI-v{version}-22d3ee" alt="PyPI version {version}"', 1)
    changed["server.json"] = replace(ROOT / "server.json", r'^(\s*)"version": "[^"]+"',
                                     r'\1"version": "%s"' % version, 2)
    for path in sorted(ROOT.glob("docker-compose*.yml")):
        text = path.read_text(encoding="utf-8")
        if "${DETHROTTLED_VERSION:-" in text:
            changed[path.name] = replace(path, r"\$\{DETHROTTLED_VERSION:-[^}]+\}",
                                         "${DETHROTTLED_VERSION:-%s}" % version)
    for name, count in changed.items():
        print(f"{name}: {count}")
    print(f"Now add {version} to src/dethrottled/changelog.py, run "
          "python scripts/docs_reference.py, rebuild the README art (the hero and link "
          "card show the version) with python scripts/build_readme_art.py --fonts DIR "
          "--chrome PATH, review SKILL-dethrottled.md and move its Reviewed for: line, "
          "and upload docs/assets/social-preview.png as the repository's social preview.")


if __name__ == "__main__":
    main(sys.argv)
