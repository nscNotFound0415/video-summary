"""路径与目录布局 —— 全部用相对 ``__file__`` 推算,不写死 ``/home/ubuntu``。

布局::

    <repo>/本地应用/tools/video-parse/          ← 本包根(tool_root)
        video_parse/                             ← Python 包
        video_parse/_vendor/                     ← 独立部署后备副本
        bin/video-parse                          ← CLI 入口
        skill/SKILL.md                           ← 全局技能包源文件
        tests/                                   ← 单元测试

只读依赖(外部,不属本包,一律**只读**使用,绝不改动)::

    <repo>/本地应用/apps/                        ← apps_dir()
        _shared/bilibili_fetch.py                ← B站元数据 + 字幕轨
        _shared/platform_detect.py               ← 分享文案解析
        视频解析/scripts/asr_online.py            ← 在线 ASR

本机存在上述原件时优先只读复用;独立部署 / GitHub 克隆时自动回退到
``video_parse/_vendor/``,功能一致。所有消费方在**运行时**调用 :func:`apps_dir`
(而非缓存模块级常量),测试 patch 一处即可模拟无 ``agent-new`` 环境。
"""
from __future__ import annotations

import os
from pathlib import Path

#: 本包根目录(``本地应用/tools/video-parse``)
TOOL_ROOT: Path = Path(__file__).resolve().parent.parent

#: CLI 入口目录
BIN_DIR: Path = TOOL_ROOT / "bin"

#: 技能包源文件目录
SKILL_DIR: Path = TOOL_ROOT / "skill"

#: ``本地应用/apps`` 目录 —— 由 ``本地应用/tools/video-parse`` 上溯两级得到:
#:   tool_root.parent          = 本地应用/tools
#:   tool_root.parent.parent   = 本地应用
#:   本地应用/apps             ← 只读复用 _shared / 视频解析
APPS_DIR: Path = TOOL_ROOT.parent.parent / "apps"

#: ``本地应用`` 目录
APP_ROOT: Path = TOOL_ROOT.parent.parent

#: 默认运行产物根目录(磁盘,绝不用 /tmp 的 tmpfs)
DEFAULT_RUNS_DIR: Path = Path(
    os.environ.get("VIDEO_PARSE_RUNS_DIR")
    or (Path.home() / ".local" / "share" / "video-parse" / "runs")
)


def apps_dir() -> Path:
    """运行时返回 ``本地应用/apps`` 目录(只读依赖根)。

    模块级 ``APPS_DIR`` 保留供兼容;运行期一律调用本函数,
    使测试/独立部署可通过 patch ``video_parse.paths.apps_dir`` 统一切换。
    """
    return APPS_DIR


def ensure_dir(path: os.PathLike | str) -> Path:
    """建目录并返回 Path。"""
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p
