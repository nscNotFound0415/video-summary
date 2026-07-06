"""test_install.py - Goal 1 first-principle SURFACE: fresh venv + pip install -e . must succeed.

Per "开箱即用" first principle: a clean checkout on a clean venv must be installable
without manual steps. If this fails, the shareability claim is broken.
"""
from __future__ import annotations
import shutil
import subprocess
import sys
from pathlib import Path


def test_pip_install_editable_in_fresh_venv(tmp_path):
    """#A: `pip install -e .` in a fresh venv must exit 0 with the package installed."""
    venv = tmp_path / "fresh-venv"
    py = sys.executable  # system Python to create the venv
    subprocess.check_call([py, "-m", "venv", str(venv)], timeout=120)

    # Use the venv's pip
    if sys.platform == "win32":
        venv_pip = venv / "Scripts" / "pip.exe"
    else:
        venv_pip = venv / "bin" / "pip"
    repo_root = Path(__file__).resolve().parent.parent

    r = subprocess.run(
        [str(venv_pip), "install", "-e", str(repo_root)],
        capture_output=True, text=True, timeout=600,
    )
    assert r.returncode == 0, (
        f"`pip install -e .` failed (exit={r.returncode}). "
        f"stderr tail:\n{r.stderr[-2000:]}"
    )

    # Verify the package is importable from the venv
    if sys.platform == "win32":
        venv_py = venv / "Scripts" / "python.exe"
    else:
        venv_py = venv / "bin" / "python"
    r2 = subprocess.run(
        [str(venv_py), "-c", "import scripts.dispatch; print('OK')"],
        capture_output=True, text=True, timeout=60,
    )
    assert r2.returncode == 0, (
        f"import scripts.dispatch from venv failed (exit={r2.returncode}). "
        f"stderr:\n{r2.stderr[-1000:]}"
    )
