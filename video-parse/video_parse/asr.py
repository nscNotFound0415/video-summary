"""在线 ASR 封装 —— 优先只读复用 ``apps/视频解析/scripts/asr_online.py``,
缺失时回退到包内 ``video_parse/_vendor/asr_online.py``。

三条铁律:
  1. **绝不加载本地 whisper**:显式设置 ``ASR_ONLINE_PROVIDER`` 指向在线通道,
     并在返回后二次断言 ``media_info["provider"]`` 不在本地引擎集合里。
     本机 2 核 7.5G 内存,本地 faster-whisper 会拖垮整机。
  2. **stdout 100% 干净**:`asr_online`` import 时会连带 ``import config`` 打印
     ``video-summary v1.1+`` 横幅,调用时还会打印分片进度 —— 全部用
     ``contextlib.redirect_stdout`` 捕获到调试缓冲,只写进 run.log。
  3. **env 隔离**:用临时 ``ASR_ONLINE_PROVIDER`` 逐家调用,``finally`` 恢复原状。
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

sys.dont_write_bytecode = True

#: 本地 ASR 引擎名 —— 出现在这里就说明发生了不该发生的兜底,必须拒绝
LOCAL_ENGINES = frozenset({"local_whisper", "whisper", "faster_whisper", "local"})

#: ``auto`` 模式的在线通道顺序:先 MiniMax,再本机 Gemini 网关
AUTO_ORDER = ("minimax", "gemini")

#: 额外的占位/拒答短语(在 ``asr_online.REFUSAL_PATTERNS`` 之外)
EXTRA_REFUSAL_PATTERNS = (
    "未检测到音频文件",
    "没有检测到语音",
    "未检测到语音",
    "无法转写该文件",
    "该音频没有内容",
    "音频为空",
    "no speech detected",
    "nothing to transcribe",
)

#: 只在「整段输出极短」时才判拒答,避免误杀正常口语里的「我没听到」
REFUSAL_MAX_LEN = 120


class ASRFailure(RuntimeError):
    """一次在线 ASR 尝试失败(或全部通道失败)。"""

    def __init__(self, message: str, *, code: str = "ASR_ERROR",
                 retryable: bool = False, provider: str = "",
                 attempts: list[dict] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.provider = provider
        self.attempts = attempts or []


@dataclass
class ASRResult:
    """一次成功的在线转写。"""

    segments: list[dict] = field(default_factory=list)
    provider: str = ""
    media_info: dict = field(default_factory=dict)
    elapsed_sec: float = 0.0
    attempts: list[dict] = field(default_factory=list)


def _load_asr_online():
    """惰性 import ``asr_online``,吞掉它的 stdout 横幅。

    本机 ``apps/视频解析/scripts/asr_online.py`` 存在时照旧走原逻辑;
    否则使用干净的包导入 ``video_parse._vendor.asr_online``,
    不往 ``sys.path`` 塞任何 ``agent-new`` 目录。
    """
    scripts = paths.apps_dir() / "视频解析" / "scripts"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        if (scripts / "asr_online.py").exists():
            if str(scripts) not in sys.path:
                sys.path.insert(0, str(scripts))
            import asr_online  # noqa: PLC0415
        else:
            from ._vendor import asr_online  # noqa: PLC0415
    return asr_online


def _is_refusal(text: str, patterns: tuple[str, ...]) -> bool:
    """是否命中拒答/占位短语。

    只在整段输出**极短**时才判定 —— 正常口语里出现「我没听到」不能算拒答。
    """
    low = (text or "").strip().lower()
    if not low or len(low) > REFUSAL_MAX_LEN:
        return False
    return any(p.lower() in low for p in patterns)


def _joined_text(segments: list[dict]) -> str:
    return "".join(str(s.get("text") or "") for s in segments).strip()


def validate_segments(segments: list[dict], asr_online) -> tuple[bool, str]:
    """成功硬门禁:非空 + 正文够长 + 不是拒答/占位。"""
    if not segments:
        return False, "ASR 返回空 segments"
    text = _joined_text(segments)
    if len(text) < 2:
        return False, f"ASR 正文过短({len(text)} 字)"
    patterns = tuple(asr_online.REFUSAL_PATTERNS) + EXTRA_REFUSAL_PATTERNS
    if _is_refusal(text, patterns):
        return False, f"ASR 返回拒答/占位文案: {text[:80]!r}"
    return True, ""


def _is_retryable(exc: Exception) -> bool:
    """该失败是否值得在**同一家**上重试。

    网络超时 / 5xx → 可重试;余额不足 / key 无效 / 拒答 / 音频无效 → 不可重试
    (换 provider 也没用,继续烧钱无意义)。
    """
    code = getattr(exc, "code", "") or ""
    if code in {"AUDIO_INVALID", "ASR_EMPTY", "ASR_PROVIDER_ERROR", "ASR_REFUSAL"}:
        return False
    name = type(exc).__name__
    if name in {"OnlineASRNotConfigured", "AudioInvalidError", "ASREmptyError",
                "ASRRefusalError"}:
        return False
    msg = str(exc).lower()
    if any(k in msg for k in ("401", "403", "insufficient", "余额", "invalid api key",
                              "unauthorized", "quota", "invalid_audio",
                              "token plan 用量上限", "rate_limit_error",
                              "账号封禁", "tos_violation", "all pool accounts are banned")):
        return False
    return True


def transcribe(audio_path: Path, *, provider: str = "auto",
               log: list[str] | None = None) -> ASRResult:
    """在线转写。``provider`` 取 ``auto`` / ``minimax`` / ``gemini``。

    ``auto`` 按 MiniMax → Gemini 顺序尝试;单家失败且失败原因不可重试时
    直接换下一家,**不在同一家上反复烧钱**。

    失败时抛 :class:`ASRFailure`,其 ``attempts`` 字段带每家通道的
    (provider, ok, 耗时, 错误码/摘要),供写进 ``result.json["asr_attempts"]``。
    """
    asr_online = _load_asr_online()
    order = list(AUTO_ORDER) if provider == "auto" else [provider]
    if not order:
        raise ASRFailure(f"未知 asr provider: {provider}", code="ASR_PROVIDER_UNKNOWN")

    attempts: list[dict] = []
    last_error = ""
    last_code = "ALL_ASR_PROVIDERS_FAILED"

    for prov in order:
        started = time.monotonic()
        saved = {k: os.environ.get(k) for k in ("ASR_ONLINE_PROVIDER", "ASR_ONLINE_MODEL")}
        buf = io.StringIO()
        try:
            os.environ["ASR_ONLINE_PROVIDER"] = prov
            os.environ.pop("ASR_ONLINE_MODEL", None)
            with contextlib.redirect_stdout(buf):
                segments, media_info = asr_online.transcribe_online_with_media(audio_path)
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", None) or type(e).__name__
            retryable = _is_retryable(e)
            last_error = f"{type(e).__name__}: {e}"[:300]
            last_code = code
            attempts.append({
                "provider": prov, "ok": False,
                "elapsed_sec": round(time.monotonic() - started, 2),
                "error_code": code, "error": last_error, "retryable": retryable,
            })
            if log is not None:
                log.append(f"[asr] {prov} 失败({code}): {last_error}")
            continue
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            if log is not None and buf.getvalue().strip():
                log.append(f"[asr] {prov} stdout: {buf.getvalue().strip()[:2000]}")

        actual = str((media_info or {}).get("provider") or "")
        if actual in LOCAL_ENGINES:
            # 防御性二次保险:绝不允许本地引擎的结果进来
            last_error = f"ASR 返回本地引擎 {actual},已拒绝"
            last_code = "LOCAL_ENGINE_REFUSED"
            attempts.append({
                "provider": prov, "ok": False,
                "elapsed_sec": round(time.monotonic() - started, 2),
                "error_code": "LOCAL_ENGINE_REFUSED", "error": last_error,
            })
            if log is not None:
                log.append(f"[asr] {last_error}")
            continue

        ok, why = validate_segments(segments, asr_online)
        elapsed = round(time.monotonic() - started, 2)
        if not ok:
            last_error = why
            last_code = "ASR_EMPTY_OR_REFUSAL"
            attempts.append({
                "provider": prov, "ok": False, "elapsed_sec": elapsed,
                "error_code": "ASR_EMPTY_OR_REFUSAL", "error": why[:200],
            })
            if log is not None:
                log.append(f"[asr] {prov} 门禁未过: {why}")
            continue

        attempts.append({"provider": actual or prov, "ok": True, "elapsed_sec": elapsed})
        if log is not None:
            log.append(f"[asr] {prov} ok: {len(segments)} 段, {elapsed}s")
        return ASRResult(segments=list(segments), provider=actual or prov,
                         media_info=dict(media_info or {}), elapsed_sec=elapsed,
                         attempts=attempts)

    raise ASRFailure(
        last_error or "所有在线 ASR 通道均失败",
        code="ALL_ASR_PROVIDERS_FAILED",
        attempts=attempts,
    )
