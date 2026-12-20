"""The context-cost figures quoted in the changelog, docs/COMPARISON.md and
evaluations/mcp-tool-cost are this checkout's: a changed tool description, schema or
instruction fails here until the newest recording is redone."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "evaluations/mcp-tool-cost/results"


def _version(path):
    return tuple(int(part) for part in path.stem.split("."))


def test_recorded_tool_cost_matches_this_checkout():
    newest = max(RESULTS.iterdir())
    recording = max(newest.glob("*.json"), key=_version)
    run = subprocess.run([sys.executable, str(ROOT / "evaluations/mcp-tool-cost/verify.py"),
                          str(newest), "--current", recording.stem],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
