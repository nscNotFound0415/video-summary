---
name: video-summary
description: 视频转文字/逐字稿原子能力（video-parse）：支持 B站（链接/BV号/b23短链/分享文案/分P）与本地音视频文件，原生字幕优先、无字幕走在线 ASR（MiniMax/Gemini），禁用本地 Whisper，默认零知识库写入副作用，可选 AI 摘要。Trigger: 视频转文字、提取B站字幕、解析视频内容、转录音视频文件。
version: 2.0.0
author: nscNotFound0415
disable-model-invocation: false
---

# video-summary / video-parse

本仓库已升级：`video-parse/` 是当前的推荐原子能力，**可脱离本仓库其它目录独立运行**（内置 `video_parse/_vendor/` 自包含后备）。根目录 `scripts/` 是 2026-07 的 v1.1.3 历史归档，**不要**再跑 `scripts/dispatch.py`。

## 1. 能力边界

- ✅ **保证**：B站视频（URL / BV号 / b23短链 / 分享文案 / `?p=N` 分P）、本地音视频文件（mp4/mkv/mov/webm/flv/ts/m4v/avi/mp3/wav/m4a/flac/ogg/opus/aac）
- ❌ **不保证**：抖音、YouTube、小红书、微博、快手、微信视频号 → 返回**退出码 4**，如实告知用户，不要绕道硬来。

## 2. 最简调用（不 pip install 也能直接跑）

产物请写**磁盘路径**，不要放 `/tmp`（tmpfs 内存盘，大文件吃物理内存）：

```bash
python3 <本仓库路径>/video-parse/bin/video-parse "<URL或本地路径>" --out <磁盘输出目录>
```

安装式（可选，在 `video-parse/` 目录内）：

```bash
cd <本仓库路径>/video-parse && pip install -e .
video-parse "<URL或本地路径>" --out <磁盘输出目录>
```

一键软链方式（可选）：

```bash
bash <本仓库路径>/video-parse/install.sh --with-skill
```

`install.sh` 有软链冲突保护：`~/.local/bin/video-parse` 与 `~/.zcode/skills/video-parse` 已存在且指向别处时**不擅自覆盖**，会打印提示；确需覆盖请显式加 `--force-bin` / `--with-skill --force-skill`。

### 常用 flag

| flag | 作用 |
|---|---|
| `--summary` | 额外产出 `summary.md` 与回执 `summary_status`（失败不影响逐字稿成功） |
| `--asr-provider auto\|minimax\|gemini` | 在线 ASR 通道（默认 `auto`：MiniMax → Gemini，禁用本地 Whisper） |
| `--no-cache` | 忽略缓存强制重跑（默认幂等缓存，别为了试探反复重跑长视频） |
| `--keep-audio` | 保留下载的临时音轨到 `files.audio` |
| `--stdout` | 把完整 `result.json`（含全部 segments）打到 stdout（体积大，非必要不加） |
| `--pretty` | stdout JSON 缩进美化（仍是纯 JSON） |
| `--out DIR` | 产物目录；省略时默认 `~/.local/share/video-parse/runs/<key>/` |

## 3. 输出怎么读（别撑爆上下文）

1. 默认 stdout **只有一个 JSON 回执对象**（不含逐字稿正文），`json.loads` 直接可读；先看 `exit_code` / `status` / `error_code` / `warnings`。
2. 正文读回执 `files.transcript` 指向的 `transcript.md`，**长文分段读**或用 `grep -n` 定位，别一次性塞进上下文。
3. 按时间戳检索读 `files.segments`（`segments.json` 的原始逐段 `segments[]`）；完整结构化结果在 `files.result`（`result.json`）。
4. 摘要读 `files.summary`（`summary.md`），仅 `--summary` 成功时有。
5. **非必要不加 `--stdout`**。

## 4. 退出码与 agent 处置

| 退出码 | status | 含义与典型 error_code | agent 处置 |
|---|---|---|---|
| 0 | `succeeded` | 逐字稿成功（`--summary` 失败也是 0，看 `summary_status`） | 正常读 `files.transcript` |
| 2 | `failed` | 参数错 / 文件不存在 / 输入认不出（`INVALID_INPUT` / `USAGE_ERROR`） | 改输入重来 |
| 3 | `blocked` | B站风控或登录失效（`BILI_RISK_CONTROL` / `AUTH_REQUIRED`） | 告诉用户更新 cookie，**不要反复重试** |
| 4 | `blocked` | 平台不在保证范围（`UNSUPPORTED_PLATFORM`） | 如实告知不支持，别硬来 |
| 5 | `blocked` | 充电专属无权益（`NO_ENTITLEMENT`） | 如实告知需自行开通，**绝不代买**；标题与链接已在回执里 |
| 6 | `failed` | 音轨下载/完整性失败、在线 ASR 全挂、输出为空或拒答（`AUDIO_DOWNLOAD_FAILED` / `AUDIO_SHORT_READ` / `ALL_ASR_PROVIDERS_FAILED` / `ASR_EMPTY_OR_REFUSAL`） | 看 `result.json["asr_attempts"]` 再决定是否换 provider |

## 5. 质量边界（如实声明）

- 原生字幕时间戳 `exact`（真实锚点）；在线 ASR 时间戳 `approximate`（插值估算，**不要**当逐字精确锚点）。
- 在线 ASR **不保证**说话人区分、**不保证**零错别字；引用关键数字/原话时说明「来自语音转写」。
- `warnings` 里有 `coverage_gap` / `coverage_low` 时**必须转达用户**，那段内容可能没转出来。
- **不含画面 / PPT OCR 理解**；不要声称看懂了画面演示。
- 绝不代买充电/付费内容；不保证抖音/YouTube/小红书/视频号（返回 4 要如实告知）。
- 默认零知识库写入副作用，不写 Obsidian Vault。

## 6. Cookie 配置（公开仓库克隆到其它机器时）

公开仓库内**没有** `agent-new` 的默认 cookie。请引导用户用以下任一方式提供已登录的 B站 cookie（全程只读，不修改文件）：

```bash
export BILIBILI_COOKIE_HEADER="buvid3=...; SESSDATA=..."   # 直接给 header（优先）
export BILIBILI_COOKIES_FILE=/path/to/cookies.txt          # Netscape 格式 cookies.txt
# 或把 Netscape cookies.txt 放到 ~/.config/video-parse/bilibili_cookies.txt
```

不配置时以匿名身份访问，机房/云 IP 常遇 HTTP 412 风控 → 退出码 3；按上表处置，不要原地重试。

## 7. 在线 ASR 与摘要 key 发现

纯标准库 HTTP，无额外 pip 依赖。自动发现顺序：

- 在线 ASR：`ASR_ONLINE_BASE_URL` + `ASR_ONLINE_API_KEY` + `ASR_ONLINE_MODEL` → `MINIMAX_API_KEY` → `~/.zcode/v2/provider_config.json` 的 minimax key → LLM 指向 minimaxi（key 同源）→ 本机 Gemini 网关 `127.0.0.1:8045`（无需 key）。显式 `--asr-provider` 会强制对应通道，`auto` 按 MiniMax → Gemini 顺序尝试，永不回落本地 Whisper。
- 可选 `--summary` 默认用 MiniMax chat 端点 `https://api.minimaxi.com/v1`、模型 `MiniMax-M3.1-Flash`，key 与在线 ASR 同源发现；可用 `--summary-model` / `--summary-base-url` / `--summary-api-key` 覆盖。摘要失败不影响逐字稿成功。

更多细节见 `video-parse/README.md` 与 `video-parse/skill/SKILL.md`。
