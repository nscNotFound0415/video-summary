"""vlogdownloader.py - vlogdownloader.com API 视频直链下载器

代替 yt-dlp(2026-06-16 用户决策)。每次成功调 API 扣 0.1 元,目前余额 10 元。

设计目标:
- 纯 stdlib(urllib + json + hashlib + re),**不依赖 yt-dlp / ffmpeg / requests**
- API endpoint + token 硬编码(用户私用 endpoint,绑定的 10 元账户)
- 直链下载流式(视频 50-200MB,不能爆内存)
- 进度回调 progress_cb(percent, status) 必须工作
- 错误处理分四类:网络 / 解析 / 文件 / 权限,统一走 _err() 翻译为中文
- 本地文件输入直接走,不再调 API

2026-06-19 新增:
- `_fetch_web_title_douyin(url)`: 抖音/小红书 web 页兜底抓 title
  (vlogdownloader API 对部分平台不返回 title,导致文件名污染)
- `download()` 完成后把 local_path 写进 vlog_cache.json,
  便于本地文件输入时反查 original_url
- `lookup_url_by_local_path(local_path)`: 从本地路径反查原始 URL
"""
from __future__ import annotations
import sys
import io
# Windows PowerShell/cmd 默认 GBK 编码会因 emoji 抛 UnicodeEncodeError
# 强制把 stdout/stderr 包成 UTF-8(errors='replace' 兜底),用户视觉不变
# 必须幂等:dispatch.py 和 vlogdownloader.py 都会 import,二次包装会因
# 旧 TextIOWrapper GC 时关闭底层 buffer 而崩(ValueError: I/O operation on closed file)
def _force_utf8_stream(stream, label: str):
    if stream is None or not hasattr(stream, "buffer"):
        return stream
    try:
        if getattr(stream, "encoding", "").lower().replace("-", "") == "utf8":
            return stream
        buf = stream.buffer
        if buf is None or getattr(buf, "closed", True):
            return stream
        return io.TextIOWrapper(buf, encoding="utf-8", errors="replace")
    except Exception:
        return stream

if sys.platform == 'win32':
    sys.stdout = _force_utf8_stream(sys.stdout, "stdout")
    sys.stderr = _force_utf8_stream(sys.stderr, "stderr")

import json
import re
import time
import hashlib
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path
from typing import Callable, Optional


# ============== 常量 ==============

# vlogdownloader API endpoint (需要在 https://pv.vlogdownloader.com/ 申请自己的 token)
# 兜底:硬编码到代码里(用户私用 endpoint);可通过环境变量 VLOGDOWNLOADER_API_KEY 覆盖
# 每次成功调 API 扣 0.1 元
_DEFAULT_API_PATH = ""  # 留空, 通过环境变量 VLOGDOWNLOADER_API_KEY 提供
USER_AGENT = "parsevideo api/v1"
REFERER = "https://pv.vlogdownloader.com/"
API_TIMEOUT = 60          # 拿直链超时(秒)
DOWNLOAD_TIMEOUT = 300    # 下载直链超时(秒)
CHUNK_SIZE = 1024 * 256   # 256KB 分块
DOWNLOAD_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"


def _resolve_api_path() -> str:
    """从 CONFIG 拿用户配置的 API key 覆盖兜底 endpoint

    优先链:env VLOGDOWNLOADER_API_KEY(由 config.py 注入到
    CONFIG.downloads.vlogdownloader_api_key) → 硬编码兜底
    """
    try:
        from config import CONFIG
        key = getattr(getattr(CONFIG, "downloads", None), "vlogdownloader_api_key", "") or ""
        if key:
            return f"/interface/pVbE/{key}"
    except Exception:
        # dispatch.py 之外独立跑(没有 config.py)时,退回硬编码
        pass
    return _DEFAULT_API_PATH


# 进度回调签名:percent 0-100,status 是当前阶段描述
ProgressCB = Callable[[float, str], None]


# ============== URL 平台探测 ==============

# 平台识别 URL 模式(降级兜底,主识别靠 vlogdownloader 返回的 extractor 字段)
_URL_PLATFORM_PATTERNS: list[tuple[str, str]] = [
    (r"(?:bilibili\.com|b23\.tv)/", "bilibili"),
    (r"(?:douyin\.com|iesdouyin\.com|v\.douyin\.com)/", "douyin"),
    (r"(?:youtube\.com|youtu\.be)/", "youtube"),
    (r"(?:twitter\.com|x\.com)/", "twitter"),
    (r"(?:tiktok\.com)/", "tiktok"),
    (r"(?:vimeo\.com)/", "vimeo"),
    (r"(?:twitch\.tv)/", "twitch"),
    (r"(?:xiaohongshu\.com|xhslink\.com)/", "xiaohongshu"),
    (r"(?:weibo\.com)/", "weibo"),
    (r"(?:channels\.weixin\.qq\.com|mp\.weixin\.qq\.com)/", "wechat"),
]

# vlogdownloader extractor 字段 → 标准平台名
# 注意:vlogdownloader 返回的 extractor 可能带 "+oauth2" 后缀
_EXTRACTOR_TO_PLATFORM: dict[str, str] = {
    "Bilibili": "bilibili",
    "Douyin": "douyin",
    "Youtube": "youtube",
    "Twitter": "twitter",
    "TikTok": "tiktok",
    "Vimeo": "vimeo",
    "Twitch": "twitch",
    "Xiaohongshu": "xiaohongshu",
    "Weibo": "weibo",
    "Wechat": "wechat",
}


