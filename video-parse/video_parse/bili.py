"""B站只读封装 —— 优先复用 ``apps/_shared/bilibili_fetch.py`` 与 ``platform_detect.py``,
缺失时回退到包内 ``video_parse/_vendor/`` 后备副本。

**只读**:本模块只 *import* 老三套的模块,绝不修改它们的任何文件。
导入前会设置 ``sys.dont_write_bytecode = True``,避免在老三套目录里落下 ``.pyc``。

风控语义(来自 ``browser-bilibili-ingestion`` 规格):
  * HTTP 412 = 风控 → **不得**当成「无字幕」,更不得降级去下载 + ASR;
  * ``-101`` 且持有 cookie 仍报未登录 = 登录失效 → 需要人工刷新 cookie;
  * 只有「接口正常返回但字幕轨为空」才是真正的「无字幕」。
"""
from __future__ import annotations

import io
import contextlib
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import paths

# 只读 import 老三套:禁写字节码,避免在 apps/ 下落 .pyc
sys.dont_write_bytecode = True


class BiliError(RuntimeError):
    """B站侧失败。``code`` 是稳定错误码,``http_status`` 记录 HTTP 状态。"""

    def __init__(self, message: str, *, code: str = "BILI_API_FAILED",
                 http_status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def _load_shared():
    """惰性加载 ``bilibili_fetch`` / ``platform_detect``,吞掉 stdout 横幅。

    本机 ``apps/_shared/`` 存在时**照旧**走原逻辑(行为 0 变化);
    否则改用包内 ``video_parse._vendor`` 自包含后备,不往 ``sys.path``
    塞任何 ``agent-new`` 目录。``audio.py`` 的 DURL 兜底复用本入口。
    """
    apps = paths.apps_dir()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        if (apps / "_shared" / "bilibili_fetch.py").exists() and \
                (apps / "_shared" / "platform_detect.py").exists():
            if str(apps) not in sys.path:
                sys.path.insert(0, str(apps))
            from _shared import bilibili_fetch, platform_detect  # noqa: PLC0415
        else:
            from ._vendor import bilibili_fetch, platform_detect  # noqa: PLC0415
    return bilibili_fetch, platform_detect


def _load_bilibili_fetch():
    """供 ``audio.py`` 复用的统一 ``bilibili_fetch`` 加载入口。"""
    bf, _pd = _load_shared()
    return bf


# 明确不支持的平台 —— 命中即拦截,不下载、不调用任何付费接口
_UNSUPPORTED_HOSTS: tuple[tuple[str, str], ...] = (
    ("douyin.com", "抖音"),
    ("iesdouyin.com", "抖音"),
    ("youtube.com", "YouTube"),
    ("youtu.be", "YouTube"),
    ("xiaohongshu.com", "小红书"),
    ("xhslink.com", "小红书"),
    ("weibo.com", "微博"),
    ("weibo.cn", "微博"),
    ("kuaishou.com", "快手"),
    ("gifshow.com", "快手"),
    ("channels.weixin.qq.com", "微信视频号"),
    ("weixin.qq.com", "微信"),
)

_BILI_URL_RE = re.compile(r"bilibili\.com|b23\.tv", re.I)
#: 独立 BV token(避免在别的平台的 URL 里误命中)
_BV_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])BV[0-9A-Za-z]{8,}")


def detect_unsupported_platform(text: str) -> str | None:
    """返回不支持的平台中文名;是 B 站或看不出平台则返回 ``None``。"""
    if not text:
        return None
    low = text.lower()
    if _BILI_URL_RE.search(low) or _BV_TOKEN_RE.search(text):
        return None
    for host, name in _UNSUPPORTED_HOSTS:
        if host in low:
            return name
    return None


def _extract_first_url(text: str) -> str:
    """从分享文案里抓第一个 http(s) URL。"""
    m = re.search(r"https?://[^\s一-鿿，。、）】\"']+", text or "")
    return m.group(0).rstrip(".,;)】\"'") if m else ""


def parse_input(text: str) -> dict:
    """把任意用户输入解析成 ``{"kind": ..., ...}``。

    ``kind`` 取值:
      * ``"bili"``   —— B站视频(URL / BV 号 / b23 短链 / 分享文案)
      * ``"local"``  —— 本地音视频文件
      * ``"unsupported"`` —— 命中明确不支持的平台
      * ``"unknown"`` —— 认不出来
    """
    raw = (text or "").strip()
    if not raw:
        return {"kind": "unknown", "raw": raw}

    # 本地路径先判:不依赖网络,也不会被平台规则误伤
    if _looks_like_local_path(raw):
        return {"kind": "local", "raw": raw, "path": raw}

    unsupported = detect_unsupported_platform(raw)
    if unsupported:
        return {"kind": "unsupported", "raw": raw, "platform": unsupported}

    bf, pd = _load_shared()
    parsed = pd.parse_share_url(raw)
    if parsed.platform.value == "bilibili" and parsed.video_id:
        return {
            "kind": "bili",
            "raw": raw,
            "bvid": parsed.video_id,
            "url": _extract_first_url(raw) or f"https://www.bilibili.com/video/{parsed.video_id}/",
            "short_url": parsed.video_id == "",
        }

    # 兜底:文本里含独立的 BV token
    m = _BV_TOKEN_RE.search(raw)
    if m:
        bvid = m.group(0)
        return {
            "kind": "bili",
            "raw": raw,
            "bvid": bvid,
            "url": _extract_first_url(raw) or f"https://www.bilibili.com/video/{bvid}/",
            "short_url": False,
        }
    if "b23.tv" in raw.lower():
        return {"kind": "bili", "raw": raw, "bvid": "",
                "url": _extract_first_url(raw) or raw, "short_url": True}

    return {"kind": "unknown", "raw": raw}


