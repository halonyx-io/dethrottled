"""The 1.12.0 context-cost figures (changelog, evaluations/mcp-tool-cost) are this
checkout's: a changed tool description or instruction fails here until re-recorded."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_recorded_tool_cost_matches_this_checkout():
    run = subprocess.run([sys.executable, str(ROOT / "evaluations/mcp-tool-cost/verify.py"),
                          str(ROOT / "evaluations/mcp-tool-cost/results/2026-12-19"),
                          "--current", "1.12.0"], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