def _strip_extractor_suffix(extractor: str) -> str:
    """去掉 extractor 名字的 oauth2 / +xxx 后缀,匹配映射表"""
    if not extractor:
        return ""
    # "youtube+oauth2" → "youtube"
    return re.split(r"[+\-_]", extractor, 1)[0]


def detect_platform_from_url(url: str) -> str:
    """轻量 URL 平台探测(不依赖 yt-dlp,纯正则)

    Args:
        url: 视频 URL

    Returns:
        小写平台名,如 "bilibili" / "douyin" / "youtube"
        匹配不到返回 "generic"
        URL 为空返回 ""
    """
    if not isinstance(url, str) or not url.strip():
        return ""
    u = url.strip().lower()
    for pat, name in _URL_PLATFORM_PATTERNS:
        if re.search(pat, u, re.IGNORECASE):
            return name
    return "generic"


def _extractor_to_platform(extractor: str) -> str:
    """vlogdownloader data.extractor 字段 → 标准平台名

    处理 "youtube+oauth2" 这种带后缀的形式(取主干匹配映射表)
    """
    if not extractor:
        return "generic"
    base = _strip_extractor_suffix(extractor)
    return _EXTRACTOR_TO_PLATFORM.get(base, base.lower())


# ============== 字幕兼容 ==============

def get_subtitle_path(local_path: Path) -> Path | None:
    """兼容旧 yt_dlp_downloader 接口

    vlogdownloader 不提供字幕,永远返回 None。下游 ASR 模块会兜底。
    """
    return None


# ============== 文件名 / 扩展名 ==============

_FILENAME_FORBIDDEN_RE = re.compile(r'[\\/:*?"<>|]')
_KNOWN_VIDEO_EXTS = {"mp4", "m4a", "webm", "mkv", "mov", "flv", "avi", "ts",
                     "mp3", "aac", "flac", "ogg", "wav"}


def _sanitize(name: str) -> str:
    """去掉 Windows 文件名非法字符 \\ / : * ? " < > | 和首尾空白"""
    if not name:
        return ""
    cleaned = _FILENAME_FORBIDDEN_RE.sub("_", name).strip().strip(".")
    return cleaned or "untitled"


def _pick_best_format(formats: list[dict]) -> Optional[dict]:
    """从 formats 列表挑最佳视频流

    优先级:
    1. 跳过 storyboard(format_id 以 sb 开头,或 vcodec=none 且 acodec=none)
    2. 跳过纯音频(vcodec=none 且 acodec!=none)— 没有视频
    3. 优先 combined(音视频合一,vcodec!=none 且 acodec!=none)
    4. 否则挑 video-only 中 height 最大的
    """
    real: list[dict] = []
    for f in formats:
        if not isinstance(f, dict):
            continue
        fid = (f.get("format_id") or "").lower()
        vcodec = (f.get("vcodec") or "").lower()
        acodec = (f.get("acodec") or "").lower()
        # storyboard: format_id=sb0..sb3 / vcodec=none & acodec=none
        if fid.startswith("sb"):
            continue
        if vcodec == "none" and acodec == "none":
            continue
        # 纯音频
        if vcodec == "none":
            continue
        real.append(f)

    if not real:
        return None

    # 优先音视频合一(acodec 非 none)
    combined = [f for f in real if (f.get("acodec") or "").lower() not in ("none", "")]
    if combined:
        # 2026-07-02 改动: pipeline 只需要音频,挑 height 最小的 combined 流
        # (省带宽 + qwen_filetrans 服务端抽音更快)
        return min(combined, key=lambda f: ((f.get("height") or 9999), (f.get("tbr") or 9999)))

    # 兜底:video-only 中 height 最大(可能无音频,但 vlogdownloader 通常不返回这种)
    return max(real, key=lambda f: (f.get("height") or 0, f.get("tbr") or 0))


def _guess_ext(video_url: str, fmt_label: str) -> str:
    """从 video_url 路径后缀 / format 标签推断扩展名

    优先级:
    1. URL 路径后缀(.mp4 / .m4a 等)
    2. fallback: mp4(CDN 大多数给的是 mp4)
    """
    try:
        path = urllib.parse.urlparse(video_url).path.lower()
        m = re.search(r"\.([a-z0-9]{2,4})$", path)
        if m and m.group(1) in _KNOWN_VIDEO_EXTS:
            return m.group(1)
    except Exception:
        pass
    return "mp4"


def _extract_video_id(url: str, data: dict) -> str:
    """从 URL / API data 中尽量提取视频 ID,失败用 URL md5 前 8 位"""
    # B 站 BV 号(优先)
    m = re.search(r"(BV[A-Za-z0-9]+)", url)
    if m:
        return m.group(1)
    # B 站 av 号
    m = re.search(r"av(\d+)", url)
    if m:
        return f"av{m.group(1)}"
    # YouTube
    m = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})", url)
    if m:
        return m.group(1)
    # X / Twitter
    m = re.search(r"status/(\d+)", url)
    if m:
        return m.group(1)
    # 抖音分享链接 / 其他:用 URL md5 兜底,保证文件名唯一
    return hashlib.md5(url.encode("utf-8")).hexdigest()[:8]


