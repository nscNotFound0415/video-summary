"""dispatch.py - video-summary 主入口(简化版: 视频 URL → 总结 MD)

═══ v1.1.1 PIPELINE (2026-07-02 修 + 2026-07-06 紧急补丁) ═══
完整流程(4 步):
1. fetch_url(public_url) — 拿公网直链, 不下载 200MB+ mp4
2. ASR(根据 URL/CDN 选引擎, 2026-07-06 v1.1.1 决策表):
     - B 站 / 已知 blocked CDN (bilibili/b23/bilivideo/akamaized/cosov)
       → cloud_dashscope(本地 ffmpeg 抽音 + aliyun 同步切片)
     - 其他 URL
       → qwen_filetrans(URL) 阿里云服务端抽音 + 转码 + 识别, 0 本地磁盘 I/O
3. LLM 总结(MiniMax-M3) — 主 agent 同款模型, 6 模块总结
4. done.json + report.md — 落盘汇总

FALLBACK(仅在主引擎失败时自动触发):
- 主=cloud_dashscope 失败 → 降级 qwen_filetrans(默认)
- 主=qwen_filetrans 失败 → 降级 cloud_dashscope
- 全部失败 → faster_whisper 兜底

详见 scripts/pipeline_version.py

调用方式:
    python dispatch.py <URL | local_path> [--output-dir DIR] [--keep-downloads]
"""
from __future__ import annotations
import sys
import io
# Windows GBK 编码兜底(emoji/中文不会崩),幂等
def _force_utf8_stream(stream):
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
    sys.stdout = _force_utf8_stream(sys.stdout)
    sys.stderr = _force_utf8_stream(sys.stderr)

import os
import re
import shutil
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from .config import CONFIG
    from .vlogdownloader import (
        download as vlog_download,   # 本地文件路径仍可走下载 fallback
        fetch_url,                   # 2026-07-02: 默认走这个,只拿公网直链,不下文件
        lookup_url_by_local_path,
    )
    # 2026-07-03 写死: pipeline v1.1 护栏
    from .pipeline_version import (
        PIPELINE_VERSION, get_pipeline_banner, assert_v1_1_invariants,
        CDN_ALLOWLIST, FALLBACK_ASR_ENGINES,
        CDN_BLOCKED_BY_QWEN_FILETRANS, QWEN_FILETRANS_AUTO_FALLBACK_ERROR_CODES,
    )
    from .asr_local import extract_audio, transcribe, format_ts
    from .summarize import summarize_markdown
    from .done_marker import write_done_marker
except ImportError:
    from config import CONFIG
    from vlogdownloader import (
        download as vlog_download,   # 本地文件路径仍可走下载 fallback
        fetch_url,                   # 2026-07-02: 默认走这个,只拿公网直链,不下文件
        lookup_url_by_local_path,
    )
    # 2026-07-03 写死: pipeline v1.1 护栏
    from pipeline_version import (
        PIPELINE_VERSION, get_pipeline_banner, assert_v1_1_invariants,
        CDN_ALLOWLIST, FALLBACK_ASR_ENGINES,
        CDN_BLOCKED_BY_QWEN_FILETRANS, QWEN_FILETRANS_AUTO_FALLBACK_ERROR_CODES,
    )
    from asr_local import extract_audio, transcribe, format_ts
    from summarize import summarize_markdown
    from done_marker import write_done_marker


# ============== 输入识别 ==============

_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv"}
_AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac"}
_MD_EXTS = {".md", ".markdown"}


def _classify_input(s: str) -> str:
    """'video_file' / 'audio_file' / 'subtitle_md' / 'url_wechat' / 'url' / 'unknown'"""
    p = Path(s)
    if p.exists():
        ext = p.suffix.lower()
        if ext in _VIDEO_EXTS:
            return "video_file"
        if ext in _AUDIO_EXTS:
            return "audio_file"
        if ext in _MD_EXTS:
            return "subtitle_md"
    if s.startswith(("http://", "https://")):
        if re.search(r"channels\.weixin\.qq\.com|mp\.weixin\.qq\.com", s, re.IGNORECASE):
            return "url_wechat"
        return "url"
    return "unknown"


