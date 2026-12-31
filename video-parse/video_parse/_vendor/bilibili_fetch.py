"""
bilibili_fetch.py — 程序化拉 B 站公开字幕,产出同 Chrome 扩展结构的 MD

调用方只需:
    from _shared.bilibili_fetch import fetch_bilibili_to_md
    md_path = fetch_bilibili_to_md(
        url="https://www.bilibili.com/video/BV15qQwB4EZ9/",
        work_dir=Path(r"D:\\本地应用\\apps\\02-video-digestor\\work"),
    )

产出 MD 复用 01-bilibili-digestor / Bilibili Obsidian Clipper 扩展的 frontmatter schema:
  title, url, bvid, cid, author, upload_date, subtitle_lang, created, tags
Body 含 iframe embed + ## 简介 / ## 章节 / ## 字幕(字幕按章节切分)。

依赖:仅标准库 + httpx(轻量)。无第三方 B 站 SDK 依赖。
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
REFERER = "https://www.bilibili.com/"
WBI_BASE = "https://api.bilibili.com"


# === 登录态 Cookie ===
# 未登录时, 机房/云 IP 调 B 站 API 会吃 HTTP 412(request was banned),
# 且 /x/player/v2 不下发字幕轨(实测未登录 0/20 命中, 登录后 18/20)。
# 注入顺序: BILIBILI_COOKIE_HEADER(直接给 header 串) > BILIBILI_COOKIES_FILE(Netscape 文件)
_cookie_cache: Optional[str] = None
_cookie_loaded = False


def _load_netscape_cookies(path: Path) -> str:
    """解析 Netscape cookies.txt(yy-dlp / curl 导出格式)成 Cookie header 串。"""
    pairs: List[str] = []
    try:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            name, value = parts[5], parts[6]
            if name and value:
                pairs.append(f"{name}={value}")
    except Exception:
        return ""
    return "; ".join(pairs)


def get_cookie_header() -> str:
    """返回 B 站 Cookie header 串, 没有则空串(调用方保持匿名行为)。"""
    global _cookie_cache, _cookie_loaded
    if _cookie_loaded:
        return _cookie_cache or ""

    import os
    header = (os.environ.get("BILIBILI_COOKIE_HEADER") or "").strip()
    if not header:
        # 兼容 OBSIDIAN/视频解析 应用的 state 目录约定
        candidates = []
        env_file = (os.environ.get("BILIBILI_COOKIES_FILE") or "").strip()
        if env_file:
            candidates.append(Path(env_file))
        home = Path.home()
        candidates.append(home / "agent-new" / "本地应用" / "apps" / "视频解析" / "state" / "bilibili_cookies.txt")
        for c in candidates:
            if c.exists():
                header = _load_netscape_cookies(c)
                if header:
                    break

    _cookie_cache = header
    _cookie_loaded = True
    return header


def reset_cookie_cache() -> None:
    """测试/长跑进程用: 强制下次重新读 cookie。"""
    global _cookie_cache, _cookie_loaded
    _cookie_cache = None
    _cookie_loaded = False


# === B 站 WBI 签名(2023-09 后接口升级,需要 wts + w_rid) ===
_WBI_MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13]
_wbi_mixin_key: Optional[str] = None
_wbi_mixin_lock = __import__('threading').Lock()

def _get_mixin_key() -> str:
    global _wbi_mixin_key
    if _wbi_mixin_key is not None:
        return _wbi_mixin_key
    with _wbi_mixin_lock:
        if _wbi_mixin_key is not None:
            return _wbi_mixin_key
        try:
            import httpx
            _hdrs = {"User-Agent": UA, "Referer": REFERER}
            _ck = get_cookie_header()
            if _ck:
                _hdrs["Cookie"] = _ck
            r = httpx.get(
                f"{WBI_BASE}/x/web-interface/nav",
                headers=_hdrs,
                timeout=10, follow_redirects=True,
            )
            d = r.json().get("data", {}) or {}
            img = d.get("wbi_img", {}) or {}
            raw = (img.get("img_url", "") + img.get("sub_url", "")).split("/")[-1].split(".")[0]
            _wbi_mixin_key = "".join(raw[i] for i in _WBI_MIXIN_TAB)
        except Exception:
            _wbi_mixin_key = ""
    return _wbi_mixin_key

def _wbi_sign(params: dict) -> dict:
    """加 wts + w_rid。失败时原样返回(调用方会拿到 412 兜底)。"""
    import hashlib
    import time as _t
    mixin = _get_mixin_key()
    if not mixin:
        return params
    p = dict(params)
    p["wts"] = str(int(_t.time()))
    sorted_p = "&".join(f"{k}={p[k]}" for k in sorted(p.keys()))
    p["w_rid"] = hashlib.md5((sorted_p + mixin).encode("utf-8")).hexdigest()
    return p

def _http_json(url: str, *, params: Optional[dict] = None, headers: Optional[dict] = None, timeout: int = 15) -> dict:
    """最小 HTTP JSON GET。失败抛 RuntimeError。"""
    if params and "api.bilibili.com" in url and "w_rid" not in params:
        params = _wbi_sign(params)
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    extra: Dict[str, str] = {}
    if "bilibili.com" in url:
        cookie = get_cookie_header()
        if cookie:
            extra["Cookie"] = cookie
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": REFERER,
            "Accept": "application/json, text/plain, */*",
            **extra,
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {e.code} on {url}: {body}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"URL error on {url}: {e}") from e


def expand_short_url(url: str) -> str:
    """b23.tv / 短链 → 真实 URL。"""
    try:
        import httpx
        r = httpx.head(url, follow_redirects=True, timeout=10)
        return str(r.url) if r.url else url
    except Exception:
        return url


def parse_bv_id(url_or_id: str) -> Optional[str]:
    """从 URL 或裸 BV 号里提取 BV id(无 BV 前缀也认)。"""
    if not url_or_id:
        return None
    m = re.search(r"(BV[0-9A-Za-z]+)", url_or_id)
    return m.group(1) if m else None


def get_view_info(bvid: str) -> dict:
    """/x/web-interface/view 拿视频元数据(cid, title, desc, owner, pubdate)。"""
    # 注意: 该端点带尾斜杠会 404, 必须无斜杠
    data = _http_json(f"{WBI_BASE}/x/web-interface/view", params={"bvid": bvid})
    if data.get("code") != 0:
        raise RuntimeError(f"B站 view API 返回错误: {data.get('message', '?')}")
    d = data["data"]
    return {
        "bvid": d.get("bvid", bvid),
        "aid": d.get("aid"),
        "cid": d.get("cid"),
        "title": d.get("title", ""),
        "desc": d.get("desc", ""),
        "duration": d.get("duration", 0),
        "owner": d.get("owner", {}).get("name", ""),
        "pubdate": d.get("pubdate", 0),
        "pic": d.get("pic", ""),
    }


def _subtitle_url_owned_by(subtitle_url: str, aid) -> bool:
    """ai 字幕文件名以 aid 起始(如 prod/<aid><cid>...), 用它判断这条轨是不是本视频的。

    这条校验是必要的: 老的 /x/player/v2(未签名) 在机房 IP 上会缓存串味,
    概率性返回**别人视频**的字幕 URL——不校验就会拿错内容去总结(实测踩过)。
    """
    if not subtitle_url or not aid:
        return False
    seg = subtitle_url.rstrip("/").split("/")[-1]
    digits = "".join(ch for ch in seg if ch.isdigit())
    return digits.startswith(str(aid))


def get_subtitle_tracks(bvid: str, cid: int, *, aid=None, attempts: int = 3) -> List[dict]:
    """/x/player/wbi/v2 拿字幕轨列表(每条含 subtitle_url)。

    必须用 WBI 签名版的 wbi/v2: 未签名的 /x/player/v2 在机房/云 IP 上会返回
    串味的缓存(别人的字幕), 而给 /x/player/v2 加签名反而会把 subtitle_url 清空。
    同一个 (bvid, cid) 也可能返回空轨, 所以重试几轮。

    aid 传入时按 URL 里的 aid 前缀过滤, 丢弃不属于本视频的轨 —— 缓存串味的最后一道闸。
    """
    import time as _t
    last: List[dict] = []
    for i in range(max(1, attempts)):
        try:
            params = _wbi_sign({"bvid": bvid, "cid": cid})
            data = _http_json(f"{WBI_BASE}/x/player/wbi/v2", params=params)
        except Exception:
            data = {}
        if data.get("code") == 0:
            subtitles = (data.get("data") or {}).get("subtitle") or {}
            tracks = subtitles.get("subtitles", []) or []
            kept: List[dict] = []
            for t in tracks:
                u = t.get("subtitle_url") or ""
                if u.startswith("//"):
                    t = {**t, "subtitle_url": "https:" + u}
                    u = t["subtitle_url"]
                if aid is None or _subtitle_url_owned_by(u, aid):
                    kept.append(t)
            if kept:
                return kept
            last = kept
        if i < attempts - 1:
            _t.sleep(1.2)
    return last


def fetch_subtitle_body(subtitle_url: str) -> List[dict]:
    """字幕文件本身就是 JSON,形如 [{"from": 0.0, "to": 1.5, "content": "..."}, ...]"""
    data = _http_json(subtitle_url)
    if isinstance(data, dict) and "body" in data:
        return data["body"]
    if isinstance(data, list):
        return data
    return []


def _format_timestamp(seconds: float) -> str:
    """把秒数格式化成 `mm:ss`。"""
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def _parse_chapter_list(desc: str) -> List[Dict[str, str]]:
    """从视频简介里抠 `## 章节` 风格的列表,容忍 `00:00 引言` 或 `- 00:00 引言`。

    B 站接口偶尔直接给 chapters 字段,这里只做兜底。
    """
    chapters: List[Dict[str, str]] = []
    if not desc:
        return chapters
    # 找 "## 章节" 段
    m = re.search(r"##\s*章节[^\n]*\n([\s\S]*?)(?:\n##\s|\Z)", desc)
    if not m:
        return chapters
    block = m.group(1)
    for line in block.splitlines():
        line = line.strip()
        if not line:
            continue
        m2 = re.match(r"(?:[-*]\s*)?`?(\d{1,2}:\d{2}(?::\d{2})?)`?\s+(.*)", line)
        if m2:
            chapters.append({"timestamp": m2.group(1), "title": m2.group(2).strip()})
    return chapters


def build_md(
    view: dict,
    chapters: List[Dict[str, str]],
    subtitle_body: List[dict],
    subtitle_lang: str = "中文",
    *,
    dest_dir: Path,
) -> Path:
    """组装最终 MD。frontmatter schema 与 Chrome 扩展 + 01 解析逻辑都对齐。"""
    slug = re.sub(r"[\\/:*?\"<>|]+", "", view["title"]).strip()[:80] or "video"
    filename = f"{datetime.now().strftime('%Y-%m-%d')}-{slug}.md"
    dest = Path(dest_dir) / filename
    dest.parent.mkdir(parents=True, exist_ok=True)

    # 章节时间戳 → 字幕段分组
    def _to_sec(ts: str) -> float:
        parts = ts.split(":")
        parts = [int(p) for p in parts]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        return 0

    # 把字幕按章节切
    chapter_secs = [(_to_sec(c["timestamp"]), c["title"]) for c in chapters]
    grouped: List[tuple] = []
    if chapter_secs and subtitle_body:
        for sec, title in chapter_secs:
            seg_lines: List[str] = []
            for item in subtitle_body:
                if item.get("from", 0) >= sec:
                    seg_lines.append(
                        f"`{_format_timestamp(item.get('from', 0))}` {item.get('content', '').strip()}"
                    )
            grouped.append((sec, title, seg_lines))
    else:
        # 没有章节:整段给一个虚拟章节
        seg_lines = [
            f"`{_format_timestamp(item.get('from', 0))}` {item.get('content', '').strip()}"
            for item in subtitle_body
        ]
        grouped = [(0, "全文字幕", seg_lines)]

    # iframe embed
    aid = view.get("aid") or ""
    embed = (
        f'<iframe src="https://player.bilibili.com/player.html?'
        f'aid={aid}&bvid={view["bvid"]}&cid={view["cid"]}&page=1&autoplay=0" '
        f'scrolling="no" border="0" frameborder="no" framespacing="0" '
        f'allowfullscreen="true" style="height:100%;width:100%; aspect-ratio: 16 / 9;">'
        f' </iframe>'
    )

    pub_iso = (
        datetime.utcfromtimestamp(view["pubdate"]).strftime("%Y-%m-%d")
        if view.get("pubdate")
        else ""
    )

    lines: List[str] = [
        "---",
        f'title: "{view["title"]}"',
        f'url: "https://www.bilibili.com/video/{view["bvid"]}/"',
        f"bvid: {view['bvid']}",
        f"cid: {view['cid']}",
        f'author: "{view["owner"]}"',
        f'upload_date: "{pub_iso}"',
        f'subtitle_lang: "{subtitle_lang}"',
        f'created: "{datetime.now().strftime("%Y-%m-%d")}"',
        'tags: ["clippings", "bilibili"]',
        "---",
        f"# <!-- fetched: {datetime.now().isoformat(timespec='seconds')} -->",
        embed,
        "",
        "## 简介",
        view.get("desc") or "_(无简介)_",
        "",
        "## 章节",
    ]
    if chapters:
        for c in chapters:
            lines.append(f"- `{c['timestamp']}` {c['title']}")
    else:
        lines.append("_(无章节)_")
    lines.append("")
    lines.append("## 字幕")
    for sec, title, segs in grouped:
        if not segs:
            continue
        lines.append(f"### {title} `{_format_timestamp(sec)}`")
        lines.append("")
        lines.extend(segs)
        lines.append("")

    dest.write_text("\n".join(lines), encoding="utf-8")
    return dest


def fetch_bilibili_to_md(
    url: str,
    *,
    work_dir: Path,
    prefer_lang: str = "zh-Hans",
) -> Path:
    """主入口:URL → MD 文件路径。"""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    # 1. 短链跳转(若是 b23.tv / 没 BV 号)
    bv = parse_bv_id(url)
    if not bv:
        expanded = expand_short_url(url)
        bv = parse_bv_id(expanded) or parse_bv_id(url)
    if not bv:
        raise RuntimeError(f"无法从 URL 提取 BV 号: {url}")
    bvid = bv if bv.startswith("BV") else f"BV{bv}"

    # 2. 视频元数据
    view = get_view_info(bvid)

    # 3. 字幕轨列表 + 选一条
    tracks = get_subtitle_tracks(bvid, view["cid"], aid=view.get("aid"))
    chosen = None
    for t in tracks:
        if (t.get("lan") or "").lower().startswith(prefer_lang.lower()):
            chosen = t
            break
    if not chosen and tracks:
        chosen = tracks[0]  # 退而求其次
    if not chosen or not chosen.get("subtitle_url"):
        raise RuntimeError(
            f"该视频没有可用的字幕轨(API 返回 {len(tracks)} 条)。"
            f"请改用 Chrome 扩展 Bilibili Obsidian Clipper 抓取。"
        )

    # 4. 拉字幕 body
    subtitle_url = chosen["subtitle_url"]
    if subtitle_url.startswith("//"):
        subtitle_url = "https:" + subtitle_url
    body = fetch_subtitle_body(subtitle_url)

    # 5. 章节(从 desc 抠)
    chapters = _parse_chapter_list(view.get("desc", ""))

    # 6. 组装 MD
    subtitle_lang = chosen.get("lan_doc") or chosen.get("lan") or "中文"
    return build_md(view, chapters, body, subtitle_lang=subtitle_lang, dest_dir=work_dir)