def _extract_video_id_from_url(url: str) -> str:
    """从 URL 提取稳定的 video_id(用于本地缓存 key)

    与 _extract_video_id() 区别:不依赖 API data,纯 URL 解析,
    优先级:抖音短链 path > BV 号 > YouTube v= > URL md5 兜底

    抖音短链(11 字符)比 md5[:8] 更可读,BV 号本身就是稳定 ID。
    """
    # 抖音: 短链 path 部分(例: v.douyin.com/0cXojmg2lb4 → 0cXojmg2lb4)
    m = re.search(r"v\.douyin\.com/([A-Za-z0-9]+)", url)
    if m:
        return m.group(1)
    # B 站: BV 号
    m = re.search(r"(BV[a-zA-Z0-9]+)", url)
    if m:
        return m.group(1)
    # YouTube: v= 参数
    m = re.search(r"[?&]v=([a-zA-Z0-9_-]+)", url)
    if m:
        return m.group(1)
    # 兜底: 整个 URL md5 前 8 位
    return hashlib.md5(url.encode("utf-8")).hexdigest()[:8]


# ============== Web 抓 title 兜底(2026-06-19 新增) ==============

def _strip_html_tags(html: str) -> str:
    """粗略去 HTML 标签(纯 stdlib,正则足够应付抖音分享页的简单结构)"""
    # 去 script / style 块
    html = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
    # 去 HTML 注释
    html = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    # 去标签
    html = re.sub(r"<[^>]+>", " ", html)
    # 解码常见 HTML entity
    html = html.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    html = html.replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
    # 合并空白
    html = re.sub(r"\s+", " ", html).strip()
    return html


def _fetch_web_title_douyin(url: str) -> str:
    """从抖音分享页 HTML 的 <title> 抓视频标题(兜底,API 没 title 时用)

    抖音 v.douyin.com/<short_id> 重定向到 www.iesdouyin.com/share/video/<aweme_id>/,
    HTML <title> 形如 "<视频标题>-抖音<作者昵称>"

    Args:
        url: 抖音分享链接(短链 v.douyin.com/xxx 或长链)

    Returns:
        抓到的标题,失败(网络/反爬/重定向失败)返回空字符串
    """
    if not url:
        return ""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": DOWNLOAD_UA,  # 用浏览器 UA,避免被秒拦
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
        )
        # allow_redirects=True 是 urllib 默认行为,短链自动跳
        with urllib.request.urlopen(req, timeout=15) as resp:
            # 读前 64KB 足够,标题在 <head>
            raw = resp.read(65536)
        html = raw.decode("utf-8", errors="replace")
        # 抓 <title>...</title>
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
        if not m:
            return ""
        title = m.group(1).strip()
        # 抖音 title 格式: "<视频标题>-抖音<作者昵称>" 或 "<视频标题> - 抖音"
        # 拆 - 取第一段(去掉作者)
        title = re.split(r"\s*[-—_]\s*抖音", title, maxsplit=1)[0].strip()
        title = title.strip(" -—_")
        # 过滤太短或太长的(异常情况)
        if not title or len(title) < 2 or len(title) > 100:
            return ""
        return title
    except Exception:
        # 任何网络/解析异常,静默返回空
        return ""


def _fetch_web_title_xiaohongshu(url: str) -> str:
    """从小红书分享页抓 title(兜底)"""
    if not url:
        return ""
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": DOWNLOAD_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read(65536)
        html = raw.decode("utf-8", errors="replace")
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
        if not m:
            return ""
        title = m.group(1).strip()
        # 小红书 title 格式: "<笔记标题> - <作者> - 小红书"
        title = re.split(r"\s*[-—_]\s*小红书", title, maxsplit=1)[0].strip()
        title = re.split(r"\s*[-—_]\s*\S{1,20}\s*$", title, maxsplit=1)[0].strip()
        if not title or len(title) < 2 or len(title) > 100:
            return ""
        return title
    except Exception:
        return ""


def fetch_web_title(url: str, platform: str) -> str:
    """按平台分发 web 抓 title(API 没拿到 title 时的兜底)

    Args:
        url: 视频 URL
        platform: 平台名("douyin" / "xiaohongshu" / 其他)

    Returns:
        抓到的 title,失败/不支持返回空字符串
    """
    p = (platform or "").lower()
    if p == "douyin":
        return _fetch_web_title_douyin(url)
    if p == "xiaohongshu":
        return _fetch_web_title_xiaohongshu(url)
    return ""


def lookup_url_by_local_path(local_path: str) -> str:
    """从本地视频文件路径反查原始 URL

    用于本地文件输入场景:dispatch.py _build_fetch_result 中,
    当输入是 .mp4/.mkv 等本地文件时,从 vlog_cache.json 里查
    之前 download() 写进去的 local_path → url 映射。

    Args:
        local_path: 绝对或相对路径

    Returns:
        原始 URL,找不到返回空字符串
    """
    if not local_path:
        return ""
    try:
        target = str(Path(local_path).resolve()).lower()
    except (OSError, ValueError):
        target = str(local_path).lower()
    cache = _load_cache()
    for entry in cache.values():
        if not isinstance(entry, dict):
            continue
        lp = entry.get("local_path") or (entry.get("data") or {}).get("local_path")
        if not lp:
            continue
        try:
            lp_norm = str(Path(lp).resolve()).lower()
        except (OSError, ValueError):
            lp_norm = str(lp).lower()
        if lp_norm == target:
            return entry.get("url") or ""
    return ""