def _build_fetch_result(s: str) -> dict:
    """根据输入类型构造统一 fetch_result(供下游 process() 复用)"""
    kind = _classify_input(s)

    if kind in ("video_file", "audio_file"):
        p = Path(s)
        original_url = lookup_url_by_local_path(str(p.resolve()))
        stem = p.stem
        m = re.match(r"^(?P<title>.+?)_[A-Za-z0-9]{6,}(_\d+)?$", stem)
        cleaned_title = m.group("title") if m else stem
        if cleaned_title.lower().startswith("untitled"):
            cleaned_title = ""
        return {
            "status": "ok_local",
            "platform": "local",
            "video_id": "",
            "url": original_url,
            "original_url": original_url,
            "title": cleaned_title,
            "uploader": "",
            "duration": 0,
            "local_path": str(p),
            "subtitle_md": None,
        }

    if kind == "subtitle_md":
        p = Path(s)
        original_url = lookup_url_by_local_path(str(p.resolve()))
        return {
            "status": "ok_subtitle_md",
            "platform": "local",
            "video_id": "",
            "url": original_url,
            "original_url": original_url,
            "title": p.stem,
            "uploader": "",
            "duration": 0,
            "local_path": str(p),
            "subtitle_md": p.read_text(encoding="utf-8"),
        }

    if kind == "url_wechat":
        return {
            "status": "manual_required",
            "platform": "wechat_channels",
            "url": s, "original_url": s,
            "title": "", "uploader": "", "duration": 0,
            "local_path": None, "subtitle_md": None,
            "msg": (
                "微信视频号必须用 MITM 客户端下载。\n"
                "1) 下载 wx_channels_dl: https://github.com/ltaoo/wx_channels_download/releases\n"
                "2) 启动代理 → 微信 PC 端打开视频号页面 → 下载按钮出现\n"
                "3) 下载完成后,把视频文件路径作为参数传入"
            ),
        }

    if kind == "url":
        # 2026-07-02 重大改动: 不下载 mp4 文件, 只拿公网直链
        # qwen_filetrans 服务端会自己下载+抽音+转码+识别
        # 节省: 一次完整文件下载 + 上传 + 本地磁盘 I/O
        result = fetch_url(s)
        if result.get("status") != "ok":
            return {
                "status": "error",
                "platform": result.get("platform", ""),
                "msg": result.get("detail", "vlogdownloader fetch_url 失败"),
            }
        api_title = result.get("title", "")
        video_url = result.get("video_url", "")
        if not video_url:
            return {
                "status": "error",
                "platform": result.get("platform", ""),
                "msg": "vlogdownloader 返回的 video_url 为空",
            }
        return {
            "status": "ok",  # 不下文件, 总是 ok(除非 fetch_url 失败)
            "platform": result.get("platform", ""),
            "video_id": result.get("video_id", ""),
            "url": s, "original_url": s,
            "title": api_title, "uploader": result.get("uploader", ""),
            "duration": result.get("duration", 0),
            "local_path": None,  # 不下载, 本地路径为空
            "video_url": video_url,  # 给 ASR qwen_filetrans 直接传公网 URL
            "subtitle_md": None,
        }

    return {"status": "error", "msg": f"无法识别输入: {s}"}


# ============== 字幕 MD 构造 ==============

