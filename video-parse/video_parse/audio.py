"""音轨获取与音频完整性校验。

三条路径:
  1. B站无字幕 → ``yt-dlp`` 只拉音轨(``bestaudio``),落本次运行的 work 子目录;
  2. B站无字幕且首拉短读 → 换 ``bestaudio`` 重试一次,仍短 → ``AUDIO_SHORT_READ``;
  3. 本地文件 → 直接交给在线 ASR(必要时先抽 16k 单声道音轨)。

**绝不放 /tmp**:本机 /tmp 是 1G tmpfs 内存盘,大音频写进去等于吃物理内存。
所有临时产物都落在磁盘目录(运行目录下的 ``work/``)。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import paths

sys.dont_write_bytecode = True

#: 支持的本地音视频扩展名
VIDEO_EXTS = frozenset({".mp4", ".mkv", ".mov", ".webm", ".flv", ".ts", ".m4v", ".avi"})
AUDIO_EXTS = frozenset({".mp3", ".wav", ".m4a", ".flac", ".ogg", ".opus", ".aac"})
LOCAL_EXTS = VIDEO_EXTS | AUDIO_EXTS

#: 超过这个大小就先抽音轨(避免每片重复解码大视频)
BIG_FILE_BYTES = 100 * 1024 * 1024


class AudioError(RuntimeError):
    """音频获取/校验失败。``code`` 是稳定错误码。"""

    def __init__(self, message: str, *, code: str = "AUDIO_DOWNLOAD_FAILED") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class AudioArtifact:
    """一份可用于送检的音频。"""

    path: Path
    duration_sec: float = 0.0
    bytes: int = 0
    converted: bool = False
    provider_hint: str = ""


def ffmpeg_path() -> str:
    """返回可用的 ffmpeg 路径。

    优先 ``shutil.which``;找不到再试系统常见位置。
    **不读**老三套 ``.env`` 里那个失效的 ``FFMPEG_PATH``(指向已不存在的 imageio 目录)。
    """
    p = shutil.which("ffmpeg")
    if p:
        return p
    for cand in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if Path(cand).exists():
            return cand
    return "ffmpeg"


def ffmpeg_env() -> dict[str, str]:
    """给子进程用的 env:把 ``FFMPEG_PATH`` 指到真实存在的 ffmpeg。

    老三套 ``视频解析/.env`` 里的 ``FFMPEG_PATH`` 指向一个已删除的
    ``imageio_ffmpeg`` 目录,``asr_online._ffmpeg()`` 会优先读它 → 必须覆盖。
    只改**自己进程**的环境变量副本,绝不改 ``.env`` 文件。
    """
    env = dict(os.environ)
    env["FFMPEG_PATH"] = ffmpeg_path()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def probe_duration(path: Path) -> float:
    """测时长(秒)。用 ffmpeg stderr 解析 —— 本机没装独立 ffprobe。"""
    try:
        r = subprocess.run(
            [ffmpeg_path(), "-hide_banner", "-i", str(path)],
            capture_output=True, text=True, timeout=120,
            env=ffmpeg_env(),
        )
    except Exception:
        return 0.0
    import re
    m = re.search(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", r.stderr or "")
    if not m:
        return 0.0
    try:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except (TypeError, ValueError):
        return 0.0


def extract_audio(src: Path, dest: Path, *, timeout: int = 1800) -> Path:
    """用 ffmpeg 抽单声道 16kHz 音轨(m4a)。失败抛 :class:`AudioError`。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", str(dest),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              env=ffmpeg_env())
    except subprocess.TimeoutExpired as e:
        raise AudioError(f"ffmpeg 抽音轨超时: {src}", code="AUDIO_DOWNLOAD_FAILED") from e
    except Exception as e:  # noqa: BLE001
        raise AudioError(f"ffmpeg 抽音轨失败: {e}", code="AUDIO_DOWNLOAD_FAILED") from e
    if proc.returncode != 0 or not dest.exists() or dest.stat().st_size <= 0:
        raise AudioError(
            f"ffmpeg 抽音轨失败(rc={proc.returncode}): {(proc.stderr or '')[:200]}",
            code="AUDIO_DOWNLOAD_FAILED",
        )
    return dest


def ytdlp_command() -> list[str]:
    """定位 yt-dlp 可执行文件。

    顺序:``shutil.which`` → ``~/.local/bin/yt-dlp`` → ``python -m yt_dlp``。
    """
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    local = Path.home() / ".local" / "bin" / "yt-dlp"
    if local.exists():
        return [str(local)]
    try:
        import yt_dlp  # noqa: F401,PLC0415
    except Exception:
        return []
    return [sys.executable, "-m", "yt_dlp"]