def _find_cached_video(output_dir: Path, video_id: str) -> Optional[Path]:
    """查本地缓存: 避免重复下载 + 避免 vlogdownloader 扣费

    文件命名约定: output_dir/<uploader>/<title>_<video_id>.<ext>
    用 rglob 查是因为目录深度不定(可能是 Douyin/、bilibili/ 等)

    Args:
        output_dir: 视频下载根目录
        video_id: 来自 _extract_video_id_from_url(url)

    Returns:
        命中且 > 100KB 的视频文件路径;否则 None
    """
    if not video_id:
        return None
    for ext in ("mp4", "mkv", "webm", "mov", "flv", "ts"):
        for f in output_dir.rglob(f"*_{video_id}.{ext}"):
            # >100KB 才是真视频(< 100KB 多半是占位 / 错误页)
            if f.exists() and f.stat().st_size > 100_000:
                return f
    return None


# ============== 错误辅助 ==============

# 常见错误关键词 → 友好中文提示
_ERROR_TRANSLATIONS: list[tuple[str, str]] = [
    (r"HTTP\s*401", "API token 失效或被撤销,联系 vlogdownloader 客服"),
    (r"HTTP\s*403", "API 余额不足或访问被拒(检查账户余额)"),
    (r"HTTP\s*404", "API endpoint 不存在,可能已迁移"),
    (r"HTTP\s*429", "API 调用频率过高,稍后重试"),
    (r"HTTP\s*5\d\d", "vlogdownloader 服务端错误,稍后重试"),
    (r"timed?\s*out", "网络超时,检查代理/firewall"),
    (r"Name or service not known", "DNS 解析失败,检查网络"),
    (r"Connection refused", "无法连接 vlogdownloader.com,检查网络"),
    (r"SSL|certificate", "SSL 证书错误,可能是代理拦截"),
]


def _translate(detail: str) -> str:
    """把英文错误关键词翻译成中文友好提示"""
    for pat, friendly in _ERROR_TRANSLATIONS:
        if re.search(pat, detail, re.IGNORECASE):
            return friendly
    return detail


def _err(detail: str, platform: str = "", *, raw_data: Optional[dict] = None) -> dict:
    """fetch_url 错误返回(契约稳定)"""
    return {
        "status": "error",
        "platform": platform,
        "title": "",
        "video_url": "",
        "format": "",
        "extractor": "",
        "raw_data": raw_data or {},
        "detail": _translate(detail),
    }


def _download_err(detail: str, platform: str = "") -> dict:
    """download 错误返回(对齐旧 yt_dlp_downloader 契约)"""
    return {
        "status": "error",
        "detail": _translate(detail),
        "platform": platform,
        "local_path": None,
        "title": "",
        "uploader": "",
        "duration": 0,
        "ext": "",
        "video_id": "",
    }


# ============== URL 缓存(避免重复扣 vlogdownloader 0.1 元/次) ==============

# 缓存有效期(小时):超过即视为 miss,重新调 API
# 直链有过期 deadline,缓存 24h 偏保守,实际可能 6-12h 失效
# 但对只验直链的 fetch_url(--fetch)来说,用户也未必立刻下载,24h 平衡选择
CACHE_TTL_HOURS = 24

# 缓存条目上限:超过按 cached_at 升序淘汰最老的
# 单条约 5-20KB,200 条约 1-4MB,可控
CACHE_MAX_ENTRIES = 200

# 缓存文件名(在 CONFIG.state_dir 下,已 gitignore)
CACHE_FILENAME = "vlog_cache.json"


def _cache_path() -> Path:
    """缓存文件路径: state/vlog_cache.json(在 CONFIG.state_dir 下,gitignored)

    独立跑脚本(via `python vlogdownloader.py`)时若 config.py 不可用,
    兜底到脚本所在 workspace 根目录的 state/ 下(与 dispatch.py 一致)
    """
    try:
        from config import CONFIG
        base = Path(CONFIG.state_dir)
    except Exception:
        # 兜底:独立跑时用 APP_ROOT/state
        base = Path(__file__).resolve().parent.parent / "state"
    p = base / CACHE_FILENAME
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _cache_key(url: str) -> str:
    """URL → 稳定 hash key

    用 sha256[:16] 而不是 URL 原文:
    - 避免 URL 特殊字符 / 长度让 key 难以管理
    - 同 URL 不同空白(空格 / tab)返同 key(去 strip 兜底)
    """
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:16]


def _load_cache() -> dict:
    """读缓存文件,文件不存在 / 损坏返空 dict(降级,不抛异常)

    这里 try/except 覆盖:
    - json.JSONDecodeError: 文件半写损坏(突然断电)
    - OSError: 权限 / 磁盘错误
    """
    p = _cache_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # 损坏的 cache 视为空,下次 _set_cached 会覆盖
        return {}


def _save_cache(cache: dict) -> None:
    """写缓存文件(原子写:先 tmp 再 rename,避免半写损坏)"""
    p = _cache_path()
    tmp = p.with_suffix(p.suffix + ".tmp")
    try:
        tmp.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(p)  # 原子 rename,Windows 上 replace 覆盖已存在
    except OSError:
        # 写失败不影响主流程(降级):下次调 API 仍然成功
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _get_url_deadline(video_url: str) -> float | None:
    """从 CDN 直链里解析 deadline=xxx(unix 秒),无 deadline 字段返回 None。

    适用平台:
    - B 站 upos: deadline=1783298291 (12h 过期, 过期后 aliyun 拿不到 200 → FAILED)
    - 其他平台暂未发现带 deadline 字段
    """
    import re
    if not isinstance(video_url, str) or "deadline=" not in video_url:
        return None
    m = re.search(r"[?&]deadline=(\d+)", video_url)
    if not m:
        return None
    try:
        return float(m.group(1))
    except (ValueError, IndexError):
        return None