def build_subtitle_md(title: str, uploader: str, url: str,
                      video_id: str, segments: list[dict],
                      source_type: str = "auto") -> str:
    """构造与 B 站字幕格式一致的 MD(供 LLM 处理)"""
    today_str = date.today().isoformat()
    fm = (
        f'---\ntitle: "{title}"\nurl: "{url}"\n'
        f'bvid: "{video_id if "BV" in video_id else ""}"\n'
        f'video_id: "{video_id}"\nauthor: "{uploader}"\n'
        f'upload_date: "{today_str}"\nsubtitle_lang: "中文"\n'
        f'created: "{today_str}"\ntags: ["clippings", "video"]\n'
        f'source_type: "{source_type}"\n---\n'
    )

    # 按时间分章节(每 3 分钟一个)
    sections = []
    if segments:
        section_len = 180
        cur = {"start": segments[0]["start"], "title": "开场", "lines": []}
        for s in segments:
            if s["start"] - cur["start"] >= section_len and cur["lines"]:
                sections.append(cur)
                cur = {"start": s["start"], "title": f"段落 {len(sections)+1}", "lines": []}
            cur["lines"].append(s)
        if cur["lines"]:
            sections.append(cur)

    chapters_md = "\n".join(f"- `{format_ts(c['start'])}` {c['title']}" for c in sections)
    subtitles_md = ""
    for c in sections:
        subtitles_md += f"\n### {c['title']} `{format_ts(c['start'])}`\n\n"
        for s in c["lines"]:
            spk = ""
            if s.get("speaker") is not None:
                speaker_name = s.get("speaker_name")
                speaker_id = s.get("speaker", 0)
                if speaker_name:
                    spk = f"[{speaker_name}] "
                else:
                    spk = f"[发言人{speaker_id:02d}] "
            subtitles_md += f"`{format_ts(s['start'])}` {spk}{s['text']}\n"

    return f"""{fm}
# <!-- processed: {today_str} -->

## 简介

(由 video-summary skill 自动生成)

## 章节

{chapters_md}

## 字幕
{subtitles_md}
"""


def _cleanup(path: Path) -> None:
    """删除文件/目录(失败仅 print 警告)"""
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()
    except Exception as e:
        print(f"   ⚠️ 删除 {path} 失败: {e}")


# 解析完默认要清的中间文件扩展名(字幕 MD/音频 wav/视频 mp4)
_CLEANUP_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv",
                 ".wav", ".mp3", ".m4a", ".flac", ".md", ".markdown", ".srt"}


def _cleanup_downloads(downloads_dir: Path, keep: bool = False) -> int:
    """递归删除 downloads_dir 下的中间文件(.mp4/.wav/.md 等)

    Args:
        downloads_dir: 视频下载根目录
        keep: True → 跳过清理(保留中间文件供调试)

    Returns:
        删除的文件数
    """
    if keep or not downloads_dir.exists():
        return 0
    count = 0
    for f in downloads_dir.rglob("*"):
        try:
            if not f.is_file():
                continue
            if f.suffix.lower() not in _CLEANUP_EXTS:
                continue
            # 字幕 MD 不删 outputs/ 下的(那是总结产物所在目录)
            if "outputs" in f.parts:
                continue
            f.unlink()
            count += 1
        except OSError:
            pass
    return count


# ============== 主流程 ==============

