"""test_a2_output_dir.py - Bug #2 RED→GREEN smoke test"""
from __future__ import annotations
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def test_no_attribute_error_on_output_dir():
    """Bug #2: CONFIG.paths.abs(CONFIG.paths.outputs) must return valid Path."""
    from config import CONFIG
    p = CONFIG.paths.abs(CONFIG.paths.outputs)
    assert isinstance(p, Path), f"paths.abs(outputs) must return Path, got {type(p)}"
    assert p.is_absolute(), f"resolved path must be absolute, got {p}"


def test_dispatch_help_does_not_crash():
    """`python scripts/dispatch.py --help` must not crash on --output-dir default eval."""
    r = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "dispatch.py"), "--help"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(SCRIPTS_DIR.parent),
    )
    combined = r.stdout + r.stderr
    assert "AttributeError" not in combined, f"--help raised AttributeError:\n{combined}"
    assert "覆盖默认输出目录" in combined, f"help text should describe --output-dir:\n{r.stdout[:1000]}"