def _get_cached(url: str) -> dict | None:
    """查缓存: 命中且未过期返回 cached dict,否则 None

    v1.1.3 改动: 不只看 cached_at TTL, 还看 video_url 自带的 deadline 字段。
    若 video_url 自带 deadline 已过 (如 B 站 12h 过期), 即便 cached_at 在 24h 内也视为 miss。
    这是 v1.1.1 误判的核心补丁: 防止 cache 里复用一个签名过期的 CDN 直链,
    导致 aliyun 服务端 GET 拿不到 200, 返回 CONTENT_LENGTH_CHECK_FAILED。

    返回的是 cached data 的引用(避免 copy 浪费),
    上层若要修改应先 dict(cached) 复制
    """
    cache = _load_cache()
    key = _cache_key(url)
    entry = cache.get(key)
    if not entry:
        return None
    # 1) TTL 过期判定 (原有)
    cached_at = entry.get("cached_at", 0)
    if time.time() - cached_at > CACHE_TTL_HOURS * 3600:
        return None
    # 2) video_url 自带 deadline 过期判定 (v1.1.3 新增)
    data = entry.get("data")
    if isinstance(data, dict):
        video_url = data.get("video_url", "")
        deadline = _get_url_deadline(video_url)
        if deadline is not None and time.time() > deadline:
            # CDN 直链签名已过期, 强制重新调 API
            return None
    return data if isinstance(data, dict) else None


def _set_cached(url: str, data: dict) -> None:
    """写缓存(只在 status=ok 时调用,避免缓存错误响应)

    容量控制:超过 CACHE_MAX_entries 时按 cached_at 升序淘汰最老的
    """
    # 防御性检查:调用方已保证 status=ok,但多层兜底
    if not isinstance(data, dict) or data.get("status") != "ok":
        return
    cache = _load_cache()
    key = _cache_key(url)
    cache[key] = {
        "url": url,
        "cached_at": time.time(),
        "data": data,
    }
    # 容量控制:超上限淘汰最老(按 cached_at 升序)
    if len(cache) > CACHE_MAX_ENTRIES:
        sorted_items = sorted(
            cache.items(),
            key=lambda x: x[1].get("cached_at", 0),
        )
        # 删到只剩 CACHE_MAX_ENTRIES
        excess = len(cache) - CACHE_MAX_ENTRIES
        for k, _ in sorted_items[:excess]:
            del cache[k]
    _save_cache(cache)


def clear_vlog_cache() -> int:
    """清理过期缓存条目,返回清理条数

    供 CLI `python vlogdownloader.py --clear-cache` 和测试使用
    """
    cache = _load_cache()
    cutoff = time.time() - CACHE_TTL_HOURS * 3600
    to_delete = [k for k, v in cache.items() if v.get("cached_at", 0) < cutoff]
    for k in to_delete:
        del cache[k]
    if to_delete:
        _save_cache(cache)
    return len(to_delete)


# ============== 核心 API: 拿直链 ==============
# 2026-07-03 写死: fetch_url 是 v1.1 pipeline 的 step 1
# 与 v1.0 download() 完全不同的设计: 只拿公网 URL, 不下文件
FETCH_URL_VERSION = "v1.1"  # 与 pipeline_version.PIPELINE_VERSION 保持一致


