"""test_a3_whisper.py - Bug #3 RED->GREEN smoke test"""
from __future__ import annotations
import inspect
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def test_no_asr_whisper_attribute_access():
    """Bug #3: every CONFIG.asr.whisper_* must become CONFIG.whisper.* (WhisperConfig is at .whisper)."""
    import asr_local
    import setup  # imported only if needed; has same pattern
    import config as cfg
    src_asr = inspect.getsource(asr_local)
    src_cfg = inspect.getsource(cfg)
    bad_patterns = [
        "CONFIG.asr.whisper_model",
        "CONFIG.asr.whisper_device",
        "CONFIG.asr.whisper_compute_type",
        "CONFIG.asr.whisper_language",
    ]
    for p in bad_patterns:
        assert p not in src_asr, f"{p!r} still in asr_local.py"
    # setup.py uses these too - verify by reading the file directly
    setup_src = (SCRIPTS_DIR / "setup.py").read_text(encoding="utf-8")
    for p in bad_patterns:
        assert p not in setup_src, f"{p!r} still in setup.py"


def test_whisper_config_resolves():
    """Sanity: CONFIG.whisper.model/device/compute_type/language all resolve."""
    from config import CONFIG
    assert isinstance(CONFIG.whisper.model, str) and CONFIG.whisper.model
    assert isinstance(CONFIG.whisper.device, str)
    assert isinstance(CONFIG.whisper.compute_type, str)
    assert isinstance(CONFIG.whisper.language, str)
