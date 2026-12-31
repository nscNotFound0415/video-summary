"""asr_online.py — 在线 ASR(本地零算力转写), 多形态自适应 + 长音频切片

为什么要它:
  本机 2 核 3.6G 无 GPU, 跑 faster-whisper 太慢 —— "ASR 优先在线"是硬要求。
  旧在线路径 qwen_filetrans 是「公网 URL 直传」(input.file_url), 要求素材有可被
  阿里云抓取的公网地址, B 站 CDN 还会被拒载 → 命中黑名单反而退回最慢的本地路径。
  本模块走另一条路: 直接把音频字节 multipart / base64 上传, 不需要公网 URL。

三种上传形态(自动识别, 也可以 ASR_ONLINE_PROVIDER 强制):
  1. openai    POST {base}/audio/transcriptions     (multipart, OpenAI 兼容)
               DashScope compatible-mode / SiliconFlow / OpenAI
  2. minimax   POST {base}/speech_to_text           (multipart, model=asr-1.0)
               https://api.minimaxi.com/v1 —— 单次硬上限 500s / 50MB, 必须切片
               (响应 segments[].start/end 单位是「秒」)
  3. gemini    POST {base}/chat/completions         (input_audio content part)
               本地 antigravity 网关(127.0.0.1:8045) —— 不需要额外申请 key

配置发现优先级(高 → 低, 全自动, 换端点不用改代码):
  1. ASR_ONLINE_BASE_URL + ASR_ONLINE_MODEL (+ ASR_ONLINE_API_KEY)
  2. MINIMAX_API_KEY / .env 里的 MINIMAX_API_KEY            → minimax
  3. ~/.zcode/v2/provider_config.json 里 minimax 供应商的 key → minimax
  4. LLM 配置(LLM_BASE_URL / config.yaml llm:)指向 minimaxi 且带 key → minimax
  5. ~/.zcode/v2/provider_config.json 里的 gemini 网关        → gemini chat
  全部未命中 → 本模块完全惰性(不做任何网络调用), 由调用方回落本地。

可调环境变量:
  ASR_ONLINE_PROVIDER   auto|openai|minimax|gemini   默认 auto
  ASR_ONLINE_BASE_URL   端点(含 /v1)
  ASR_ONLINE_API_KEY    密钥
  ASR_ONLINE_MODEL      模型名
  ASR_ONLINE_LANGUAGE   默认 zh
  ASR_ONLINE_TIMEOUT    单次请求超时秒数, 默认 300
  ASR_ONLINE_CHUNK_SEC  切片长度秒, 默认按 provider(gemini 180 / minimax 420 / openai 0=不切)
  MINIMAX_API_KEY       MiniMax 语音 key(发现用)
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

APP_ROOT = Path(__file__).resolve().parent.parent
PROVIDER_CONFIG = Path(os.environ.get("ZCODE_PROVIDER_CONFIG")
                       or (Path.home() / ".zcode" / "v2" / "provider_config.json"))

MINIMAX_BASE_URL = "https://api.minimaxi.com/v1"
MINIMAX_ASR_MODEL = "asr-1.0"
# MiniMax 单次 500s 硬上限(超了 400 不截断), 留安全边界
DEFAULT_CHUNK_SEC = {"minimax": 420, "gemini": 180, "openai": 0}
# gemini 网关转写首选 gemini-3.8-flash (实测延迟低且与本地网关完全兼容)
GEMINI_ASR_MODEL = "gemini-3.8-flash"
# 3.8-flash 在本机网关对长音频可能 502；3.5-flash-lite 实测可出 57 句，作为后备
GEMINI_ASR_FALLBACKS = ("gemini-3.5-flash-lite", "gemini-3.8-flash-low", "gemini-3.7-flash")

_TS_LINE = re.compile(r"^\s*[\[【]\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*[\]】]\s*(.*)$")
_THINK_BLOCK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.S | re.I)


class OnlineASRNotConfigured(RuntimeError):
    pass


class OnlineASRError(RuntimeError):
    pass


class ASRErrorBase(OnlineASRError):
    """带结构化原因码的 ASR 失败基类; 业务层据此映射失败原因, 禁止吞掉。"""

    code: str = "ASR_ERROR"
    needs_review: bool = False

    def __init__(self, message: str, *, code: Optional[str] = None,
                 needs_review: bool = False) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.needs_review = bool(needs_review) or bool(type(self).needs_review)


class AudioInvalidError(ASRErrorBase):
    """送检音频无效: 字节数为 0 / 容器不可解析 / 一次标准转码后重探测仍无有效时长。"""

    code = "AUDIO_INVALID"

    def __init__(self, message: str, *, audio_bytes: int = 0, probe_sec: float = 0.0,
                 converted: bool = False, convert_error: str = "",
                 code: Optional[str] = None, needs_review: bool = False) -> None:
        super().__init__(message, code=code, needs_review=needs_review)
        self.audio_bytes = int(audio_bytes)
        self.probe_sec = float(probe_sec)
        self.converted = bool(converted)
        self.convert_error = convert_error


class ASREmptyError(ASRErrorBase):
    """provider 返回 0 段, 或全部段落为空白/标点。"""

    code = "ASR_EMPTY"


class ASRRefusalError(ASRErrorBase):
    """provider 返回说明/拒答文本(而非转写)。"""

    def __init__(self, message: str, *, code: str = "ASR_PROVIDER_ERROR",
                 needs_review: bool = False, snippet: str = "") -> None:
        super().__init__(message, code=code, needs_review=needs_review)
        self.snippet = snippet


# 拒答语义冻结短语表(与 finance-intel a/filter_a2 各存一份, 两侧测试断言同一张表)。
REFUSAL_PATTERNS: Tuple[str, ...] = (
    "未检测到音频",
    "检测不到音频",
    "未发现音频",
    "没有音频",
    "没有可转写",
    "无法转写",
    "无法识别",
    "音频无效",
    "invalid audio",
    "no valid audio",
    "no audio detected",
)


# ---------------------------------------------------------------- 配置发现

def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or default).strip()


def _dotenv_get(key: str) -> str:
    """直接瞄一眼 APP_ROOT/.env —— 保证本模块单独跑也能发现 key。"""
    p = APP_ROOT / ".env"
    if not p.exists():
        return ""
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    except Exception:
        pass
    return ""


def _llm_points_at_minimax() -> tuple[str, str]:
    """LLM 配置若指向 api.minimaxi.com 且带 key, 那个 key 通常也能调 ASR。"""
    base = _env("LLM_BASE_URL") or _env("MINIMAX_BASE_URL")
    key = _env("LLM_API_KEY") or _dotenv_get("LLM_API_KEY")
    yaml_base, yaml_key = "", ""
    try:
        import yaml  # noqa: PLC0415
        y = yaml.safe_load((APP_ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
        llm = y.get("llm") or {}
        yaml_base = (llm.get("base_url") or "").strip()
        yaml_key = (llm.get("api_key") or "").strip()
    except Exception:
        pass
    base = base or yaml_base
    key = key or yaml_key
    if key and "minimaxi" in (base or MINIMAX_BASE_URL):
        return base or MINIMAX_BASE_URL, key
    return "", ""


def _discover_minimax_key() -> str:
    """从 ZCode provider 配置里捞 MiniMax 的 apiKey。

    ZCode 里配了 minimax 供应商就一定有 key, 那把 key 同时能调 ASR
    (speech_to_text 与 LLM 共用同一平台鉴权), 所以没必要让用户把它复制到 .env。
    """
    if not PROVIDER_CONFIG.exists():
        return ""
    try:
        cfg = json.loads(PROVIDER_CONFIG.read_text(encoding="utf-8"))
        rules = (cfg.get("config", {})
                    .get("providerConfigRules", {})
                    .get("providerRules", []))
    except Exception:
        return ""
    for r in rules:
        pid = str(r.get("providerId") or "").lower()
        if "minimax" not in pid and "minimaxi" not in pid:
            continue
        c = r.get("config") or {}
        key = ((c.get("access") or {}).get("apiKey") or "").strip()
        if key:
            return key
    return ""


def _discover_gemini_gateway() -> tuple[str, str, str]:
    """从 ZCode provider 配置里找一个本地 gemini 网关(能收 input_audio)。"""
    if not PROVIDER_CONFIG.exists():
        return "", "", ""
    try:
        cfg = json.loads(PROVIDER_CONFIG.read_text(encoding="utf-8"))
        rules = (cfg.get("config", {})
                    .get("providerConfigRules", {})
                    .get("providerRules", []))
    except Exception:
        return "", "", ""
    for r in rules:
        pid = str(r.get("providerId") or "")
        c = r.get("config") or {}
        base = ((c.get("api") or {}).get("baseUrl") or "").strip()
        key = ((c.get("access") or {}).get("apiKey") or "").strip()
        if "gemini" not in pid.lower() or not base:
            continue
        return base, key, GEMINI_ASR_MODEL
    return "", "", ""


def resolve_config() -> dict:
    """返回可用的在线 ASR 配置; 不可用则返回 {}。"""
    forced = _env("ASR_ONLINE_PROVIDER").lower()
    if forced in ("", "auto"):
        forced = ""
    base = _env("ASR_ONLINE_BASE_URL")
    key = _env("ASR_ONLINE_API_KEY")
    model = _env("ASR_ONLINE_MODEL")

    def _finish(provider: str, b: str, k: str, m: str) -> dict:
        if not (b and m):
            return {}
        return {
            "provider": forced or provider,
            "base_url": b.rstrip("/"),
            "api_key": k,
            "model": m,
            "language": _env("ASR_ONLINE_LANGUAGE", "zh") or "zh",
            "timeout": int(_env("ASR_ONLINE_TIMEOUT") or 300),
            "chunk_sec": int(_env("ASR_ONLINE_CHUNK_SEC") or 0)
                         or DEFAULT_CHUNK_SEC.get(forced or provider, 0),
        }

    # 1) 显式 ASR_ONLINE_* 覆盖
    if base and model:
        prov = forced or ("minimax" if "minimaxi" in base else
                          "gemini" if "input_audio" in base or ":8045" in base else "openai")
        return _finish(prov, base, key, model)

    # 显式 forced=gemini 时不得被 MiniMax 自动发现劫持
    if forced == "gemini":
        b, k, m = _discover_gemini_gateway()
        if b and m:
            return _finish("gemini", b, k, model or m)
        return {}

    # 2) MINIMAX_API_KEY
    mk = _env("MINIMAX_API_KEY") or _dotenv_get("MINIMAX_API_KEY")
    if mk:
        return _finish("minimax", MINIMAX_BASE_URL, mk, model or MINIMAX_ASR_MODEL)

    # 3) ZCode provider 配置里的 MiniMax key(与本机 LLM 共用同一把)
    zk = _discover_minimax_key()
    if zk:
        return _finish("minimax", MINIMAX_BASE_URL, zk, model or MINIMAX_ASR_MODEL)

    # 4) LLM 配置本身就指向 minimax(绍臣那套 token plan)
    b, k = _llm_points_at_minimax()
    if k:
        return _finish("minimax", b, k, model or MINIMAX_ASR_MODEL)

    # 5) 本地 gemini 网关(无需额外 key)
    if forced in ("", "auto", "gemini"):
        b, k, m = _discover_gemini_gateway()
        if b and m:
            return _finish("gemini", b, k, model or m)

    return {}


def online_asr_configured() -> bool:
    return bool(resolve_config())


def describe_config() -> str:
    c = resolve_config()
    if not c:
        return "在线 ASR: 未配置(将回落本地)"
    return (f"在线 ASR: provider={c['provider']} model={c['model']} "
            f"base={c['base_url']} key={'有' if c['api_key'] else '无'} "
            f"chunk={c['chunk_sec'] or '整段'}s")


# ---------------------------------------------------------------- 工具

def _multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    """最小 multipart/form-data 编码(避免为了一处上传引入第三方依赖)。"""
    boundary = f"----asronline{uuid.uuid4().hex}"
    out = bytearray()
    for k, v in fields.items():
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode()
        out += f"{v}\r\n".encode()
    for k, (fname, content, ctype) in files.items():
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'.encode()
        out += f"Content-Type: {ctype}\r\n\r\n".encode()
        out += content
        out += b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


_MIME = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
    ".flac": "audio/flac", ".ogg": "audio/ogg", ".webm": "audio/webm",
    ".mp4": "video/mp4",
}


def _ffmpeg() -> str:
    p = _env("FFMPEG_PATH")
    if p and Path(p).exists():
        return p
    try:
        import imageio_ffmpeg  # noqa: PLC0415
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def _probe_duration(path: Path) -> float:
    """用 ffmpeg 的 stderr 读时长(本机没装独立 ffprobe)。"""
    try:
        r = subprocess.run(
            [_ffmpeg(), "-hide_banner", "-i", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        m = re.search(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", r.stderr or "")
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


def probe_duration_seconds(path: Path) -> float:
    """公开的时长探测(ffmpeg stderr 解析), 失败返回 0.0。供业务层做送检前预检。"""
    try:
        return float(_probe_duration(Path(path)) or 0.0)
    except Exception:
        return 0.0


def _audio_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def _split_audio(path: Path, chunk_sec: int, workdir: Path) -> list[tuple[float, Path]]:
    """按 chunk_sec 切成 mono 16k mp3; 返回 [(起始秒, 分片路径)]。

    chunk_sec<=0 或时长不超过一片 → 原样单段(仍会转成 mp3, 保证格式被上游接受)。

    无效音频不再回退原文件: 字节为 0, 或探测不出时长且一次标准转码后重探测
    仍 <=0, 均抛 ``AudioInvalidError``; 切片循环一片都没产出也抛该异常。
    """
    size = _audio_size(path)
    if size <= 0:
        raise AudioInvalidError("送检音频字节数为 0", audio_bytes=size, probe_sec=0.0)

    dur = _probe_duration(path)
    if chunk_sec <= 0 or dur <= 0 or dur <= chunk_sec:
        out = workdir / "chunk_0000.mp3"
        cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", str(out)]
        convert_error = ""
        converted = False
        try:
            subprocess.run(cmd, capture_output=True, timeout=1800, check=True)
            if out.exists() and out.stat().st_size > 0:
                converted = True
        except Exception as e:
            convert_error = f"{type(e).__name__}: {str(e)[:200]}"

        if converted:
            if dur <= 0:
                dur = _probe_duration(out)
                if dur <= 0:
                    raise AudioInvalidError(
                        "音频无法解析, 一次标准转码后仍探测不出有效时长",
                        audio_bytes=size, probe_sec=dur, converted=True,
                        convert_error=convert_error,
                    )
            return [(0.0, out)]

        if dur <= 0:
            raise AudioInvalidError(
                "音频无法解析且标准转码失败",
                audio_bytes=size, probe_sec=dur, converted=False,
                convert_error=convert_error,
            )
        # 时长有效、仅转码失败: 沿用旧行为, 直接送原文件
        return [(0.0, path)]

    chunks: list[tuple[float, Path]] = []
    off = 0.0
    i = 0
    while off < dur - 0.4:
        out = workdir / f"chunk_{i:04d}.mp3"
        cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
               "-ss", f"{off:.3f}", "-t", f"{chunk_sec}",
               "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", str(out)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=1800, check=True)
        except Exception:
            pass
        if out.exists() and out.stat().st_size > 0:
            chunks.append((off, out))
        off += chunk_sec
        i += 1
    if not chunks:
        raise AudioInvalidError(
            "音频切片未产出任何有效分片", audio_bytes=size, probe_sec=dur,
        )
    return chunks


def re_split_sentences(text: str) -> list[str]:
    return re.split(r"(?<=[。！？!?；;\n])", text)


def _clean_text(t: str) -> str:
    """模型偶尔把汉字逐字空格分开(如「開 放 時 間」) → 去掉 CJK 之间的空格。"""
    t = (t or "").strip()
    return re.sub(r"(?<=[\u3400-\u9fff])[ \t]+(?=[\u3400-\u9fff])", "", t)


def _norm_segments(raw) -> list[dict]:
    """把 verbose_json 的 segments[] 归一成 {start,end,text}。"""
    out: list[dict] = []
    if not isinstance(raw, list):
        return out
    for s in raw:
        if not isinstance(s, dict):
            continue
        text = _clean_text(s.get("text"))
        if not text:
            continue
        start = float(s.get("start") or 0.0)
        seg = {"start": start, "end": float(s.get("end") or start), "text": text}
        if s.get("speaker"):
            seg["speaker_name"] = str(s["speaker"])
        out.append(seg)
    return out


def _refine_granularity(segs: list[dict], max_sec: float = 20.0) -> list[dict]:
    """把过粗的分段拆到句级, 时间轴在各段真实边界内按字数插值。

    实测 MiniMax 会把整段连续讲话并成一条(7 分钟只给 8 段, 每段 ~55s),
    直接落盘成字幕的话笔记时间轴会粗得没法用; 而大模型返回的分段边界
    (start/end) 本身是准的, 所以在边界内插值既能保真文本又能拿回句级粒度。
    """
    out: list[dict] = []
    for s in segs:
        dur = float(s.get("end") or 0.0) - float(s.get("start") or 0.0)
        if dur <= max_sec or not s.get("text"):
            out.append(s)
            continue
        parts = _split_by_chars(s["text"], float(s.get("start") or 0.0), dur)
        if len(parts) < 2:          # 段内只有一句, 插值没意义, 保留原样
            out.append(s)
            continue
        for p in parts:
            if s.get("speaker_name"):
                p["speaker_name"] = s["speaker_name"]
            # 插值出来的句级时间轴不算 provider 真实时间轴
            p["_trusted"] = False
            p["_trusted_range"] = (float(s.get("start") or 0.0), float(s.get("end") or 0.0))
        out.extend(parts)
    return out


def _split_by_chars(text: str, offset: float, duration: float) -> list[dict]:
    """没有时间轴时, 按句长在分片时长内做比例分配(时间轴是近似值)。"""
    parts = [p.strip() for p in re_split_sentences(text) if p.strip()]
    if not parts:
        return []
    total = sum(len(p) for p in parts) or 1
    segs: list[dict] = []
    acc = 0
    for p in parts:
        start = offset + duration * acc / total
        acc += len(p)
        end = offset + duration * acc / total
        segs.append({"start": start, "end": end, "text": p})
    return segs


def _parse_timestamped_lines(text: str, offset: float) -> list[dict]:
    """解析模型给的 `[mm:ss] 句子` 行; 没有带时间戳的行则返回 []。

    带时间戳的行标记 ``_trusted=True``; 首个时间戳之前的无锚点前言不标记。
    """
    segs: list[dict] = []
    pending = ""
    for line in text.splitlines():
        line = line.strip().lstrip("-*•").strip()
        if not line:
            continue
        m = _TS_LINE.match(line)
        if m:
            a, b, c, body = m.group(1), m.group(2), m.group(3), m.group(4)
            if c is None:
                rel = int(a) * 60 + int(b)
            else:
                rel = int(a) * 3600 + int(b) * 60 + int(c)
            if pending:
                segs.append({"start": offset, "end": offset, "text": pending})
                pending = ""
            segs.append({"start": offset + rel, "end": offset + rel,
                         "text": body.strip(), "_trusted": True})
        elif segs:
            segs[-1]["text"] = (segs[-1]["text"] + line).strip()
        else:
            pending = (pending + line).strip()
    if pending:
        segs.insert(0, {"start": offset, "end": offset, "text": pending})
    return [s for s in segs if s["text"]]


def _http_json(url: str, *, body: bytes | None, headers: dict,
               timeout: int, method: str = "POST") -> dict:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise OnlineASRError(f"HTTP {e.code}: {detail}") from e
    except Exception as e:
        raise OnlineASRError(f"{type(e).__name__}: {str(e)[:200]}") from e


# ---------------------------------------------------------------- 三种形态

def _meaningful_text(text: str) -> bool:
    """是否存在字母/数字/汉字等实义字符; 纯空白与纯标点视为空。"""
    for ch in text or "":
        if unicodedata.category(ch)[0] in ("L", "N"):
            return True
    return False


def _has_refusal(text: str) -> bool:
    low = (text or "").lower()
    return any(p.lower() in low for p in REFUSAL_PATTERNS)


def _extract_gemini_content(payload: Mapping[str, Any]) -> str:
    try:
        content = payload["choices"][0]["message"]["content"] or ""
    except Exception:
        raise OnlineASRError(f"gemini 返回结构异常: {str(payload)[:200]}")
    content = _THINK_BLOCK.sub("", content)
    content = re.sub(r"^```[a-zA-Z]*\n|```$", "", content.strip(), flags=re.M).strip()
    return "\n".join(_clean_text(ln) for ln in content.splitlines())


def _payload_text(provider: str, payload: Mapping[str, Any]) -> str:
    if provider == "gemini":
        return _extract_gemini_content(payload)
    parts = [str(payload.get("text") or "")]
    raw = payload.get("segments")
    if isinstance(raw, list):
        for s in raw:
            if isinstance(s, dict):
                parts.append(str(s.get("text") or ""))
    return "\n".join(p for p in parts if p)


def _parse_provider_payload(
    provider: str, payload: Mapping[str, Any], *,
    chunk_span: float = 0.0, audio_valid: bool = True,
) -> List[Dict[str, Any]]:
    """纯函数: provider 响应 → segments; 拒答/空结果按冻结错误码抛错。可离线单测。

    - 0 段或全部段落空白/标点 → ``ASREmptyError(code="ASR_EMPTY")``
    - 命中拒答语义且 ``audio_valid=False`` → ``ASRRefusalError(code="ASR_PROVIDER_ERROR")``
    - 命中拒答语义且 ``audio_valid=True``  → ``ASRRefusalError(code="ASR_SUSPECTED_REFUSAL")``
    - 长度不单独作为失败依据: 十余字合法短答复照常接受。

    返回段落可能带内部标记 ``_trusted`` / ``_trusted_range``, 供上层只收集
    provider 真实时间轴; 对外输出前必须剥离。
    """
    text = _payload_text(provider, payload)
    if _has_refusal(text):
        snippet = re.sub(r"\s+", " ", text).strip()[:80]
        if audio_valid:
            raise ASRRefusalError(
                f"provider 回复命中拒答语义(音频已通过预检): {snippet}",
                code="ASR_SUSPECTED_REFUSAL", needs_review=True, snippet=snippet,
            )
        raise ASRRefusalError(
            f"provider 返回说明文本且输入音频无效: {snippet}",
            code="ASR_PROVIDER_ERROR", snippet=snippet,
        )

    if provider == "gemini":
        content = _extract_gemini_content(payload)
        segs = _parse_timestamped_lines(content, 0.0) \
            or _split_by_chars(content, 0.0, float(chunk_span or 0.0))
    elif provider == "minimax":
        segs = _norm_segments(payload.get("segments"))
        if segs:
            for s in segs:
                s["_trusted"] = True
            segs = _refine_granularity(segs)
        else:
            segs = [{"start": 0.0, "end": 0.0, "text": t}
                    for t in re_split_sentences((payload.get("text") or "").strip())
                    if t.strip()]
    elif provider == "openai":
        segs = _norm_segments(payload.get("segments"))
        if segs:
            for s in segs:
                s["_trusted"] = True
        else:
            segs = [{"start": 0.0, "end": 0.0, "text": t}
                    for t in re_split_sentences((payload.get("text") or "").strip())
                    if t.strip()]
    else:
        raise OnlineASRError(f"未知在线 ASR provider: {provider}")

    segs = [s for s in segs if _meaningful_text(str(s.get("text") or ""))]
    if not segs:
        raise ASREmptyError("provider 返回 0 段或全部段落为空白/标点")
    return segs


def _one_openai(chunk: Path, cfg: dict, model: Optional[str]) -> list[dict]:
    body, ctype = _multipart(
        {"model": model or cfg["model"], "language": cfg["language"],
         "response_format": "verbose_json"},
        {"file": (chunk.name, chunk.read_bytes(),
                  _MIME.get(chunk.suffix.lower(), "audio/mpeg"))},
    )
    payload = _http_json(f"{cfg['base_url']}/audio/transcriptions", body=body,
                         headers={"Content-Type": ctype,
                                  "Authorization": f"Bearer {cfg['api_key'] or 'no-key'}"},
                         timeout=cfg["timeout"])
    return _parse_provider_payload("openai", payload)


def _one_minimax(chunk: Path, cfg: dict, model: Optional[str]) -> list[dict]:
    body, ctype = _multipart(
        {"model": model or cfg["model"] or MINIMAX_ASR_MODEL,
         "response_format": "verbose_json"},
        {"file": (chunk.name, chunk.read_bytes(),
                  _MIME.get(chunk.suffix.lower(), "audio/mpeg"))},
    )
    payload = _http_json(f"{cfg['base_url']}/speech_to_text", body=body,
                         headers={"Content-Type": ctype,
                                  "Authorization": f"Bearer {cfg['api_key']}",
                                  "language": cfg["language"]},
                         timeout=cfg["timeout"])
    return _parse_provider_payload("minimax", payload)


_GEMINI_PROMPT = (
    "你是语音转写引擎。下面的音频是中文口语(可能夹英文/文言)。"
    "请逐句转写, 每句一行, 行首给出该句在音频内的相对时间戳, 格式 [分:秒](如 [01:23])。"
    "不要翻译、不要总结、不要加标题或解释, 只输出转写行。"
)


def _one_gemini(chunk: Path, cfg: dict, model: Optional[str]) -> list[dict]:
    b64 = base64.b64encode(chunk.read_bytes()).decode()
    payload = {
        "model": model or cfg["model"],
        "max_tokens": 8192,
        "temperature": 0,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": _GEMINI_PROMPT},
            {"type": "input_audio", "input_audio": {"data": b64, "format": "mp3"}},
        ]}],
    }
    body = json.dumps(payload, ensure_ascii=False).encode()
    data = _http_json(f"{cfg['base_url']}/chat/completions", body=body,
                      headers={"Content-Type": "application/json",
                               "Authorization": f"Bearer {cfg['api_key'] or 'no-key'}"},
                      timeout=cfg["timeout"])
    return _parse_provider_payload("gemini", data, chunk_span=_probe_duration(chunk))


_SHAPES = {"openai": _one_openai, "minimax": _one_minimax, "gemini": _one_gemini}

_LOCAL_WHISPER_INSTANCE = None


def _local_fallback_allowed(config_obj=None) -> bool:
    """vendored 独立版永久 online-only、fail-closed,绝不 import 外部 config 模块。

    与上游 ``apps/视频解析/scripts/asr_online.py`` 唯一差异:独立部署时没有
    agent-new 的 ``config.py`` / ``config.yaml``,直接固定返回 False,
    保证绝不回落本地 whisper。
    """
    return False


def _get_local_whisper_model():
    global _LOCAL_WHISPER_INSTANCE
    if _LOCAL_WHISPER_INSTANCE is None:
        import os
        os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
        try:
            import av
            if hasattr(av, "open") and not getattr(av, "_patched_for_metadata_errors", False):
                _orig_open = av.open
                def _safe_av_open(*args, **kwargs):
                    kwargs.pop("metadata_errors", None)
                    return _orig_open(*args, **kwargs)
                av.open = _safe_av_open
                av._patched_for_metadata_errors = True
        except Exception:
            pass
        from faster_whisper import WhisperModel
        # 使用 CPU int8 轻量 base 模型，兼顾转录准确率与极低内存占用
        _LOCAL_WHISPER_INSTANCE = WhisperModel("base", device="cpu", compute_type="int8")
    return _LOCAL_WHISPER_INSTANCE


def _one_local_whisper(chunk: Path, cfg: Optional[dict] = None, model: Optional[str] = None) -> list[dict]:
    """使用本地 faster-whisper 转写单个音频分片作为终极兜底。"""
    model = _get_local_whisper_model()
    segments, _ = model.transcribe(str(chunk), language="zh", beam_size=5)
    segs = []
    for s in segments:
        text = (s.text or "").strip()
        if not text:
            continue
        segs.append({
            "start": float(s.start),
            "end": float(s.end),
            "text": text,
            "_trusted": True,
        })
    return segs


_SHAPES["local_whisper"] = _one_local_whisper
_SHAPES["whisper"] = _one_local_whisper


def _model_chain(cfg: dict) -> list[str]:
    """一个 provider 上按顺序尝试的模型(网关会 429 限流 / 下线旧模型)。"""
    chain = [cfg["model"]]
    if cfg["provider"] == "gemini":
        extra = _env("ASR_ONLINE_MODEL_FALLBACKS")
        chain += ([m.strip() for m in extra.split(",") if m.strip()]
                  if extra else list(GEMINI_ASR_FALLBACKS))
    seen: list[str] = []
    for m in chain:
        if m and m not in seen:
            seen.append(m)
    return seen


def _fill_end_times(segs: list[dict], chunk_span: float) -> None:
    """小票时间轴只给了起点(gemini) → 用下句起点补 end, 末句补分片尾部。

    下句起点是真实锚点, 补出的 end 仍是有界可信区间; 末句没有下句锚点时只能
    用 ``chunk_span`` 合成整片尾部, 该 end 不是 provider 给出的真实时间, 因此
    给该段打 ``_end_synthetic=True``, 上层据此不把这一区间计入 trusted_ranges。
    """
    for i, s in enumerate(segs):
        if s["end"] > s["start"]:
            continue
        nxt = segs[i + 1]["start"] if i + 1 < len(segs) else None
        if nxt is not None and nxt > s["start"]:
            s["end"] = nxt
        else:
            s["end"] = s["start"] + max(1.0, chunk_span / max(len(segs), 1))
            s["_end_synthetic"] = True


def _merge_ranges(ranges: list[list[float]]) -> list[list[float]]:
    """可信区间排序合并(相接即合并), 供 media_info.trusted_ranges 使用。"""
    clean = sorted((float(a), float(b)) for a, b in ranges if float(b) > float(a))
    merged: list[list[float]] = []
    for a, b in clean:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


# ---------------------------------------------------------------- 入口

def transcribe_online_with_media(
    audio_path: Path, *, model: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """上传音频 → 在线转写, 同时返回媒体预检/时间轴可信度信息。

    返回 ``(segments, media_info)``:
    - ``segments``: 统一 ``[{start, end, text}, ...]`` (已叠加分片偏移)
    - ``media_info``: ``provider`` / ``audio_bytes`` / ``probe_sec`` / ``converted`` /
      ``chunk_count`` / ``failed_chunks`` / ``trusted_ranges`` / ``duration_source``
    - ``trusted_ranges`` 只含 provider 真实时间轴 (gemini 带 [mm:ss] 行 / openai /
      minimax 原始段); ``_split_by_chars`` / ``_refine_granularity`` 的插值时间不计入。

    Raises:
        OnlineASRNotConfigured / AudioInvalidError / ASREmptyError /
        ASRRefusalError / OnlineASRError
    """
    cfg = resolve_config()
    if not cfg:
        raise OnlineASRNotConfigured(
            "在线 ASR 未配置: 需要 ASR_ONLINE_BASE_URL+ASR_ONLINE_MODEL, "
            "或 MINIMAX_API_KEY, 或可用的本地 gemini 网关"
        )
    audio_path = Path(audio_path)
    if not audio_path.exists():
        raise OnlineASRError(f"音频文件不存在: {audio_path}")

    shape = _SHAPES.get(cfg["provider"])
    if shape is None:
        raise OnlineASRError(f"未知在线 ASR provider: {cfg['provider']}")

    audio_bytes = _audio_size(audio_path)
    initial_probe = _probe_duration(audio_path)
    workdir = Path(tempfile.mkdtemp(prefix="asr_online_"))
    try:
        chunks = _split_audio(audio_path, cfg["chunk_sec"], workdir)
        converted = initial_probe <= 0 and any(p != audio_path for _, p in chunks)
        if initial_probe > 0:
            probe_sec = initial_probe
            duration_source = "probe"
        elif chunks:
            probe_sec = _probe_duration(chunks[0][1])
            duration_source = "converted_probe" if converted else "unknown"
        else:
            probe_sec = 0.0
            duration_source = "unknown"

        total = sum(_probe_duration(p) or 0 for _, p in chunks)
        models = _model_chain(cfg) if model is None else [model]
        print(f"   [online] {cfg['provider']} {models[0]} "
              f"{len(chunks)} 片 / 约 {total/60:.1f} 分钟 → 开始转写")
        out: list[dict] = []
        trusted_ranges: list[list[float]] = []
        failed_chunks = 0
        for i, (off, chunk) in enumerate(chunks, 1):
            segs: list[dict] = []
            last_err: Optional[Exception] = None
            for m in models:
                for attempt in range(2):  # 网关偶发 429/503 限流, 退避重试
                    try:
                        segs = shape(chunk, cfg, m)
                        break
                    except Exception as e:
                        last_err = e
                        if attempt < 1:
                            time.sleep(2.0 * (attempt + 1))
                if segs:
                    break
            if not segs and cfg.get("provider") == "minimax":
                # 尝试用本地 gemini 网关兜底单个受阻分片（如遇到 422 敏感词审核拦截）
                g_base, g_key, g_model = _discover_gemini_gateway()
                if g_base:
                    try:
                        print(f"   [online] 分片 {i}/{len(chunks)} minimax 遇拦截/失败，切换 gemini 兜底...")
                        g_cfg = dict(cfg, provider="gemini", base_url=g_base, api_key=g_key, model=g_model)
                        segs = _one_gemini(chunk, g_cfg, g_model)
                    except Exception as ge:
                        print(f"   [warn] gemini 兜底分片 {i} 失败: {ge}")
            if not segs:
                # 在线 ASR 与 gemini 网关均未成功；online_only 时不得偷偷本地兜底
                if _local_fallback_allowed():
                    try:
                        print(f"   [local] 分片 {i}/{len(chunks)} 在线/网关均不可用，切入本地 faster-whisper 最终兜底...")
                        segs = _one_local_whisper(chunk)
                        if segs:
                            print(f"   [local] 分片 {i}/{len(chunks)} 本地 faster-whisper 兜底成功: +{len(segs)} 句")
                    except Exception as le:
                        print(f"   [warn] 本地 faster-whisper 兜底分片 {i} 失败: {le}")
                else:
                    print(f"   [online] 分片 {i}/{len(chunks)} 本地兜底已被 pipeline.online_only 禁止")
            if not segs:
                failed_chunks += 1
                print(f"   [warn] 分片 {i}/{len(chunks)} 转写失败: {last_err}",
                      file=sys.stderr)
                if isinstance(last_err, ASRErrorBase):
                    raise last_err
                raise OnlineASRError(f"分片 {i}/{len(chunks)} 失败: {last_err}")
            _fill_end_times(segs, _probe_duration(chunk))
            for s in segs:
                # 各形态返回的都是「分片内相对时间」, 统一叠加分片起点偏移
                seg_out = {
                    "start": float(s.get("start", 0.0)) + off,
                    "end": float(s.get("end", 0.0)) + off,
                    "text": s["text"],
                }
                if s.get("speaker_name"):
                    seg_out["speaker_name"] = s["speaker_name"]
                # 只收集 provider 真实时间轴; 插值/比例分配与 _fill_end_times
                # 用 chunk_span 合成出来的 end 都不算真实时间轴
                if s.get("_trusted"):
                    rng = None if s.get("_end_synthetic") else (seg_out["start"], seg_out["end"])
                elif s.get("_trusted_range"):
                    tr = s["_trusted_range"]
                    rng = (float(tr[0]) + off, float(tr[1]) + off)
                else:
                    rng = None
                if rng and rng[1] > rng[0]:
                    trusted_ranges.append([float(rng[0]), float(rng[1])])
                out.append(seg_out)
            print(f"   [online] 分片 {i}/{len(chunks)} ok: +{len(segs)} 句")
        if not out:
            raise OnlineASRError("在线 ASR 返回空结果")
        media_info: Dict[str, Any] = {
            "provider": cfg["provider"],
            "audio_bytes": audio_bytes,
            "probe_sec": float(probe_sec or 0.0),
            "converted": bool(converted),
            "chunk_count": len(chunks),
            "failed_chunks": failed_chunks,
            "trusted_ranges": _merge_ranges(trusted_ranges),
            "duration_source": duration_source,
        }
        return out, media_info
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def transcribe_online(audio_path: Path, *, model: Optional[str] = None) -> list[dict]:
    """上传音频 → 在线转写 → 统一 segments 格式 [{start, end, text}, ...]。

    既有签名与返回类型保持不变, 内部委托 :func:`transcribe_online_with_media`;
    ``dispatch.py`` / course 脚本零改动可用。

    Raises:
        OnlineASRNotConfigured / AudioInvalidError / ASREmptyError /
        ASRRefusalError / OnlineASRError
    """
    segments, _media = transcribe_online_with_media(audio_path, model=model)
    return segments