def fetch_url(url: str) -> dict:
    """调 vlogdownloader API 拿视频直链(只验不下载,带 24h URL 缓存)

    缓存策略(避免重复扣 vlogdownloader 0.1 元/次):
    - 同一 URL 在 24h 内第二次调 → 直接从 state/vlog_cache.json 命中返回
    - 命中时返回 dict 多个 "_from_cache": True 字段(方便调试,下游可忽略)
    - 只有 status=ok 的响应才写缓存(避免缓存错误响应)
    - 缓存超过 200 条按 LRU 淘汰最老

    Args:
        url: 视频 URL(B 站 / 抖音 / YouTube / X 等)

    Returns:
        {
            "status": "ok" | "error",
            "platform": "bilibili" | "douyin" | "youtube" | ...,
            "title": str,                # 可能为空字符串(抖音常为 null)
            "video_url": str,            # 直链,有过期 deadline,需立刻用
            "format": str,               # 如 "标清 720P" / "normal_540_0"
            "extractor": str,            # vlogdownloader 返回的原始 extractor 名
            "raw_data": dict,            # 完整 data 字段,debug 用
            "detail": str,               # 错误时填,中文友好提示
            "_from_cache": bool,         # 命中缓存时为 True(可选,下游可忽略)
            "_fetch_url_version": str,   # 2026-07-03 写死: v1.1, 等于 FETCH_URL_VERSION
        }
    """
    if not isinstance(url, str) or not url.strip():
        return _err("URL 为空")

    url = url.strip()
    platform = detect_platform_from_url(url)

    # 1) 先查缓存(命中且未过期 → 直接返回,节省 0.1 元)
    cached = _get_cached(url)
    if cached:
        # 返回前打 _from_cache 标记(浅 copy,避免污染 cache 内数据)
        out = dict(cached)
        out["_from_cache"] = True
        print(f"[vlog] 命中缓存: {url[:60]}{'...' if len(url) > 60 else ''}")
        return out

    # 2) 缓存 miss → 调 vlogdownloader API
    print(f"[vlog] 调 API: {url[:60]}{'...' if len(url) > 60 else ''}")

    api_url = f"https://pv.vlogdownloader.com{_resolve_api_path()}?url={urllib.parse.quote(url, safe='')}"
    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": REFERER,
            "X-Requested-With": "XMLHttpRequest",
        },
    )

    # 1. 网络请求
    try:
        with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
            raw_bytes = resp.read()
    except urllib.error.HTTPError as e:
        return _err(f"vlogdownloader API HTTP {e.code} ({e.reason})", platform)
    except urllib.error.URLError as e:
        return _err(f"无法连接 vlogdownloader API: {e.reason}", platform)
    except TimeoutError:
        return _err(f"vlogdownloader API 请求超时({API_TIMEOUT}s)", platform)
    except Exception as e:  # noqa: BLE001 — 兜底所有意外
        return _err(f"网络错误 ({type(e).__name__}): {e}", platform)

    # 2. JSON 解析
    try:
        raw_text = raw_bytes.decode("utf-8", errors="replace")
        api_resp = json.loads(raw_text)
    except json.JSONDecodeError as e:
        return _err(f"API 返回非 JSON: {e}", platform)

    if not isinstance(api_resp, dict):
        return _err(f"API 响应格式异常(非 dict): {type(api_resp).__name__}", platform)

    # 3. 业务状态码
    code = api_resp.get("code")
    if code != 0:
        msg = (api_resp.get("msg") or "未知错误").strip() or "未知错误"
        return _err(f"vlogdownloader API 拒绝(code={code}): {msg}", platform,
                    raw_data=api_resp.get("data") or {})

    data = api_resp.get("data")
    if not isinstance(data, dict):
        return _err("API 响应 data 字段为空或非 dict", platform,
                    raw_data={"_raw": str(data)[:200]})

    # 4. 解析数据
    extractor = (data.get("extractor") or "").strip()
    platform = _extractor_to_platform(extractor) or platform  # 用 extractor 覆盖
    title = (data.get("title") or "").strip()

    # 5. 决定 video_url
    #    优先级:
    #    a) data.url(直接给出) — vlogdownloader 某些版本会给 YouTube 最高清直链
    #    b) data.formats 智能挑选:
    #       - 跳过 storyboard / 纯音频
    #       - 优先音视频合一
    #       - 否则选 height 最大的 video-only
    #    B 站 / 抖音通常 formats 只有 1-2 条,formats[0] 即可;
    #    YouTube formats 有 30+,含 storyboard 缩略图条,要过滤
    video_url = ""
    fmt_label = ""
    formats = data.get("formats") or []

    # 先确定 video_url
    direct_url = data.get("url")
    if isinstance(direct_url, str) and direct_url.strip():
        video_url = direct_url.strip()
    elif isinstance(formats, list) and formats:
        picked = _pick_best_format(formats)
        if picked:
            video_url = (picked.get("url") or "").strip()
        elif isinstance(formats[0], dict):
            # 兜底:formats 全是 storyboard/音频这种边缘情况
            video_url = (formats[0].get("url") or "").strip()

    # fmt_label 单独算:从 formats 里找与 video_url 同 URL 的项,否则用 _pick_best_format
    # 这样无论 video_url 来自 data.url 还是 formats,label 都不会指向 storyboard
    if isinstance(formats, list) and formats:
        # 优先匹配同 URL
        for f in formats:
            if isinstance(f, dict) and (f.get("url") or "").strip() == video_url:
                fmt_label = (f.get("format") or "").strip()
                if fmt_label:
                    break
        # 兜底:_pick_best_format(可能给出空 label,fallback 到 formats[0])
        if not fmt_label:
            picked = _pick_best_format(formats)
            if picked:
                fmt_label = (picked.get("format") or "").strip()
        if not fmt_label and isinstance(formats[0], dict):
            fmt_label = (formats[0].get("format") or "").strip()

    if not video_url:
        return _err("API 响应无 video_url(可能平台不支持或链接已失效)", platform,
                    raw_data=data)

    result = {
        "status": "ok",
        "platform": platform,
        "title": title,
        "video_url": video_url,
        "format": fmt_label,
        "extractor": extractor,
        "raw_data": data,
        "detail": "",
    }
    # 2026-07-03 写死: 给成功响应也带上版本号, dispatch.py 端可见
    result["_fetch_url_version"] = FETCH_URL_VERSION
    # 3) 写缓存(只缓存成功响应;_set_cached 内部已校验 status=ok)
    _set_cached(url, result)
    return result


# ============== 流式下载 ==============