def _looks_like_local_path(raw: str) -> bool:
    """是否像一个本地文件路径(而非 URL 或分享文案)。"""
    if raw.lower().startswith(("http://", "https://")):
        return False
    if raw.startswith("~"):
        return True
    if not ("/" in raw or "\\" in raw):
        return False
    # 含空格且像句子 → 更可能是分享文案
    if " " in raw and not raw.strip().startswith(("/", "~", ".")):
        return False
    return True


def extract_page_param(url: str) -> int | None:
    """从 URL 里取 ``?p=N``(分 P);没有则 ``None``。"""
    if not url:
        return None
    try:
        qs = parse_qs(urlparse(url).query)
    except Exception:
        return None
    vals = qs.get("p") or []
    if not vals:
        return None
    try:
        p = int(vals[0])
    except (TypeError, ValueError):
        return None
    return p if p >= 1 else None


@dataclass
class BiliVideo:
    """B站视频元数据 + 字幕轨。"""

    bvid: str
    aid: int | None = None
    cid: int | None = None
    title: str = ""
    owner: str = ""
    duration: int = 0
    page: int = 1
    pages: list[dict] = field(default_factory=list)
    url: str = ""
    subtitle_lang: str = ""
    segments: list[dict] = field(default_factory=list)
    subtitle_available: bool = False
    entitled: bool = True
    exclusive: bool = False
    cookie_used: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def canonical_id(self) -> str:
        return f"bili:{self.bvid}:cid{self.cid}"


def _read_cookie_header_readonly(bf) -> str:
    """只读读取 cookie header,不写仓库内 cookie 文件。"""
    header = (os.environ.get("BILIBILI_COOKIE_HEADER") or "").strip()
    if header:
        return header
    from .audio import cookie_file_path
    cf = cookie_file_path()
    if cf is None:
        return ""
    try:
        pairs: list[str] = []
        for line in cf.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7 and parts[5] and parts[6]:
                pairs.append(f"{parts[5]}={parts[6]}")
        return "; ".join(pairs)
    except Exception:
        return ""


def _classify_api_error(exc: Exception) -> tuple[str, int | None]:
    """把底层异常映射成 (error_code, http_status)。"""
    msg = str(exc)
    m = re.search(r"HTTP (\d{3})", msg)
    status = int(m.group(1)) if m else None
    if status == 412:
        return "BILI_RISK_CONTROL", status
    if status in (401, 403):
        return "AUTH_REQUIRED", status
    if status is not None and 500 <= status < 600:
        return "BILI_API_FAILED", status
    if status == 404:
        return "BILI_API_FAILED", status
    return "BILI_API_FAILED", status


def _fetch_view(bf, bvid: str, *, attempts: int = 2) -> dict:
    """取 view 元数据(网络类失败有限重试)。"""
    last: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            return bf.get_view_info(bvid)
        except Exception as e:  # noqa: BLE001
            last = e
            msg = str(e)
            # 明确的业务错误(视频不存在/已删除)不重试
            if "返回错误" in msg or "HTTP 4" in msg and "412" not in msg:
                break
            if i < attempts - 1:
                time.sleep(2.0)
    assert last is not None
    raise last


def _check_entitlement(bf, view: dict) -> tuple[bool, bool]:
    """检查充电/付费专属权益。返回 ``(exclusive, entitled)``。

    无权益时上层会返回 ``NO_ENTITLEMENT`` / 退出码 5,**绝不**自动购买。
    判定口径与 ``qualitative-station/tools/fetch_course_video.py`` 对齐:
    ``is_upower_exclusive`` / ``is_upower_play`` 标记为专属,再用
    ``/x/upower/charge/follow/info`` 的 ``remain_days > 0`` 判是否仍有权益。
    查询失败按**无权益**处理(不猜)。
    """
    raw = bf._http_json(  # noqa: SLF001 — 只读复用共享模块的内部 HTTP helper
        "https://api.bilibili.com/x/web-interface/view", params={"bvid": view.get("bvid")}
    )
    data = raw.get("data") or {}
    exclusive = bool(data.get("is_upower_exclusive") or data.get("is_upower_play"))
    if not exclusive:
        return False, True

    mid = str((data.get("owner") or {}).get("mid") or "")
    if not mid:
        return True, False
    try:
        payload = bf._http_json(  # noqa: SLF001
            "https://api.bilibili.com/x/upower/charge/follow/info",
            params={"up_mid": mid},
        )
        if payload.get("code") != 0:
            return True, False
        remain = int(((payload.get("data") or {}).get("remain_days")) or 0)
    except Exception:
        return True, False
    return True, remain > 0


