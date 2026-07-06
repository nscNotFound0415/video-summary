"""test_a4_shim.py - Adj-A + Adj-B RED→GREEN smoke test"""
from __future__ import annotations
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def test_compat_shim_ffmpeg_path():
    """Adj-A: CONFIG.downloads.ffmpeg_path must not AttributeError; returns Path or None."""
    from config import CONFIG
    val = CONFIG.downloads.ffmpeg_path
    assert val is None or isinstance(val, Path), f"got {type(val)}: {val}"


def test_compat_shim_state_dir_routes():
    """Adj-B: top-level CONFIG.state_dir must resolve (used by vlogdownloader.py:535)."""
    from config import CONFIG
    p = Path(CONFIG.state_dir)
    assert p.is_absolute(), f"CONFIG.state_dir must be absolute Path, got {p!r}"


def test_vlogdownloader_help_clean():
    """`python scripts/vlogdownloader.py --help` must not AttributeError."""
    r = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "vlogdownloader.py"), "--help"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(SCRIPTS_DIR.parent),
    )
    combined = r.stdout + r.stderr
    assert "AttributeError" not in combined, f"--help raised:\n{combined}"