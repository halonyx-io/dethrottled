"""Every tracked top-level Markdown file reaches the API image, the sdist and the
wheel's bundled stack.

Four lists name these files by hand: the API Dockerfile's two root COPY lines,
the .dockerignore exceptions, MANIFEST.in and setup.py's FILES. A new root guide
(SECURITY.md and ROADMAP.md in 1.11.4) that misses one of them breaks the
packaged-documentation check inside the image, or ships an sdist without it.
"""
import re
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _root_markdown() -> set[str]:
    try:
        tracked = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True,
                                 text=True, check=True).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("needs a Git checkout")
    return {name for name in tracked if "/" not in name}


def _copy_sources(dockerfile: str) -> list[set[str]]:
    lines = dockerfile.replace("\\\n", " ").splitlines()
    return [set(shlex.split(line)[1:-1]) for line in lines
            if line.startswith("COPY ") and "--from=" not in line
            and shlex.split(line)[-1] == "./"]


def test_root_markdown_is_copied_into_the_api_image():
    docs = _root_markdown()
    assert {"README.md", "SECURITY.md"} <= docs
    root_copies = [sources for sources in _copy_sources((ROOT / "Dockerfile").read_text())
                   if "README.md" in sources]
    assert len(root_copies) == 2, "expected the build-context and runtime root COPY lines"
    for sources in root_copies:
        assert docs <= sources, f"Dockerfile root COPY lacks {sorted(docs - sources)}"


def test_root_markdown_is_not_dockerignored():
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    assert "*.md" in lines
    exceptions = {line[1:] for line in lines if line.startswith("!")}
    assert _root_markdown() <= exceptions, (
        f".dockerignore drops {sorted(_root_markdown() - exceptions)}")


def test_root_markdown_is_in_the_sdist_and_bundled_stack():
    docs = _root_markdown()
    manifest = set()
    for line in (ROOT / "MANIFEST.in").read_text().splitlines():
        if line.startswith("include "):
            manifest.update(line.split()[1:])
    assert docs <= manifest, f"MANIFEST.in lacks {sorted(docs - manifest)}"
    files = re.search(r"FILES = \((.*?)\)", (ROOT / "setup.py").read_text(), re.S)
    bundled = set(re.findall(r"'([^']+)'", files.group(1)))
    assert docs <= bundled, f"setup.py FILES lacks {sorted(docs - bundled)}"