def _download_file(video_url: str, local_path: Path, *,
                   progress_cb: Optional[ProgressCB] = None,
                   chunk_size: int = CHUNK_SIZE) -> None:
    """流式下载 video_url 到 local_path(视频 50-200MB,不能爆内存)

    B 站 upos CDN 限流绕开 (2026-06-18 fix):
      - 单连接 + 未鉴权 UA 会在 ~20MB 处被主动掐流
      - 解决:从 chrome_cookies.py 注入登录态 Cookie + Referer
      - 让 CDN 信任为登录用户,放完整带宽
      - 任意异常 → fallback 到无 cookies 模式(原行为)

    Raises:
        urllib.error.HTTPError / URLError / TimeoutError / PermissionError / OSError
    """
    headers = {"User-Agent": DOWNLOAD_UA}

    # B 站 / B 站 CDN 直链 → 注入登录态 Cookie + Referer
    if "bilibili.com" in video_url or "bilivideo.com" in video_url:
        try:
            from chrome_cookies import get_bilibili_cookie_header
            cookie_header = get_bilibili_cookie_header()
            if cookie_header:
                headers["Cookie"] = cookie_header
                headers["Referer"] = "https://www.bilibili.com/"
        except Exception:
            pass  # graceful fallback,保持原"无 cookies"行为

    req = urllib.request.Request(video_url, headers=headers)
    with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp:
        # Content-Length 可能没有(dynamic chunked),尽力推断
        total = 0
        try:
            total = int(resp.headers.get("Content-Length", "0") or 0)
        except (ValueError, TypeError):
            total = 0

        downloaded = 0
        last_pct = -1.0
        with open(local_path, "wb") as f:
            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if progress_cb and total > 0:
                    pct = min(100.0, max(0.0, downloaded / total * 100.0))
                    # 减少回调频度(每 0.5% 才报一次,避免日志刷屏)
                    if pct - last_pct >= 0.5 or pct >= 100.0:
                        progress_cb(
                            pct,
                            f"下载中 {downloaded // 1024} / {total // 1024} KB"
                        )
                        last_pct = pct


# ============== 完整下载流程 ==============

def download(url: str, output_dir: Path, *,
             progress_cb: Optional[ProgressCB] = None) -> dict:
    """完整流程: 调 API 拿直链 → urllib 流式下载到本地

    2026-06-17 优化: API 调用前先查本地缓存,命中直接返回 ok_cached
    (避免每次重复扣 vlogdownloader 0.1 元)

    Args:
        url: 视频 URL
        output_dir: 下载根目录(自动创建 <output_dir>/<uploader>/ 子目录)
        progress_cb: 可选进度回调,签名 (percent: float, status: str)

    Returns:
        {
            "status": "ok" | "ok_cached" | "error",
                # "ok_cached" = 命中本地缓存,未调 API(节省 0.1 元)
            "local_path": Path | None,
            "title": str,
            "uploader": str,             # 抖音用 extractor 名,vlogdownloader 不返回 up 主
            "duration": int,             # 0(vlogdownloader 不返回)
            "platform": str,
            "ext": str,                  # 从 video_url 后缀提取
            "video_id": str,
            "detail": str,               # 错误时填
        }
    """
    if not isinstance(url, str) or not url.strip():
        return _download_err("URL 为空")
    url = url.strip()
    output_dir = Path(output_dir).resolve()
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except (PermissionError, OSError) as e:
        return _download_err(f"无法创建下载目录 {output_dir}: {e}")

    platform = detect_platform_from_url(url)

    # === 缓存检测: 命中直接返回,避免调 vlogdownloader API(每次扣 0.1 元) ===
    video_id = _extract_video_id_from_url(url)
    cached = _find_cached_video(output_dir, video_id)
    if not cached:
        # 兜底: 旧版代码用 URL md5[:8] 作为 video_id(2026-06-17 之前的下载)
        # 新版用抖音短链 path / BV 号,旧文件可能仍存在,用 md5 也查一次
        legacy_id = hashlib.md5(url.encode("utf-8")).hexdigest()[:8]
        if legacy_id != video_id:
            cached = _find_cached_video(output_dir, legacy_id)
            if cached:
                video_id = legacy_id  # 保持 video_id 与文件名一致
    if cached:
        if progress_cb:
            progress_cb(100.0, f"命中本地缓存: {cached.name}")
        # 从文件路径反推 title / uploader / platform / ext
        # 文件命名约定: {safe_title}_{video_id}.{ext}
        # uploader 是父目录名(原代码用 extractor,本地缓存时取目录名)
        stem = cached.stem
        suffix = "_" + video_id
        if stem.endswith(suffix):
            recovered_title = stem[: -len(suffix)]
        else:
            recovered_title = stem
        uploader = cached.parent.name
        ext = cached.suffix.lstrip(".")
        return {
            "status": "ok_cached",
            "local_path": cached,
            "title": recovered_title or "untitled",
            "uploader": uploader,
            "duration": 0,            # 缓存命中无新元数据
            "platform": uploader.lower() if uploader else platform,
            "ext": ext,
            "video_id": video_id,
            "detail": "命中本地缓存,未调 vlogdownloader API(节省 0.1 元)",
        }

    # 缓存未命中: 2026-06-19 优化 — 先调 web 抓 title 作为候选之一(用于 select_title)
    # 仅在 API 后续返回的 title 为空时启用(避免重复请求)
    pre_title_web = ""  # 延迟到 fetch_url 后判断是否为空再决定是否用

    # Step 1: 拿直链
    if progress_cb:
        progress_cb(0.0, "调用 vlogdownloader API 拿直链(扣 0.1 元)")

    fetch_result = fetch_url(url)
    if fetch_result["status"] != "ok":
        # fetch_result 的 platform 可能比 detect_platform 更准(extractor 覆盖)
        return _download_err(fetch_result.get("detail", "API 调用失败"),
                             fetch_result.get("platform") or platform)

    data = fetch_result["raw_data"]
    video_url = fetch_result["video_url"]
    title = fetch_result["title"]
    extractor = fetch_result["extractor"]
    fmt_label = fetch_result["format"]
    platform = fetch_result["platform"] or platform  # 用 API 返回的覆盖

    # 2026-06-19: API title 为空时,尝试 web 抓 title(主要解决抖音 vlog API 不返 title 问题)
    if not title and platform in ("douyin", "xiaohongshu"):
        web_title = fetch_web_title(url, platform)
        if web_title:
            title = web_title
            if progress_cb:
                progress_cb(0.0, f"web 抓 title 成功: {title[:30]}")

    # Step 2: 文件后缀 / uploader / video_id
    ext = _guess_ext(video_url, fmt_label)
    uploader = extractor or platform or "unknown"  # 抖音用 extractor 名(Douyin)
    # 统一使用 _extract_video_id_from_url(url),与上面缓存检测 ID 一致
    # (避免同 URL 因为 data 不同导致 ID 不一致,文件无法被缓存命中)
    video_id = _extract_video_id_from_url(url)

    # Step 3: 构造目标路径
    safe_uploader = _sanitize(uploader)
    safe_title = _sanitize(title or "untitled")[:100]
    target_dir = output_dir / safe_uploader
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except (PermissionError, OSError) as e:
        return _download_err(f"无法创建上传者目录 {target_dir}: {e}", platform)

    local_path = target_dir / f"{safe_title}_{video_id}.{ext}"
    # 极端情况:文件已存在,加数字后缀避免覆盖
    if local_path.exists():
        stem = local_path.stem
        for n in range(1, 1000):
            candidate = target_dir / f"{stem}_{n}.{ext}"
            if not candidate.exists():
                local_path = candidate
                break

    # Step 4: 流式下载
    if progress_cb:
        progress_cb(0.0, f"开始下载 {ext} 文件")

    try:
        _download_file(video_url, local_path, progress_cb=progress_cb)
    except urllib.error.HTTPError as e:
        # 清理半成品文件,避免污染
        try:
            if local_path.exists():
                local_path.unlink()
        except OSError:
            pass
        return _download_err(
            f"直链下载失败 HTTP {e.code} ({e.reason}) — 链接可能已过期,请重试",
            platform)
    except urllib.error.URLError as e:
        try:
            if local_path.exists():
                local_path.unlink()
        except OSError:
            pass
        return _download_err(f"直链下载网络错误: {e.reason}", platform)
    except TimeoutError:
        try:
            if local_path.exists():
                local_path.unlink()
        except OSError:
            pass
        return _download_err(f"直链下载超时({DOWNLOAD_TIMEOUT}s)", platform)
    except PermissionError as e:
        try:
            if local_path.exists():
                local_path.unlink()
        except OSError:
            pass
        return _download_err(f"文件写入权限被拒绝: {e}", platform)
    except OSError as e:
        try:
            if local_path.exists():
                local_path.unlink()
        except OSError:
            pass
        return _download_err(f"磁盘 IO 错误: {e}", platform)
    except Exception as e:  # noqa: BLE001
        try:
            if local_path.exists():
                local_path.unlink()
        except OSError:
            pass
        return _download_err(f"下载未知错误 ({type(e).__name__}): {e}", platform)

    if progress_cb:
        progress_cb(100.0, f"下载完成: {local_path.name}")

    # 2026-06-19: 把 local_path 写进 vlog_cache.json,便于本地文件输入时反查 original_url
    # 覆盖之前 fetch_url 缓存的 entry,把 local_path 加进去
    try:
        cache_entry = _get_cached(url)
        if cache_entry:
            cache_entry["local_path"] = str(local_path)
            cache_entry["title"] = title  # 同步更新(可能 web 抓后变化)
            _save_cache(_load_cache())  # 直接重写整个 cache
    except Exception:
        pass  # 反查索引失败不影响下载主流程

    return {
        "status": "ok",
        "local_path": local_path,
        "title": title,
        "uploader": uploader,
        "duration": 0,            # vlogdownloader 不返回
        "platform": platform,
        "ext": ext,
        "video_id": video_id,
        "detail": "",
    }


