---
name: video-parse
description: 把视频或音频解析成带时间戳的全文逐字稿(可选 AI 摘要),支持 B站视频链接/BV号/b23短链(优先原生字幕,免下载免转写;无字幕自动拉音轨走在线 ASR)和本地音视频文件(mp4/mkv/m4a/mp3/wav 等)。当用户或其他 agent 需要视频转文字、视频逐字稿、提取 B站字幕、转录课程/播客/会议录音、解析视频内容时使用。默认不写 Obsidian 知识库、不用本地 Whisper、绝不自动购买付费/充电内容。
---

# video-parse

把「视频采集 → 逐字稿解析」封装成一条命令。**保证范围**:B站视频 + 本地音视频文件。
本机优先只读复用 `agent-new` 原件;**独立部署 / GitHub 克隆**时自动使用包内
`video_parse/_vendor/` 自包含后备副本,功能一致、永久在线 ASR、禁用本地 Whisper。
无需 pip install 即可直接调用 `bin/video-parse`。

## 1. 能力边界(先说清楚,别替我承诺)

- ✅ **保证**:B站视频(BV号 / 链接 / b23短链 / 分享文案 / `?p=N` 分P)、本地音视频文件
- ❌ **不保证**:抖音、YouTube、小红书、微博、快手、微信视频号 → 返回**退出码 4**,
  不要向用户承诺能解析它们,也不要绕道用别的工具硬来。

## 2. 最常用调用

产物落盘目录请用**磁盘路径**,**不要放 `/tmp`**(本机 /tmp 是 1G tmpfs 内存盘)。

```bash
# B站视频(有原生字幕时零 ASR 成本、零下载)
video-parse "https://www.bilibili.com/video/BV1xxxxxxxxx/" --out ~/scratch/vp/bili

# 本地视频/录音
video-parse /path/to/lecture.mp4 --out ~/scratch/vp/lecture

# 额外出 AI 摘要(summary.md + result.json 的 summary 字段)
video-parse /path/to/lecture.mp3 --out ~/scratch/vp/lecture --summary

# 指定 ASR 通道(auto = MiniMax → Gemini)
video-parse "BV1xxxxxxxxx" --asr-provider gemini --out ~/scratch/vp/x

# 强制重跑(默认命中缓存,不重复烧 ASR 额度)
video-parse /path/to/lecture.mp3 --no-cache --out ~/scratch/vp/lecture
```

`--out` 省略时默认落在 `~/.local/share/video-parse/runs/<key>/`。

## 3. 拿到结果后怎么读(别撑爆上下文)

1. **先看 stdout 的回执 JSON**:`exit_code` / `status` / `error_code` / `warnings`。
   默认 stdout **只有一个 JSON 对象**,不含逐字稿正文 —— 那是刻意的。
2. **要正文**就读回执里 `files.transcript` 指向的 `transcript.md`。
   长文**分段读**或用 `grep -n` 定位,别一次性把几万字塞进上下文。
3. **要按时间戳检索**读 `files.segments`(`segments.json`,含原始逐段 `segments[]`)。
4. **非必要不加 `--stdout`** —— 它会把全部 segments 打到 stdout,体积很大。
5. `--pretty` 只是把 JSON 缩进,不会减少内容。

## 4. 退出码与处置

| 退出码 | status | 含义 | 你该怎么做 |
|---|---|---|---|
| 0 | `succeeded` | 逐字稿成功(`--summary` 失败也是 0,看 `summary_status`) | 正常读 `files.transcript` |
| 2 | `failed` | 参数错 / 文件不存在 / 输入认不出(`INVALID_INPUT`) | 改输入重来 |
| 3 | `blocked` | B站风控或登录失效(`BILI_RISK_CONTROL` / `AUTH_REQUIRED`) | **告诉用户**需要重新扫码登录/提供已登录 cookie:本机工具在 `本地应用/apps/视频解析/scripts/bili_login.py`;独立环境用 `BILIBILI_COOKIE_HEADER` / `BILIBILI_COOKIES_FILE` 或 `~/.config/video-parse/bilibili_cookies.txt`。**不要自己反复重试** |
| 4 | `blocked` | 平台不在保证范围(`UNSUPPORTED_PLATFORM`) | 如实告知不支持,别硬来 |
| 5 | `blocked` | 充电专属无权益(`NO_ENTITLEMENT`) | 如实告知用户需自行开通。**绝不代买**。标题与链接已在回执/`result.json` 里 |
| 6 | `failed` | 音轨下载/完整性失败、在线 ASR 全挂、输出为空或拒答 | 看 `result.json` 的 `asr_attempts` 再决定换不换 provider |

## 5. 质量边界(如实声明,别替我吹)

- **原生字幕**时间戳 = `exact`(真实锚点);
  **在线 ASR** 时间戳 = `approximate`(插值估算,**不要**当逐字精确字幕锚点)。
- 在线 ASR **不保证**说话人区分、**不保证**没有错别字。
  引用关键数字/原话时,最好说明「来自语音转写」。
- `warnings` 里有覆盖缺口提示(`coverage_gap` / `coverage_low`)时,
  **必须转达用户**或在使用时留意 —— 那段内容可能没转出来。
- 本能力**不含画面 / PPT OCR 理解**。不要声称「看懂了画面演示」。
- 拒答/占位文案(如「未检测到音频文件,无法转写」)会被硬门禁拦截,不会冒充正文入库。

## 6. Python 代码内调用

```python
import sys
sys.path.insert(0, "<本包根目录>")   # 本机: /home/ubuntu/agent-new/本地应用/tools/video-parse
from video_parse import transcribe

res = transcribe("BV1xxxxxxxxx", out_dir="/home/ubuntu/scratch/vp/x", summary=True)
print(res["status"], res["exit_code"], res["files"]["transcript"])
```

`transcribe()` 返回与 `result.json` 完全一致的字典,**绝不 `sys.exit()`**:
预期内的业务失败看 `status` / `error_code`,只有代码 bug 才抛异常。
import `video_parse` 本身不触网、不读密钥、不往 stdout 打印东西。

## 7. 成本与缓存纪律

- 默认**幂等缓存**:同视频重复调用不重复下载、不重复烧 ASR 额度(回执 `cache_hit=true`)。
- **不要**为了试探而加 `--no-cache` 反复重跑长视频 —— 那是真金白银。
- 某次失败先看 `result.json` 里的 `asr_attempts`(每家通道的 ok / 耗时 / 错误码),
  再决定换不换 `--asr-provider`。不要盲目重试同一 provider。
- 摘要用 MiniMax 端点,默认模型 `MiniMax-M3.1-Flash`,可用 `--summary-model` 换。
  摘要失败**不影响**逐字稿成功(退出码仍 0)。
