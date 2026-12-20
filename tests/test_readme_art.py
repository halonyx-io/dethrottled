"""The README art shows a real response: every field it shows must exist."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _art():
    path = ROOT / "scripts/build_readme_art.py"
    spec = importlib.util.spec_from_file_location("readme_art", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_readme_art_shows_only_fields_a_fetch_response_has():
    shapes = json.loads((ROOT / "tests/fixtures/wire-shapes.json").read_text())["responses"]
    fields = {path.split(".")[1] for path in shapes["fetch"] if path.startswith("[].")}
    art = _art()
    for rows in (art.HERO_ROWS, art.SOCIAL_ROWS):
        assert {key for key, _ in rows} <= fields


def test_built_art_matches_the_generator():
    """hero.svg and social-preview.svg carry the generator's rows, not stale ones."""
    art = _art()
    for name, rows in (("hero.svg", art.HERO_ROWS), ("social-preview.svg", art.SOCIAL_ROWS)):
        svg = (ROOT / "docs/assets" / name).read_text()
        for key, value in rows:
            assert f"&quot;{key}&quot;" in svg or f'"{key}"' in svg, (name, key)
            if value is not None:
                assert value.replace("…", "") in svg, (name, value)


def test_the_link_card_png_is_rendered_from_the_current_svg():
    """Rebuilding the SVG without rendering the PNG (or the reverse) fails here:
    scripts/build_readme_art.py --chrome renders the PNG and records the pair."""
    recorded = (ROOT / "docs/assets/social-preview.sha256").read_text()
    assert recorded == _art().card_pair(), "run scripts/build_readme_art.py with --chrome"


def test_the_hero_and_link_card_show_this_version():
    """bump_version.py cannot rebuild the art (it needs the style kit's fonts), so
    a bump fails here until scripts/build_readme_art.py has been run."""
    from dethrottled import __version__
    for name in ("hero.svg", "social-preview.svg"):
        assert f"VERSION {__version__}" in (ROOT / "docs/assets" / name).read_text(), name