def process(url_or_path: str, *, output_dir: Path = None,
            keep_downloads: bool = False) -> dict:
    """完整 video-summary 流程

    Returns:
        {"status": "ok" | "error", "path": str, "title": str, ...}
    """
    print(f"\n🎬 [video-summary] 开始处理: {url_or_path}\n")

    # === Step 1: 下载/读取 ===
    print("📥 Step 1/4: 获取视频...")
    fetch = _build_fetch_result(url_or_path)
    if fetch["status"] == "error":
        return {"status": "error", "stage": "fetch", "detail": fetch}
    if fetch["status"] == "manual_required":
        return {"status": "manual_required", "stage": "fetch", "detail": fetch}
    if fetch["status"] == "ok_cached":
        print(f"   💾 {fetch['platform']} - 命中缓存: {fetch.get('title', url_or_path)[:50]}")
    else:
        print(f"   ✅ {fetch['platform']} - {fetch.get('title', url_or_path)[:50]}")

    # === Step 2: 拿字幕 ===
    print("📝 Step 2/4: 拿字幕...")
    subtitle_md = None
    audio_dir = None  # for cleanup
    if fetch["status"] == "ok_subtitle_md":
        subtitle_md = fetch["subtitle_md"]
        print(f"   ✅ 用户字幕 MD ({len(subtitle_md)} chars)")
    elif fetch.get("video_url"):
        # 2026-07-02 重大改动: 默认走公网 URL, 服务端处理
        # v1.0 还保留的本地抽音 fallback 被移除, 因为现在压根不下文件
        # v1.1.2(2026-07-06)选引擎逻辑: 不再硬拦截, 该走 qwen_filetrans 就走
        # blocked CDN 只 warning 不跳过, 强制聚焦 qwen_filetrans
        from urllib.parse import urlparse as _v112_parse
        engine = CONFIG.asr.engine
        video_public_url = fetch["video_url"]
        segments = None
        _v112_host = _v112_parse(video_public_url).netloc.lower()
        _v112_input = url_or_path.lower()
        if any(b in _v112_host for b in CDN_BLOCKED_BY_QWEN_FILETRANS) or \
           any(b in _v112_input for b in ("bilibili.com", "b23.tv")):
            print(f"   ⚠️ [v1.1.2] CDN/URL 已知对 qwen_filetrans 不友好 ({_v112_host or 'N/A'}), 但依然走 qwen_filetrans 主路径")
        # v1.1.3 (2026-07-06) 方案 4: 提交 qwen_filetrans 前用 Range bytes=0-0 探测 URL 活性。
        # 防止 vlogdownloader cache 里复用一个签名过期的 CDN 直链,
        # 导致 aliyun 服务端 GET 拿不到 200, 返回 CONTENT_LENGTH_CHECK_FAILED。
        # 探测失败 → 立刻调 vlogdownloader 拿新 URL(?bust=随机参数跳过 cache)再尝试一次。
        if engine == "qwen_filetrans":
            # 1) 探测当前 URL 活性 (B 站 upos 必须 Range, 其他平台 GET 也行)
            from urllib.parse import urlparse as _v113_parse
            from urllib.request import Request as _v113_Request, urlopen as _v113_urlopen
            try:
                _v113_host = _v113_parse(video_public_url).netloc.lower()
                _v113_headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}
                # B 站 upos 必须 Range; 其他平台普通 GET 也 OK
                if any(b in _v113_host for b in ("akamaized.net", "bilivideo.com", "cosov")):
                    _v113_headers["Range"] = "bytes=0-0"
                _v113_probe_req = _v113_Request(video_public_url, headers=_v113_headers)
                with _v113_urlopen(_v113_probe_req, timeout=15) as _v113_resp:
                    _v113_status = _v113_resp.status
                    _v113_cl = _v113_resp.headers.get("Content-Length") or _v113_resp.headers.get("Content-Range")
                if _v113_status not in (200, 206):
                    raise RuntimeError(f"探测 status={_v113_status} 失败")
                # B 站 Range 必须返回 Content-Range; 其他平台看 Content-Length
                if any(b in _v113_host for b in ("akamaized.net", "bilivideo.com", "cosov")):
                    if not _v113_resp.headers.get("Content-Range"):
                        raise RuntimeError("探测 B 站 upos 但无 Content-Range")
                else:
                    if not _v113_cl:
                        raise RuntimeError("探测无 Content-Length")
                print(f"   ✅ [v1.1.3] URL 活性探测 OK (status={_v113_status} cl={_v113_cl})")
            except Exception as _v113_probe_err:
                # 2) 探测失败 → cache 里这个 URL 过期了, 立刻用 bust 参数重新 fetch
                print(f"   ⚠️ [v1.1.3] URL 活性探测失败 ({_v113_probe_err}), cache 可能过期, 立刻重新 fetch_url ...")
                import random as _v113_random
                _v113_bust_url = url_or_path + ("&" if "?" in url_or_path else "?") + f"_bust={_v113_random.randint(100000, 999999)}"
                from vlogdownloader import fetch_url as _v113_fetch_url
                _v113_retry = _v113_fetch_url(_v113_bust_url)
                if _v113_retry.get("status") == "ok" and _v113_retry.get("video_url"):
                    video_public_url = _v113_retry["video_url"]
                    fetch["video_url"] = video_public_url
                    print(f"   🔄 [v1.1.3] 重新拿到 URL, 继续 qwen_filetrans")
                else:
                    print(f"   ❌ [v1.1.3] 重新 fetch 失败, 继续按原 URL 提交 qwen_filetrans 尝试")
            print(f"   🌐 [qwen_filetrans] 传公网 URL 给 aliyun (不下文件): {video_public_url[:60]}...")
            os.environ["VIDEO_PUBLIC_URL"] = video_public_url
            try:
                segments = transcribe(None, engine="qwen_filetrans")
            except RuntimeError as e:
                # 自动 fallback: 仅当失败码 + CDN 已知不兼容才降级, 不允许默默吃任何错
                err_str = str(e)
                is_cdn_fail = any(
                    code in err_str
                    for code in QWEN_FILETRANS_AUTO_FALLBACK_ERROR_CODES
                )
                cdn_host = ""
                try:
                    from urllib.parse import urlparse as _urlparse
                    cdn_host = _urlparse(video_public_url).netloc
                except Exception:
                    pass

                # CDN 已知必败白名单 → 自动降级 faster_whisper(集中护栏在 pipeline_version.py)
                if is_cdn_fail and any(blocked in cdn_host for blocked in CDN_BLOCKED_BY_QWEN_FILETRANS):
                    print(f"   ⚠️ CDN 拒接({cdn_host},错码含 CDN_BLOCKED 已知项), 自动降级到 faster_whisper 本地引擎")
                    engine = "faster_whisper"
                    CONFIG.asr.engine = engine
                else:
                    # 未知失败 → 抛出不默默吃错
                    try: del os.environ["VIDEO_PUBLIC_URL"]
                    except: pass
                    raise
            try: del os.environ["VIDEO_PUBLIC_URL"]
            except: pass

        if segments is None:
            # 本地引擎路径: 临时下载 mp4 → ffmpeg 抽音
            print(f"   ⚠️ 引擎 {engine} 需要本地文件, 临时下载...")
            audio_dir = CONFIG.downloads.dir / "_audio"
            video_path = Path(CONFIG.downloads.dir) / f"{fetch.get('video_id', 'tmp')}.mp4"
            if not video_path.exists():
                from vlogdownloader import _download_file
                _download_file(video_public_url, video_path)
            audio_path = extract_audio(video_path, audio_dir)
            segments = transcribe(audio_path)
        subtitle_md = build_subtitle_md(
            title=fetch.get("title", url_or_path),
            uploader=fetch.get("uploader", ""),
            url=url_or_path,
            video_id=fetch.get("video_id", ""),
            segments=segments,
            source_type=fetch["platform"],
        )
        print(f"   ✅ ASR 完成: {len(segments)} 句字幕")
    elif fetch.get("local_path"):
        # 本地文件路径输入(用户传本地文件)
        engine = CONFIG.asr.engine
        video_path = Path(fetch["local_path"])
        if engine == "qwen_filetrans":
            # 本地文件也能传 qwen_filetrans(但需要公网 URL, 本地不行)
            # 这种情况只能降级到本地引擎
            print(f"   ⚠️ 本地文件不能走 qwen_filetrans(需公网 URL), 降级到 {engine}")
            audio_dir = CONFIG.downloads.dir / "_audio"
            audio_path = extract_audio(video_path, audio_dir)
            segments = transcribe(audio_path)
        else:
            audio_dir = CONFIG.downloads.dir / "_audio"
            audio_path = extract_audio(video_path, audio_dir)
            segments = transcribe(audio_path)
        subtitle_md = build_subtitle_md(
            title=fetch.get("title", video_path.stem),
            uploader=fetch.get("uploader", ""),
            url=url_or_path,
            video_id=fetch.get("video_id", ""),
            segments=segments,
            source_type=fetch["platform"],
        )
        print(f"   ✅ ASR 完成: {len(segments)} 句字幕")
    else:
        subtitle_md = f"# {fetch.get('title', url_or_path)}\n\n(无字幕,只有元数据)"
        print("   ⚠️ 无字幕")

    # === Step 3: LLM 总结 + 写 MD ===
    print("🤖 Step 3/4: LLM 总结...")
    summary_result = summarize_markdown(
        subtitle_md,
        source_url=fetch.get("original_url") or url_or_path,
        output_dir=output_dir,
    )
    out_path = summary_result["path"]
    print(f"   ✅ 总结 MD: {out_path}")
    print(f"   📌 标题: {summary_result['title'][:60]}")

    # === Step 4: 清理中间文件(默认行为:解析完立即删) ===
    if keep_downloads:
        print("💾 Step 4/4: 保留中间文件(--keep-downloads)")
    else:
        print("🧹 Step 4/4: 自动清理 downloads/ 中间文件...")
        n = _cleanup_downloads(CONFIG.downloads.dir, keep=False)
        print(f"   ✅ 已删除 {n} 个中间文件 (视频/音频/字幕原文)")

    print("\n" + "=" * 60)
    print(f"✅ 完成: {out_path}")

    # 2026-07-02: 写 done.json 给主 agent, 触发飞书推送 + 沉淀询问
    try:
        marker = write_done_marker(
            report_path=out_path,
            title=summary_result["title"],
            source_url=url_or_path,
            stats={
                "asr_engine": CONFIG.asr.engine,
                "llm_model": CONFIG.llm.model,
            },
        )
        print(f"📌 done.json 已写: {marker}")
        print(f"   → 主 agent 会读取并推送飞书 DM")
    except Exception as e:
        print(f"⚠️ done_marker 写入失败(但 pipeline 本身成功): {e}")

    return {
        "status": "ok",
        "path": str(out_path),
        "title": summary_result["title"],
    }


