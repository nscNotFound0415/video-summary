#!/usr/bin/env bash
# install.sh — 幂等建立全局命令行与技能包软链,并自检。
#
# 可在 GitHub 克隆的任意路径下运行;所有路径均以本脚本所在目录推算,
# 不写死 /home/ubuntu 或 agent-new 路径。
# 幂等:重复跑不会出错;已有软链指向**别处**时不擅自覆盖(除非 --force-bin / --force-skill)。
# 不写任何文件到 ~/.zcode 以外的地方,不碰 Vault,不碰 git 仓库工作区。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_TARGET="$ROOT/bin/video-parse"
SKILL_TARGET="$ROOT/skill"

BIN_DIR="${HOME}/.local/bin"
SKILL_DIR="${HOME}/.zcode/skills"

FORCE_BIN=0
FORCE_SKILL=0
WITH_SKILL=0
for arg in "$@"; do
    case "$arg" in
        --force-bin) FORCE_BIN=1 ;;
        --force-skill) FORCE_SKILL=1 ;;
        --with-skill) WITH_SKILL=1 ;;
        *) echo "未知参数: $arg (可用: --with-skill / --force-bin / --force-skill)" >&2; exit 2 ;;
    esac
done

chmod +x "$BIN_TARGET"

mkdir -p "$BIN_DIR"

# --- 命令行软链 ---
if [ -L "$BIN_DIR/video-parse" ]; then
    CURRENT="$(readlink "$BIN_DIR/video-parse")"
    if [ "$CURRENT" != "$BIN_TARGET" ]; then
        if [ "$FORCE_BIN" -eq 1 ]; then
            ln -sfn "$BIN_TARGET" "$BIN_DIR/video-parse"
            echo "✓ 命令行(强制覆盖): $BIN_DIR/video-parse -> $BIN_TARGET"
        else
            echo "!! $BIN_DIR/video-parse 已指向别处($CURRENT),不擅自覆盖。"
            echo "   如确需改指向本仓库,请显式运行: $0 --force-bin"
        fi
    else
        echo "✓ 命令行(已正确): $BIN_DIR/video-parse -> $BIN_TARGET"
    fi
elif [ -e "$BIN_DIR/video-parse" ]; then
    echo "!! $BIN_DIR/video-parse 已存在且不是软链,不覆盖(请人工处理)"
    exit 1
else
    ln -sfn "$BIN_TARGET" "$BIN_DIR/video-parse"
    echo "✓ 命令行: $BIN_DIR/video-parse -> $BIN_TARGET"
fi

# --- 技能包软链 ---
# 默认仅当软链不存在时建立;已有软链指向别处不覆盖。
if [ "$WITH_SKILL" -eq 1 ] || { [ ! -e "$SKILL_DIR/video-parse" ] && [ ! -L "$SKILL_DIR/video-parse" ]; }; then
    mkdir -p "$SKILL_DIR"
    if [ -L "$SKILL_DIR/video-parse" ]; then
        CURRENT="$(readlink "$SKILL_DIR/video-parse")"
        if [ "$CURRENT" != "$SKILL_TARGET" ]; then
            if [ "$FORCE_SKILL" -eq 1 ]; then
                ln -sfn "$SKILL_TARGET" "$SKILL_DIR/video-parse"
                echo "✓ 技能包(强制覆盖): $SKILL_DIR/video-parse -> $SKILL_TARGET"
            else
                echo "!! $SKILL_DIR/video-parse 已指向别处($CURRENT),不擅自覆盖。"
                echo "   如确需改指向本仓库,请显式运行: $0 --with-skill --force-skill"
            fi
        else
            echo "✓ 技能包(已正确): $SKILL_DIR/video-parse -> $SKILL_TARGET"
        fi
    elif [ -e "$SKILL_DIR/video-parse" ]; then
        echo "!! $SKILL_DIR/video-parse 已存在且不是软链,不覆盖(请人工处理)"
        exit 1
    else
        ln -sfn "$SKILL_TARGET" "$SKILL_DIR/video-parse"
        echo "✓ 技能包: $SKILL_DIR/video-parse -> $SKILL_TARGET"
    fi
fi

# --- 自检(用本仓库的入口,不依赖现有软链指向哪里) ---
echo "--- 自检 ---"
"$BIN_TARGET" --version
echo "✓ --version 正常"

# 最小 PATH 下也能跑(不依赖 ffmpeg/yt-dlp 在 PATH 里)
if env -i HOME="$HOME" PATH=/usr/bin:/bin "$BIN_TARGET" --version >/dev/null 2>&1; then
    echo "✓ 最小 PATH 下 --version 正常"
else
    echo "!! 最小 PATH 下 --version 失败"
    exit 1
fi

if env -i HOME="$HOME" PATH=/usr/bin:/bin "$BIN_TARGET" \
        "https://www.douyin.com/video/123" >/dev/null 2>&1; then
    echo "!! 不支持的平台应返回非 0 退出码"
    exit 1
else
    echo "✓ 不支持的平台优雅返回(非 0 退出码)"
fi

echo "安装完成。"