def _subtitle_segments(body: list[dict]) -> list[dict]:
    """把 B站字幕 body 转成标准 segments。"""
    out: list[dict] = []
    for item in body or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("content") or "").strip()
        if not text:
            continue
        try:
            start = float(item.get("from") or 0.0)
            end = float(item.get("to") or 0.0)
        except (TypeError, ValueError):
            continue
        if end < start:
            end = start
        out.append({"start": start, "end": end, "text": text})
    return out


def fetch_video(text: str) -> BiliVideo:
    """抓 B站视频元数据与字幕。

    失败时抛 :class:`BiliError`(带稳定 ``code``)。
    """
    bf, _pd = _load_shared()
    parsed = parse_input(text)
    if parsed.get("kind") != "bili":
        raise BiliError(f"不是 B站输入: {text}", code="INVALID_INPUT")

    bvid = parsed.get("bvid") or ""
    url = parsed.get("url") or text

    # b23 短链 → 302 展开
    if not bvid:
        try:
            expanded = bf.expand_short_url(url)
        except Exception:
            expanded = url
        bvid = bf.parse_bv_id(expanded) or ""
        url = expanded

    if not bvid:
        raise BiliError(f"无法从输入提取 BV 号: {text}", code="INVALID_INPUT")

    # cookie 只读发现:仓库内 cookie 文件只读,不调用任何会写回它的工具;
    # yt-dlp 通过 work_dir 内的临时副本隔离 cookiejar.save() 回写(见 audio.py)
    cookie = _read_cookie_header_readonly(bf)
    video = BiliVideo(bvid=bvid, url=url or f"https://www.bilibili.com/video/{bvid}/")
    video.cookie_used = bool(cookie)
    if not cookie:
        video.warnings.append(
            "未找到 B站 cookie:以匿名身份访问。B站在机房/云 IP 上常返回 HTTP 412 风控,"
            "且不登录时 /x/player/v2 不下发字幕轨。"
        )

    # 元数据(网络类失败有限重试)
    try:
        view = _fetch_view(bf, bvid)
    except Exception as e:  # noqa: BLE001
        code, status = _classify_api_error(e)
        raise BiliError(f"B站元数据获取失败: {e}", code=code, http_status=status) from e

    video.aid = view.get("aid")
    video.cid = view.get("cid")
    video.title = view.get("title") or ""
    video.owner = view.get("owner") or ""
    video.duration = int(view.get("duration") or 0)
    video.url = f"https://www.bilibili.com/video/{bvid}/"

    # 充电/付费专属权益检查
    try:
        exclusive, entitled = _check_entitlement(bf, view)
    except Exception:
        exclusive, entitled = False, True
    video.exclusive = exclusive
    video.entitled = entitled
    if exclusive and not entitled:
        return video

    # 分 P 处理
    page = extract_page_param(parsed.get("raw") or url)
    pages = _fetch_pages(bf, bvid)
    video.pages = pages
    if pages:
        if page and 1 <= page <= len(pages):
            chosen = pages[page - 1]
            video.page = page
            video.cid = chosen.get("cid") or video.cid
            video.title = chosen.get("part") or video.title
            video.duration = int(chosen.get("duration") or video.duration)
        elif len(pages) > 1:
            video.warnings.append(
                f"该视频有 {len(pages)} 个分 P,默认取第 1 P;用 '?p=N' 指定其它分 P。"
            )

    if not video.cid:
        raise BiliError("B站视频缺少 cid,无法取字幕", code="BILI_API_FAILED")

    # 字幕轨
    try:
        tracks = bf.get_subtitle_tracks(bvid, video.cid, aid=video.aid)
    except Exception as e:  # noqa: BLE001
        code, status = _classify_api_error(e)
        raise BiliError(f"B站字幕轨获取失败: {e}", code=code, http_status=status) from e

    if not tracks:
        video.subtitle_available = False
        return video

    chosen = None
    for t in tracks:
        if str(t.get("lan") or "").lower().startswith("zh"):
            chosen = t
            break
    if chosen is None:
        chosen = tracks[0]
    video.subtitle_lang = chosen.get("lan_doc") or chosen.get("lan") or ""

    sub_url = chosen.get("subtitle_url") or ""
    if sub_url.startswith("//"):
        sub_url = "https:" + sub_url
    try:
        body = bf.fetch_subtitle_body(sub_url)
    except Exception as e:  # noqa: BLE001
        code, status = _classify_api_error(e)
        raise BiliError(f"B站字幕内容获取失败: {e}", code=code, http_status=status) from e

    video.segments = _subtitle_segments(body)
    video.subtitle_available = bool(video.segments)
    return video


def _fetch_pages(bf, bvid: str) -> list[dict]:
    """取分 P 列表;失败返回空列表(不影响单 P 流程)。"""
    try:
        raw = bf._http_json(  # noqa: SLF001
            "https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid}
        )
    except Exception:
        return []
    data = raw.get("data") or {}
    return list(data.get("pages") or [])