# ============== CLI ==============

def main():
    import argparse
    p = argparse.ArgumentParser(description="video-summary: 视频 URL → 总结 MD")

    # 2026-07-03 写死: 启动时打印 pipeline 版本横幅 + 强校验
    print(get_pipeline_banner())
    try:
        assert_v1_1_invariants(CONFIG.asr.engine)
    except RuntimeError as e:
        print(f"\n🚨 {e}\n", file=sys.stderr)
        sys.exit(2)  # exit 2 = 配置错误

    p.add_argument("input", help="视频 URL 或本地文件路径")
    p.add_argument("--output-dir", help="覆盖默认输出目录(默认 CONFIG.paths.abs(CONFIG.paths.outputs))")
    p.add_argument("--keep-downloads", action="store_true",
                   help="保留下载的视频/音频/字幕(默认解析完自动删)")
    p.add_argument("--force-fallback", choices=list(FALLBACK_ASR_ENGINES),
                   help="2026-07-06 v1.1.1 写死: 仅在 cloud_dashscope 主路失败时显式降级(默认 qwen_filetrans);严禁无脑指定——除非你明确知道这条 CDN 走不通")
    args = p.parse_args()
    CONFIG.ensure_dirs()

    output_dir = Path(args.output_dir).resolve() if args.output_dir else None

    # 显式降级(只有用户主动加 --force-fallback 才走)
    if args.force_fallback:
        print(f"⚠️  强制降级到 {args.force_fallback}(绕过 v1.1 默认行为)")
        CONFIG.asr.engine = args.force_fallback

    result = process(args.input, output_dir=output_dir, keep_downloads=args.keep_downloads)
    sys.exit(0 if result["status"] == "ok" else 1)


if __name__ == "__main__":
    main()