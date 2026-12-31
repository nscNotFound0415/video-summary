"""核心编排 —— 输入识别 → 字幕/下载 → ASR → 质检 → 落盘 → 返回结果字典。

**绝不** ``sys.exit()``:预期内的业务失败都通过返回字典的
``status`` / ``error_code`` 表达。只有代码 bug 才抛未捕获异常。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from . import audio as audio_mod
from . import bili as bili_mod
from . import output as output_mod
from . import quality as quality_mod
from . import paths
from .paths import DEFAULT_RUNS_DIR, ensure_dir

VERSION = "1.0.0"

#: 独立部署(无 agent-new)时的 cookie 引导文案
_COOKIE_STANDALONE_HINT = (
    "请通过环境变量 BILIBILI_COOKIE_HEADER 或 BILIBILI_COOKIES_FILE"
    "(或把已登录的 B站 cookie 放到 ~/.config/video-parse/bilibili_cookies.txt)提供已登录的 B站 cookie。"
)


def _cookie_refresh_hint() -> str:
    """本机存在 cookie 刷新工具时给出其路径,否则给独立环境配置引导。"""
    tool = paths.apps_dir() / "视频解析" / "scripts" / "bili_login.py"
    if tool.exists():
        return f"cookie 刷新工具:{tool}"
    return _COOKIE_STANDALONE_HINT


#: 退出码表(与 README / SKILL.md 一致)
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_BLOCKED_AUTH = 3
EXIT_BLOCKED_PLATFORM = 4
EXIT_BLOCKED_ENTITLEMENT = 5
EXIT_FAILED = 6

#: 幂等键前缀
IDEMPOTENCY_PREFIX = "video-parse/v1:"

#: 本地文件 canonical_id 用 sha256 前 16 位
FILE_HASH_LEN = 16


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _safe_key(text: str, limit: int = 60) -> str:
    """把任意标题压成安全的目录名。"""
    s = re.sub(r"[^\w一-鿿.-]+", "-", (text or "").strip())
    s = s.strip("-._") or "video"
    return s[:limit]


def _sha256_file(path: Path, *, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _idempotency_key(canonical_id: str) -> str:
    return hashlib.sha256((IDEMPOTENCY_PREFIX + canonical_id).encode("utf-8")).hexdigest()


def _base_result(source: str) -> dict:
    return {
        "version": VERSION,
        "status": "failed",
        "exit_code": EXIT_FAILED,
        "error_code": "",
        "cache_hit": False,
        "input": source,
        "canonical_id": "",
        "idempotency_key": "",
        "platform": "",
        "source_kind": "",
        "title": "",
        "source_url": "",
        "duration_sec": 0.0,
        "segment_count": 0,
        "char_count": 0,
        "asr_provider": "",
        "timestamp_precision": "",
        "coverage": {},
        "summary": "",
        "summary_status": "not_requested",
        "files": {},
        "warnings": [],
        "asr_attempts": [],
        "trusted_ranges": [],
        "segments": [],
        "detail": "",
        "elapsed_sec": 0.0,
        "generated_at": _now_iso(),
    }


def _char_count(segments: list[dict]) -> int:
    return sum(len(str(s.get("text") or "").strip()) for s in segments or [])


def _resolve_out_dir(out_dir: str | Path | None, *, key_hint: str) -> Path:
    """产物目录:``--out`` 指定,否则 ``~/.local/share/video-parse/runs/<safe-key>/``。"""
    if out_dir:
        return ensure_dir(Path(out_dir).expanduser())
    return ensure_dir(DEFAULT_RUNS_DIR / _safe_key(key_hint))


def _load_cached(out_dir: Path, canonical_id: str) -> dict | None:
    """读同目录下已成功的 ``result.json``(缓存命中用)。"""
    path = Path(out_dir) / "result.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("status") != "succeeded":
        return None
    if data.get("canonical_id") != canonical_id:
        return None
    if not data.get("segments"):
        return None
    return data


def transcribe(source: str, *, out_dir: str | Path | None = None, summary: bool = False,
               summary_model: str | None = None, asr_provider: str = "auto",
               no_cache: bool = False, keep_audio: bool = False,
               summary_base_url: str | None = None,
               summary_api_key: str | None = None) -> dict:
    """把一个视频/音频解析成带时间戳的逐字稿。

    返回与 ``result.json`` 完全一致的字典(含 ``exit_code``)。
    """
    started = time.monotonic()
    source = str(source or "").strip()
    result = _base_result(source)
    log: list[str] = [f"[video-parse] {VERSION} start: {source}"]

    try:
        result = _run(source, out_dir=out_dir, summary=summary,
                      summary_model=summary_model, asr_provider=asr_provider,
                      no_cache=no_cache, keep_audio=keep_audio,
                      summary_base_url=summary_base_url,
                      summary_api_key=summary_api_key, log=log)
    except Exception as e:  # noqa: BLE001 — 代码 bug 才走到这里
        result = _base_result(source)
        result["status"] = "failed"
        result["exit_code"] = EXIT_FAILED
        result["error_code"] = "INTERNAL_ERROR"
        result["detail"] = f"{type(e).__name__}: {e}"[:500]
        log.append(f"[video-parse] 未捕获异常: {type(e).__name__}: {e}")

    result["elapsed_sec"] = round(time.monotonic() - started, 2)

    # run.log 落盘(失败清理也要尽力写)
    try:
        out_path = result.get("files", {}).get("result") or ""
        log_dir = Path(out_path).parent if out_path else None
        if log_dir is not None:
            output_mod.write_run_log(log_dir, log)
    except Exception:
        pass
    return result


def _run(source: str, *, out_dir, summary, summary_model, asr_provider, no_cache,
         keep_audio, summary_base_url, summary_api_key, log) -> dict:
    parsed = bili_mod.parse_input(source)

    # ---- 不支持的平台 ----
    if parsed.get("kind") == "unsupported":
        result = _base_result(source)
        plat = parsed.get("platform") or "该平台"
        result.update({
            "status": "blocked",
            "exit_code": EXIT_BLOCKED_PLATFORM,
            "error_code": "UNSUPPORTED_PLATFORM",
            "platform": plat,
            "detail": (f"本次能力仅保证 B站视频与本地音视频文件,{plat} 未纳入保证范围。"
                       f"未下载、未调用任何付费接口。"),
        })
        return result

    # ---- 输入无法识别 ----
    if parsed.get("kind") == "unknown":
        result = _base_result(source)
        result.update({
            "status": "failed",
            "exit_code": EXIT_USAGE,
            "error_code": "INVALID_INPUT",
            "detail": ("无法识别输入:既不是 B站链接/BV 号,也不是本地音视频文件。"
                       "支持:B站 URL/BV 号/b23 短链/分享文案,或 .mp4/.mkv/.m4a/.mp3 等本地文件。"),
        })
        return result

    if parsed.get("kind") == "local":
        return _run_local(Path(parsed["path"]), source, out_dir=out_dir, summary=summary,
                          summary_model=summary_model, asr_provider=asr_provider,
                          no_cache=no_cache, keep_audio=keep_audio,
                          summary_base_url=summary_base_url,
                          summary_api_key=summary_api_key, log=log)
    return _run_bili(source, parsed, out_dir=out_dir, summary=summary,
                     summary_model=summary_model, asr_provider=asr_provider,
                     no_cache=no_cache, keep_audio=keep_audio,
                     summary_base_url=summary_base_url,
                     summary_api_key=summary_api_key, log=log)


# ---------------------------------------------------------------- B站路径

def _run_bili(source: str, parsed: dict, *, out_dir, summary, summary_model,
              asr_provider, no_cache, keep_audio, summary_base_url,
              summary_api_key, log) -> dict:
    try:
        video = bili_mod.fetch_video(source)
    except bili_mod.BiliError as e:
        result = _base_result(source)
        result.update({
            "status": "blocked" if e.code in {"BILI_RISK_CONTROL", "AUTH_REQUIRED"} else "failed",
            "exit_code": (EXIT_BLOCKED_AUTH if e.code in {"BILI_RISK_CONTROL", "AUTH_REQUIRED"}
                          else EXIT_FAILED),
            "error_code": e.code,
            "platform": "bilibili",
            "detail": str(e)[:500],
        })
        if e.code == "BILI_RISK_CONTROL":
            result["detail"] = (
                "B站返回 HTTP 412 风控。**不得**当成「无字幕」降级去下载 + ASR。"
                "请人工确认 B站 cookie 是否有效,或稍后重试。"
                + _cookie_refresh_hint()
            )
        elif e.code == "AUTH_REQUIRED":
            result["detail"] = (
                "B站登录态失效(持有 cookie 仍报未登录)。请人工重新扫码登录刷新 cookie; "
                + _cookie_refresh_hint()
                + " 本工具绝不自动弹扫码、也绝不改 cookie 文件。"
            )
        return result

    result = _base_result(source)
    result.update({
        "platform": "bilibili",
        "title": video.title,
        "source_url": video.url,
        "duration_sec": float(video.duration or 0),
        "canonical_id": video.canonical_id,
        "idempotency_key": _idempotency_key(video.canonical_id),
        "warnings": list(video.warnings),
    })

    # 充电专属无权益 → 零下载零 ASR
    if video.exclusive and not video.entitled:
        result.update({
            "status": "blocked",
            "exit_code": EXIT_BLOCKED_ENTITLEMENT,
            "error_code": "NO_ENTITLEMENT",
            "detail": ("该视频为充电专属,当前账号无观看权益。"
                       "只保留标题与链接,不下载、不转写、绝不代为购买付费。"),
        })
        target = _resolve_out_dir(out_dir, key_hint=f"bili-{video.bvid}")
        result["files"] = {"result": str(target / "result.json")}
        output_mod.write_json(Path(target) / "result.json", result)
        return result

    out_path = _resolve_out_dir(out_dir, key_hint=f"bili-{video.bvid}")

    # 缓存命中
    cached = None if no_cache else _load_cached(out_path, video.canonical_id)
    if cached is not None:
        result.update(_reuse_cached(cached, result, out_path, log))
        _maybe_summary(result, cached.get("segments") or [], summary=summary,
                       summary_model=summary_model, summary_base_url=summary_base_url,
                       summary_api_key=summary_api_key, out_path=out_path, log=log,
                       cached=cached)
        output_mod.write_json(Path(out_path) / "result.json", result)
        return result

    # ---- 原生字幕 ----
    if video.subtitle_available and video.segments:
        return _finish_with_segments(result, video.segments, out_path,
                                     source_kind="native_subtitle",
                                     timestamp_precision="exact",
                                     asr_provider="", media_info={}, log=log,
                                     summary=summary, summary_model=summary_model,
                                     summary_base_url=summary_base_url,
                                     summary_api_key=summary_api_key)

    # ---- 无字幕 → 下载音轨 + 在线 ASR ----
    work = ensure_dir(Path(out_path) / "work")
    expected = float(video.duration or 0)
    artifact = None
    try:
        artifact = audio_mod.download_bilibili_audio(
            video.url, work, bvid=video.bvid, cid=video.cid)
        if audio_mod.check_short_read(artifact.duration_sec, expected):
            log.append(f"[audio] 首拉短读: 实测 {artifact.duration_sec:.1f}s / 期望 {expected:.1f}s,换 bestaudio 重试")
            for p in work.glob("audio.*"):
                try:
                    p.unlink()
                except OSError:
                    pass
            artifact = audio_mod.download_bilibili_audio(
                video.url, work, audio_format="bestaudio/best",
                bvid=video.bvid, cid=video.cid)
            if audio_mod.check_short_read(artifact.duration_sec, expected):
                raise audio_mod.AudioError(
                    f"音轨短读:实测 {artifact.duration_sec:.1f}s,期望 {expected:.1f}s"
                    f"(低于期望的 60%),拒绝把半截音频送转写",
                    code="AUDIO_SHORT_READ",
                )
    except audio_mod.AudioError as e:
        result.update({
            "status": "failed",
            "exit_code": EXIT_FAILED,
            "error_code": e.code,
            "detail": str(e)[:500],
        })
        result["files"] = {"result": str(Path(out_path) / "result.json")}
        output_mod.write_json(Path(out_path) / "result.json", result)
        return result

    try:
        asr_result = _do_asr(artifact.path, asr_provider, log)
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", "ALL_ASR_PROVIDERS_FAILED")
        result.update({
            "status": "failed",
            "exit_code": EXIT_FAILED,
            "error_code": code,
            "detail": str(e)[:500],
            "asr_attempts": list(getattr(e, "attempts", []) or []),
        })
        result["files"] = {"result": str(Path(out_path) / "result.json")}
        output_mod.write_json(Path(out_path) / "result.json", result)
        return result

    result["asr_attempts"] = list(asr_result.attempts)
    result["duration_sec"] = float(artifact.duration_sec or video.duration or 0)
    result["trusted_ranges"] = asr_result.media_info.get("trusted_ranges") or []

    out = _finish_with_segments(result, asr_result.segments, out_path,
                                source_kind="asr",
                                timestamp_precision="approximate",
                                asr_provider=asr_result.provider,
                                media_info=asr_result.media_info, log=log,
                                summary=summary, summary_model=summary_model,
                                summary_base_url=summary_base_url,
                                summary_api_key=summary_api_key)

    # 清理临时音频(默认清,--keep-audio 保留)
    if not keep_audio:
        cleanup_paths = [artifact.path]
        cleanup_paths += sorted(work.glob("audio.*"))
        for err in audio_mod.cleanup_audio(cleanup_paths):
            out["warnings"].append(f"cleanup: {err}")
        try:
            if work.exists() and not any(work.iterdir()):
                work.rmdir()
        except OSError:
            pass
    else:
        out["files"]["audio"] = str(artifact.path)
    output_mod.write_json(Path(out_path) / "result.json", out)
    return out


# ---------------------------------------------------------------- 本地文件路径

def _run_local(path: Path, source: str, *, out_dir, summary, summary_model,
               asr_provider, no_cache, keep_audio, summary_base_url,
               summary_api_key, log) -> dict:
    path = Path(path).expanduser()
    result = _base_result(source)

    if not path.exists() or not path.is_file():
        result.update({
            "status": "failed",
            "exit_code": EXIT_USAGE,
            "error_code": "INVALID_INPUT",
            "detail": f"本地文件不存在或不是普通文件: {path}",
        })
        return result
    if path.suffix.lower() not in audio_mod.LOCAL_EXTS:
        result.update({
            "status": "failed",
            "exit_code": EXIT_USAGE,
            "error_code": "INVALID_INPUT",
            "detail": (f"不支持的文件类型 {path.suffix}。"
                       f"支持: {', '.join(sorted(audio_mod.LOCAL_EXTS))}"),
        })
        return result

    canonical_id = f"file:{_sha256_file(path)[:FILE_HASH_LEN]}"
    result.update({
        "platform": "local",
        "title": path.stem,
        "source_url": str(path),
        "canonical_id": canonical_id,
        "idempotency_key": _idempotency_key(canonical_id),
    })

    out_path = _resolve_out_dir(out_dir, key_hint=f"file-{canonical_id[5:]}")

    cached = None if no_cache else _load_cached(out_path, canonical_id)
    if cached is not None:
        result.update(_reuse_cached(cached, result, out_path, log))
        _maybe_summary(result, cached.get("segments") or [], summary=summary,
                       summary_model=summary_model, summary_base_url=summary_base_url,
                       summary_api_key=summary_api_key, out_path=out_path, log=log,
                       cached=cached)
        output_mod.write_json(Path(out_path) / "result.json", result)
        return result

    work = ensure_dir(Path(out_path) / "work")
    try:
        artifact = audio_mod.prepare_local_audio(path, work)
    except audio_mod.AudioError as e:
        result.update({
            "status": "failed",
            "exit_code": EXIT_FAILED,
            "error_code": e.code,
            "detail": str(e)[:500],
        })
        result["files"] = {"result": str(Path(out_path) / "result.json")}
        output_mod.write_json(Path(out_path) / "result.json", result)
        return result

    result["duration_sec"] = float(artifact.duration_sec or 0)

    try:
        asr_result = _do_asr(artifact.path, asr_provider, log)
    except Exception as e:  # noqa: BLE001
        result.update({
            "status": "failed",
            "exit_code": EXIT_FAILED,
            "error_code": getattr(e, "code", "ALL_ASR_PROVIDERS_FAILED"),
            "detail": str(e)[:500],
            "asr_attempts": list(getattr(e, "attempts", []) or []),
        })
        result["files"] = {"result": str(Path(out_path) / "result.json")}
        output_mod.write_json(Path(out_path) / "result.json", result)
        return result

    result["asr_attempts"] = list(asr_result.attempts)
    result["trusted_ranges"] = asr_result.media_info.get("trusted_ranges") or []

    out = _finish_with_segments(result, asr_result.segments, out_path,
                                source_kind="asr",
                                timestamp_precision="approximate",
                                asr_provider=asr_result.provider,
                                media_info=asr_result.media_info, log=log,
                                summary=summary, summary_model=summary_model,
                                summary_base_url=summary_base_url,
                                summary_api_key=summary_api_key)

    if not keep_audio and artifact.converted:
        for err in audio_mod.cleanup_audio([artifact.path]):
            out["warnings"].append(f"cleanup: {err}")
    output_mod.write_json(Path(out_path) / "result.json", out)
    return out


# ---------------------------------------------------------------- 公共收尾

def _do_asr(audio_path: Path, asr_provider: str, log: list[str]):
    from . import asr as asr_mod  # noqa: PLC0415 — 惰性,避免 import 期副作用
    return asr_mod.transcribe(audio_path, provider=asr_provider, log=log)


def _finish_with_segments(result: dict, segments: list[dict], out_path: Path, *,
                           source_kind: str, timestamp_precision: str, asr_provider: str,
                           media_info: dict, log: list[str], summary: bool,
                           summary_model, summary_base_url, summary_api_key) -> dict:
    """质检 → 落盘 → 返回结果字典。"""
    segments = [s for s in (segments or []) if str(s.get("text") or "").strip()]
    duration = float(result.get("duration_sec") or 0)
    cov = quality_mod.compute_coverage(segments, duration)
    failed_chunks = int((media_info or {}).get("failed_chunks") or 0)

    result["segments"] = segments
    result["source_kind"] = source_kind
    result["timestamp_precision"] = timestamp_precision
    result["asr_provider"] = asr_provider
    result["segment_count"] = len(segments)
    result["char_count"] = _char_count(segments)
    result["coverage"] = cov.to_dict()
    result["status"] = "succeeded"
    result["exit_code"] = EXIT_OK
    result["error_code"] = ""

    warns = quality_mod.build_warnings(segments, duration, cov, failed_chunks=failed_chunks)
    for w in result.get("warnings", []):
        if w not in warns:
            warns.append(w)
    result["warnings"] = warns

    files: dict[str, str] = {}
    tpath = output_mod.write_transcript(out_path, result)
    spath = output_mod.write_segments(out_path, result)
    files["transcript"] = str(tpath)
    files["segments"] = str(spath)
    files["result"] = str(Path(out_path) / "result.json")
    result["files"] = files

    if summary:
        _maybe_summary(result, segments, summary=True, summary_model=summary_model,
                       summary_base_url=summary_base_url, summary_api_key=summary_api_key,
                       out_path=out_path, log=log, cached=None)

    output_mod.write_json(Path(out_path) / "result.json", result)
    return result


def _reuse_cached(cached: dict, result: dict, out_path: Path, log: list[str]) -> dict:
    """复用缓存结果(不重新下载、不调 ASR)。"""
    result.update({
        "status": "succeeded",
        "exit_code": EXIT_OK,
        "error_code": "",
        "cache_hit": True,
        "segments": cached.get("segments") or [],
        "source_kind": cached.get("source_kind") or result.get("source_kind"),
        "timestamp_precision": cached.get("timestamp_precision") or "",
        "asr_provider": cached.get("asr_provider") or "",
        "duration_sec": cached.get("duration_sec") or result.get("duration_sec"),
        "segment_count": cached.get("segment_count") or 0,
        "char_count": cached.get("char_count") or 0,
        "coverage": cached.get("coverage") or {},
        "trusted_ranges": cached.get("trusted_ranges") or [],
        "warnings": list(cached.get("warnings") or []),
        "title": cached.get("title") or result.get("title"),
        "source_url": cached.get("source_url") or result.get("source_url"),
        "asr_attempts": [],
    })
    files = dict(cached.get("files") or {})
    files["transcript"] = str(Path(out_path) / "transcript.md")
    files["segments"] = str(Path(out_path) / "segments.json")
    files["result"] = str(Path(out_path) / "result.json")
    result["files"] = files
    log.append("[cache] 命中缓存,未下载、未调用 ASR")
    return result


def _maybe_summary(result: dict, segments: list[dict], *, summary: bool,
                   summary_model, summary_base_url, summary_api_key,
                   out_path: Path, log: list[str], cached: dict | None) -> None:
    """按需补跑摘要(缓存命中时也能只补摘要)。"""
    if not summary:
        if cached and cached.get("summary"):
            result["summary"] = cached.get("summary") or ""
            result["summary_status"] = cached.get("summary_status") or "succeeded"
            if cached.get("files", {}).get("summary"):
                result["files"]["summary"] = cached["files"]["summary"]
        return

    from . import summarize as sum_mod  # noqa: PLC0415
    try:
        text = sum_mod.summarize_transcript(
            segments, model=summary_model, base_url=summary_base_url,
            api_key=summary_api_key)
    except Exception as e:  # noqa: BLE001 — 摘要失败不拖垮逐字稿
        result["summary_status"] = "failed"
        result["summary_error"] = str(e)[:300]
        result["warnings"].append(f"summary_failed: {str(e)[:200]}")
        log.append(f"[summary] 失败: {e}")
        return

    result["summary"] = text
    result["summary_status"] = "succeeded"
    try:
        spath = output_mod.write_summary(out_path, text)
        result["files"]["summary"] = str(spath)
    except Exception as e:  # noqa: BLE001
        result["warnings"].append(f"summary_write_failed: {e}")
    log.append("[summary] ok")