def cookie_file_path() -> Path | None:
    """B站 cookie 文件(Netscape 格式)发现顺序。

    ``BILIBILI_COOKIES_FILE`` → ``apps/视频解析/state/bilibili_cookies.txt``(存在才用)
    → ``~/.config/video-parse/bilibili_cookies.txt``(存在才用,供独立部署用户放置)。
    **只读**,绝不修改 cookie 文件。
    """
    env = (os.environ.get("BILIBILI_COOKIES_FILE") or "").strip()
    if env:
        p = Path(env)
        if p.exists():
            return p
    repo_cookie = paths.apps_dir() / "视频解析" / "state" / "bilibili_cookies.txt"
    if repo_cookie.exists():
        return repo_cookie
    user_cookie = Path.home() / ".config" / "video-parse" / "bilibili_cookies.txt"
    if user_cookie.exists():
        return user_cookie
    return None


def _durl_audio_fallback(bvid: str, cid: int | None, work_dir: Path,
                         *, timeout: int = 300, use_cookies: bool = True) -> AudioArtifact | None:
    """yt-dlp 的 DASH 音轨 CDN 被 403 时的纯只读兜底。

    用 ``_shared.bilibili_fetch`` 的 WBI 签名请求 ``/x/player/wbi/playurl``
    的 legacy DURL 格式(``fnval=0, platform=html5``),直接拉同一只视频的
    mp4 流到 ``work_dir``,再由 ffmpeg 抽 16k 单声道音轨。
    只调用公开只读 API,不碰付费接口、不改老三套任何文件。
    """
    if not bvid or not cid:
        return None
    if not os.environ.get("BILIBILI_COOKIE_HEADER"):
        # 保持 cookie 文件 mtime 不变:不复用底层 _shared.get_cookie_header() 的缓存刷新副作用
        _cookie_header = ""
        cf = cookie_file_path()
        if cf is not None:
            try:
                lines = cf.read_text(encoding="utf-8", errors="replace").splitlines()
                pairs = []
                for line in lines:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split("\t")
                    if len(parts) >= 7 and parts[5] and parts[6]:
                        pairs.append(f"{parts[5]}={parts[6]}")
                _cookie_header = "; ".join(pairs)
            except Exception:
                _cookie_header = ""
    else:
        _cookie_header = os.environ["BILIBILI_COOKIE_HEADER"].strip()
    sys.dont_write_bytecode = True
    import json as _json
    import urllib.parse
    import urllib.request
    # 与 bili.py 共用同一加载入口:本机复用 apps/_shared,独立环境回退 _vendor
    from .bili import _load_bilibili_fetch  # noqa: PLC0415 — 函数内懒 import 避免循环
    bf = _load_bilibili_fetch()
    params = bf._wbi_sign({  # noqa: SLF001 — 只读复用共享模块
        "bvid": bvid, "cid": cid, "qn": 64, "fnval": 0,
        "fnver": 0, "fourk": 0, "platform": "html5",
    })
    hdr = {"User-Agent": bf.UA, "Referer": bf.REFERER}
    cookie = _cookie_header if use_cookies else ""
    if cookie:
        hdr["Cookie"] = cookie
    req = urllib.request.Request(
        "https://api.bilibili.com/x/player/wbi/playurl?" + urllib.parse.urlencode(params),
        headers=hdr,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = _json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    if payload.get("code") != 0:
        return None
    durls = ((payload.get("data") or {}).get("durl") or [])
    urls = [d.get("url") for d in durls if d.get("url")]
    if not urls:
        return None
    work_dir.mkdir(parents=True, exist_ok=True)
    raw = work_dir / "audio_raw.mp4"
    for u in urls:
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers=hdr),
                                        timeout=timeout) as resp:
                total = 0
                with open(raw, "wb") as f:
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        total += len(chunk)
            if total > 0:
                break
        except Exception:
            continue
    if not raw.exists() or raw.stat().st_size <= 0:
        return None
    extracted = work_dir / "audio.m4a"
    extract_audio(raw, extracted)
    try:
        raw.unlink()
    except OSError:
        pass
    dur = probe_duration(extracted)
    return AudioArtifact(path=extracted, duration_sec=dur,
                          bytes=extracted.stat().st_size,
                          provider_hint="bili-playurl-durl")


