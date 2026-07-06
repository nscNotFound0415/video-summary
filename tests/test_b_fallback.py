"""test_b_fallback.py - Bug #B RED→GREEN: auto-copy config.example.yaml → config.yaml when user has neither."""
from __future__ import annotations
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import config  # noqa: E402  # ensure scripts/ is on path


def test_auto_fallback_creates_yaml_from_example(tmp_path):
    """#B: when config.yaml is missing AND config.example.yaml exists, config._maybe_copy_example_config auto-copies it."""
    example = tmp_path / "config.example.yaml"
    example.write_text("llm:\n  api_key: PLACEHOLDER\n", encoding="utf-8")
    # config.yaml intentionally absent
    assert not (tmp_path / "config.yaml").exists()

    config._maybe_copy_example_config(tmp_path)

    assert (tmp_path / "config.yaml").exists(), \
        "config._maybe_copy_example_config must auto-copy config.example.yaml → config.yaml when missing"
    assert (tmp_path / "config.yaml").read_text(encoding="utf-8") == \
        (tmp_path / "config.example.yaml").read_text(encoding="utf-8")


def test_auto_fallback_no_op_when_yaml_exists(tmp_path):
    """#B: if config.yaml already exists, do NOT overwrite it (no clobber)."""
    example = tmp_path / "config.example.yaml"
    example.write_text("llm:\n  api_key: PLACEHOLDER\n", encoding="utf-8")
    real = tmp_path / "config.yaml"
    real.write_text("llm:\n  api_key: REAL_KEY_DO_NOT_OVERWRITE\n", encoding="utf-8")

    config._maybe_copy_example_config(tmp_path)

    assert real.read_text(encoding="utf-8") == "llm:\n  api_key: REAL_KEY_DO_NOT_OVERWRITE\n", \
        "auto-fallback must not clobber existing config.yaml"


def test_auto_fallback_no_op_when_neither_exists(tmp_path):
    """#B: if neither file exists, must NOT crash and must NOT fabricate."""
    config._maybe_copy_example_config(tmp_path)  # neither file present
    assert not (tmp_path / "config.yaml").exists(), \
        "config._maybe_copy_example_config must NOT fabricate config.yaml from thin air"
