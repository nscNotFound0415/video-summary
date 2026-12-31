"""
平台识别:把用户发来的分享链接路由到 B 站或抖音 fetcher。
"""
import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class Platform(str, Enum):
    BILIBILI = "bilibili"
    DOUYIN = "douyin"
    UNKNOWN = "unknown"


@dataclass
class ParsedURL:
    platform: Platform
    video_id: str
    original_url: str
    raw_share_text: str = ""


# 匹配模式
_BV_RE = re.compile(r"BV([A-Za-z0-9]+)")
_AV_RE = re.compile(r"av(\d+)")
# 抖音 aweme_id 形如 19 位数字,可能含字母;从短链跳转后的长链里取 /video/{id}
_DY_VIDEO_RE = re.compile(r"/video/(\d+)")
_DY_MODAL_RE = re.compile(r"/modal_id=(\d+)")


def is_bilibili(url: str) -> bool:
    """粗判:URL 里出现 bilibili.com / b23.tv 就视为 B 站。"""
    if not url:
        return False
    u = url.lower()
    return ("bilibili.com" in u) or ("b23.tv" in u)


def is_douyin(url: str) -> bool:
    """粗判:URL 里出现 douyin.com / iesdouyin.com 就视为抖音。"""
    if not url:
        return False
    u = url.lower()
    return ("douyin.com" in u) or ("iesdouyin.com" in u)


def extract_bv_id(url: str) -> Optional[str]:
    m = _BV_RE.search(url)
    return m.group(1) if m else None


def extract_aweme_id(url: str) -> Optional[str]:
    """从长链里提 aweme_id;短链需先跳转。"""
    m = _DY_VIDEO_RE.search(url)
    if m:
        return m.group(1)
    m = _DY_MODAL_RE.search(url)
    if m:
        return m.group(1)
    return None


def parse_share_url(share_text: str) -> ParsedURL:
    """
    入参:用户粘贴的原始文本(可能含中文前缀如"3.99 复制打开抖音"、BV 号、空格、换行)
    出参:ParsedURL(platform, video_id, original_url)

    支持的格式示例:
      - https://www.bilibili.com/video/BV15qQwB4EZ9/
      - https://www.bilibili.com/video/av170001
      - https://b23.tv/xxxxx  (短链)
      - 7.21 复制打开抖音,看看 https://v.douyin.com/abc/ 复制链接
      - https://www.iesdouyin.com/share/video/7123456789012345677/
      - https://www.douyin.com/video/7123456789012345677
    """
    text = (share_text or "").strip()
    if not text:
        return ParsedURL(Platform.UNKNOWN, "", "", share_text)

    # B 站(优先 URL 模式)
    if is_bilibili(text):
        bv = extract_bv_id(text)
        if bv:
            return ParsedURL(Platform.BILIBILI, f"BV{bv}", text, share_text)
        av = _AV_RE.search(text)
        if av:
            return ParsedURL(Platform.BILIBILI, f"av{av.group(1)}", text, share_text)
        # 短链未跳转,留 original_url,调用方自行 fetch
        return ParsedURL(Platform.BILIBILI, "", text, share_text)

    # 抖音(短链 / 长链 / 纯 id 都不强求,优先 URL 模式)
    if is_douyin(text):
        aweme = extract_aweme_id(text)
        if aweme:
            return ParsedURL(Platform.DOUYIN, aweme, text, share_text)
        return ParsedURL(Platform.DOUYIN, "", text, share_text)

    # 兜底:用通用 pattern
    bv = _BV_RE.search(text)
    if bv:
        return ParsedURL(Platform.BILIBILI, f"BV{bv.group(1)}", text, share_text)
    aweme = extract_aweme_id(text)
    if aweme:
        return ParsedURL(Platform.DOUYIN, aweme, text, share_text)

    return ParsedURL(Platform.UNKNOWN, "", text, share_text)


def expand_short_url(short_url: str, follow_redirects: bool = True) -> str:
    """
    对短链(v.douyin.com/xxx、b23.tv/xxx)做 head 请求拿到 301/302 后的真实 URL。
    失败时返回原 URL。
    需要外部传入 httpx 客户端,本函数不引入 httpx 依赖以便单测。
    """
    try:
        import httpx
        r = httpx.head(short_url, follow_redirects=follow_redirects, timeout=10)
        return str(r.url) if r.url else short_url
    except Exception:
        return short_url