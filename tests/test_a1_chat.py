"""test_a1_chat.py - Bug #1 RED→GREEN smoke test"""
from __future__ import annotations
import sys
from pathlib import Path
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def test_llm_config_has_chat_method():
    """Bug #1: LLMConfig must expose chat() per OpenAI-compatible contract."""
    from config import CONFIG
    assert hasattr(CONFIG.llm, "chat"), \
        "LLMConfig missing .chat() — Bug #1 not fixed"
    import inspect
    sig = inspect.signature(CONFIG.llm.chat)
    params = list(sig.parameters.keys())
    assert "system" in params and "user" in params, \
        f"chat() signature must accept (system, user, *, temperature), got {params}"


def test_no_attribute_error_on_dummy_invocation():
    """chat() must exist; full HTTP call would need real API so we just verify .chat attribute is callable."""
    from config import CONFIG
    assert callable(CONFIG.llm.chat)