def download_bilibili_audio(url: str, work_dir: Path, *, timeout: int = 300,
                            audio_format: str = "bestaudio[ext=m4a]/bestaudio/ba",
                            use_cookies: bool = True,
                            bvid: str = "", cid: int | None = None) -> AudioArtifact:
    """用 yt-dlp 只拉音轨,失败时只读兜底到 B站 legacy DURL。

    产物落在 ``work_dir``(磁盘),**不在 /tmp**。
    """
    cmd = ytdlp_command()
    if cmd:
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        out_tpl = str(work_dir / "audio.%(ext)s")
        argv = [
            *cmd, "--no-playlist", "--no-warnings", "--no-progress",
            "-f", audio_format,
            "-o", out_tpl,
        ]
        # yt-dlp 退出时会把 cookies 写回 --cookies 指向的路径(cookiejar.save())。
        # 因此**绝不**把仓库内原 cookie 文件直接传给 yt-dlp —— 必须复制到本次
        # work_dir 的临时副本,并在 finally 中无条件删除,哪怕失败/超时/--keep-audio。
        cookie_copy: Path | None = None
        if use_cookies:
            cf = cookie_file_path()
            if cf is not None:
                cookie_copy = work_dir / f".ytdlp-cookies-{os.getpid()}.txt"
                shutil.copyfile(cf, cookie_copy)
                os.chmod(cookie_copy, 0o600)
                argv += ["--cookies", str(cookie_copy)]
        argv.append(url)

        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(argv, capture_output=True, text=True,
                                  timeout=timeout, env=env)
            if proc.returncode == 0:
                # 只匹配 yt-dlp 真正产出的音频文件(临时 cookie 是 .ytdlp-cookies-* 前缀)
                files = sorted(p for p in work_dir.glob("audio.*")
                               if p.is_file() and p.stat().st_size > 0
                               and p != cookie_copy)
                if files:
                    path = files[0]
                    dur = probe_duration(path)
                    return AudioArtifact(path=path, duration_sec=dur,
                                          bytes=path.stat().st_size,
                                          provider_hint="yt-dlp")
        except subprocess.TimeoutExpired:
            pass
        except Exception:
            pass
        finally:
            if cookie_copy is not None:
                try:
                    cookie_copy.unlink()
                except OSError:
                    pass

    # DASH CDN 403 / yt-dlp 不可用 → 只读 WBI DURL 兜底
    fallback = _durl_audio_fallback(bvid, cid, work_dir, timeout=timeout,
                                    use_cookies=use_cookies)
    if fallback is not None:
        return fallback
    raise AudioError("音轨下载失败(yt-dlp 与 B站只读 playurl 兜底均未成功)",
                     code="AUDIO_DOWNLOAD_FAILED")


def prepare_local_audio(src: Path, work_dir: Path) -> AudioArtifact:
    """本地文件 → 可送检音频。

    大视频先抽 16k 单声道音轨(避免每片重复解码大视频);小音频直接用。
    """
    if not src.exists() or not src.is_file():
        raise AudioError(f"本地文件不存在: {src}", code="INVALID_INPUT")
    if src.suffix.lower() not in LOCAL_EXTS:
        raise AudioError(f"不支持的文件类型: {src.suffix}", code="INVALID_INPUT")

    size = src.stat().st_size
    dur = probe_duration(src)
    if src.suffix.lower() in VIDEO_EXTS or size > BIG_FILE_BYTES:
        work_dir.mkdir(parents=True, exist_ok=True)
        out = work_dir / "local_audio.m4a"
        extract_audio(src, out)
        dur2 = probe_duration(out)
        return AudioArtifact(path=out, duration_sec=dur2 or dur,
                             bytes=out.stat().st_size, converted=True)
    return AudioArtifact(path=src, duration_sec=dur, bytes=size, converted=False)


def check_short_read(actual_sec: float, expected_sec: float) -> bool:
    """是否「明显短读」。

    口径:期望时长 > 120s 且实际不足期望的 60% → 判定短读。
    (短音频不判,避免 5 秒采样被误伤。)
    """
    if expected_sec <= 120:
        return False
    if actual_sec <= 0:
        return True
    return actual_sec < expected_sec * 0.6


def cleanup_audio(paths: list[Path]) -> list[str]:
    """删临时音频/切片;返回失败原因列表(失败只记 warning,不致命)。"""
    errs: list[str] = []
    for p in paths:
        try:
            if p and Path(p).exists():
                Path(p).unlink()
        except Exception as e:  # noqa: BLE001
            errs.append(f"清理 {p} 失败: {e}")
    return errs