# ============== CLI ==============

if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--clear-cache":
        n = clear_vlog_cache()
        cache_file = _cache_path()
        print(f"已清理 {n} 条过期缓存 ({cache_file})")
        sys.exit(0)

    if len(sys.argv) < 2:
        print("用法: python vlogdownloader.py <URL> [output_dir]")
        print("  默认 output_dir = CONFIG.downloads.dir")
        print("  仅传 fetch_url 验直链,不下载: python vlogdownloader.py <URL> --fetch")
        print("  清理过期缓存: python vlogdownloader.py --clear-cache")
        sys.exit(1)

    url = sys.argv[1]
    if "--fetch" in sys.argv:
        # 仅验 API(测试用,不下载整个视频)
        result = fetch_url(url)
        printable = {k: (str(v) if isinstance(v, Path) else v) for k, v in result.items()}
        print(json.dumps(printable, ensure_ascii=False, indent=2))
        sys.exit(0 if result["status"] == "ok" else 1)

    # 完整下载
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from config import CONFIG
        out_dir = CONFIG.downloads.dir
    except Exception:
        out_dir = Path("./downloads").resolve()
        out_dir.mkdir(parents=True, exist_ok=True)

    out = Path(sys.argv[2]) if len(sys.argv) > 2 else out_dir
    result = download(url, out)
    printable = {k: (str(v) if isinstance(v, Path) else v) for k, v in result.items()}
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    sys.exit(0 if result["status"] == "ok" else 1)