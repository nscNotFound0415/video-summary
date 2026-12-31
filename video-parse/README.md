# video-parse — 视频/音频 → 带时间戳逐字稿的原子能力

把「视频采集 → 逐字稿解析」封装成**其他 agent 可直接调用**的三件套:

1. 一条全局命令行 `video-parse`
2. 可 import 的 Python 库 `video_parse.transcribe()`
3. 全局 Skill 技能包 `~/.zcode/skills/video-parse`

**保证范围**:B站视频(链接 / BV号 / b23短链 / 分享文案 / `?p=N` 分P) + 本地音视频文件。
抖音 / YouTube / 小红书 / 微博 / 快手 / 微信视频号 → 明确拦截(退出码 4),不下载、不调付费接口。

## 0. 自包含后备(脱离 `agent-new` 独立运行)

本机优先**只读复用** `本地应用/apps` 里的原件(`_shared/bilibili_fetch.py`、
`_shared/platform_detect.py`、`视频解析/scripts/asr_online.py`),行为与验收版完全一致;
**独立部署 / GitHub 克隆**时这些外部目录不存在,包内 `video_parse/_vendor/` 的自包含后备副本
自动接管,功能一致、永久在线 ASR、fail-closed 禁用本地 Whisper。
三者来源均为用户自有代码,同步日期 2026-12-31,兼容本仓库 MIT LICENSE。

GitHub 克隆后**无需 pip install 也能直接跑**:

```bash
python3 <克隆路径>/video-parse/bin/video-parse "https://www.bilibili.com/video/BV15qQwB4EZ9" --out ~/scratch/vp
# 安装式(在 video-parse/ 目录内):
cd video-parse && pip install -e .
video-parse "BV15qQwB4EZ9" --out ~/scratch/vp
# 一键软链(不覆盖已指向别处的现有软链,冲突需显式 --force-bin / --force-skill):
bash video-parse/install.sh --with-skill
```

**独立环境 cookie 配置**(只读;匿名访问机房 IP 常遇 HTTP 412 → 退出码 3):
`BILIBILI_COOKIE_HEADER`(直接给 header)或 `BILIBILI_COOKIES_FILE`(Netscape cookies.txt 路径),
或把已登录的 cookies.txt 放到 `~/.config/video-parse/bilibili_cookies.txt`。

---

## 1. 使用方法

```bash
# 安装/重建全局软链(幂等)
bash 本地应用/tools/video-parse/install.sh

# B站视频(优先原生字幕,免下载免转写)
video-parse "https://www.bilibili.com/video/BV1KiJk67EQ9/" --out ~/scratch/vp/bili

# 纯 BV / b23 短链 / 分享文案同样支持
video-parse BV1KiJk67EQ9 --out ~/scratch/vp/bili
video-parse "https://b23.tv/xxxx" --out ~/scratch/vp/bili

# 本地视频/录音
video-parse /path/to/lecture.mp4 --out ~/scratch/vp/lecture
video-parse /path/to/meeting.m4a --summary --out ~/scratch/vp/meeting

# 指定在线 ASR / 强制重跑 / 保留临时音轨 / 完整 stdout
video-parse /path/to/a.mp3 --asr-provider gemini --out ~/scratch/vp/a
video-parse /path/to/a.mp3 --no-cache --out ~/scratch/vp/a
video-parse /path/to/a.mp3 --keep-audio --out ~/scratch/vp/a
video-parse /path/to/a.mp3 --stdout --pretty --out ~/scratch/vp/a
```

Python 库调用:

```python
import sys
sys.path.insert(0, "/home/ubuntu/agent-new/本地应用/tools/video-parse")
from video_parse import transcribe

res = transcribe("BV1KiJk67EQ9", out_dir="/home/ubuntu/scratch/vp/bili", summary=True)
print(res["status"], res["exit_code"], res["files"]["transcript"])
```

`transcribe()` 签名:

```python
def transcribe(
    source: str,
    *,
    out_dir: str | Path | None = None,
    summary: bool = False,
    summary_model: str | None = None,
    asr_provider: str = "auto",          # auto | minimax | gemini
    no_cache: bool = False,
    keep_audio: bool = False,
    summary_base_url: str | None = None,   # 摘要端点覆盖,默认 MiniMax
    summary_api_key: str | None = None,    # 摘要 key 覆盖,默认自动发现
) -> dict: ...
```

**库函数绝不调用 `sys.exit()`**:预期内业务失败都用返回字典的 `status` / `error_code` 表达;
只有代码 bug 才抛未捕获异常。import `video_parse` 本身不触网、不读密钥、不往 stdout 打印东西。

---

## 2. 依赖

| 依赖 | 用途 | 本机状态 |
|---|---|---|
| Python 3.10+ 标准库 | CLI、编排、JSON、HTTP | 3.14.4 |
| `httpx` / `urllib` | 只读复用 `_shared` 与摘要 | 已装 |
| `/usr/bin/ffmpeg`(8.0.1) | 时长探测、抽音轨、切片(由 `asr_online` 调用) | 已装 |
| `yt-dlp` | B站音轨下载(403 时只读兜底到 WBI DURL) | `~/.local/bin/yt-dlp` |
| 在线 ASR( MiniMax / Gemini ) | 无字幕时转写 | key 自动发现 |

**不安装新的 pip 包**;**严禁本地 whisper / faster-whisper 兜底**(2 核 7.5G 内存,本地 ASR 会拖垮整机)。

---

## 3. 输出位置与产物

- `--out DIR`:本次产物目录(请给磁盘路径,**不要放 `/tmp`** —— 本机 /tmp 是 1G tmpfs 内存盘)。
- 省略 `--out`:默认 `~/.local/share/video-parse/runs/<safe-key>/`。
- **绝不写 Obsidian Vault**,不在任何 git 仓库工作区制造垃圾。

固定产物:

| 文件 | 何时有 | 内容 |
|---|---|---|
| `result.json` | 总是(含 blocked / failed) | 完整结果字典(成功时含 `segments` 与可选 `summary`) |
| `transcript.md` | 成功时 | 来源说明 + `[HH:MM:SS]` 分段(相邻极短句适度合并成 15~30s 阅读段) |
| `segments.json` | 成功时 | `{"segments": [...], "meta": {...}}`,原始逐段保持不变 |
| `summary.md` | `--summary` 成功时 | AI 摘要正文 |
| `run.log` | 总是 | 诊断日志(含 `asr_online` 被捕获的 stdout 横幅) |
| `work/` | 下载/转码期间 | 大音轨与切片,默认成功后清理,`--keep-audio` 保留 |

**stdout 契约**:默认 stdout **只有一个 JSON 回执对象**(不含逐字稿正文);
`--stdout` 输出完整 `result.json`(含全部 `segments`);
`--pretty` 仅控制缩进。任何横幅/日志都不进 stdout(全部重定向到 `run.log` 或 stderr)。

---

## 4. 架构图(文字流程)

```
输入 (URL / BV / b23 / 分享文案 / 本地文件)
        │
        ▼
  parse_input ─── 不支持平台 ──► blocked / UNSUPPORTED_PLATFORM (exit 4)
        │
        ├─ local ──► sha256 前16位 → canonical_id
        │               │
        │               ├─ 缓存命中 ──► 复用 segments (cache_hit=true)
        │               └─ 大视频 ffmpeg 抽 16k 单声道
        │                       │
        └── bili ──► _shared.bilibili_fetch.get_view_info
                        │       └─ 412/-101 ──► blocked (exit 3),绝不降级 ASR
                        │
                        ├─ 充电专属无权益 ──► blocked / NO_ENTITLEMENT (exit 5),零下载零 ASR
                        │
                        ├─ get_subtitle_tracks + fetch_subtitle_body
                        │       └─ 非空 ──► native_subtitle / exact,零下载零 ASR
                        │
                        └─ 明确无字幕 ──► yt-dlp 只拉音轨
                                            │ (403 → 只读 WBI DURL 兜底)
                                            ├─ 短读 (<期望60%) 换格式重试一次 → AUDIO_SHORT_READ (exit 6)
                                            └─ 在线 ASR (auto: MiniMax → Gemini)
                                                    │ 禁止 local_whisper
                                                    │ 非空 + 拒答门禁
                                                    └─ asr / approximate
                                                            │
                                                            ▼
                                          coverage / gaps / warnings
                                                            │
                                                            ▼
                                   transcript.md / segments.json / result.json
                                                            │
                                                   [--summary 可选,失败隔离]
```

## 5. 复用关系与红线

| 只读复用 / 后备 | 本机原件 | 独立部署后备 | 隔离措施 |
|---|---|---|---|
| B站元数据 / 字幕轨 / cookie | `apps/_shared/bilibili_fetch.py` | `video_parse/_vendor/bilibili_fetch.py` | `sys.dont_write_bytecode = True`;惰性 import;stdout 捕获 |
| 分享文案 URL 提取 | `apps/_shared/platform_detect.py` | `video_parse/_vendor/platform_detect.py` | 同上 |
| 在线 ASR / 切片 / 拒答词表 | `apps/视频解析/scripts/asr_online.py` | `video_parse/_vendor/asr_online.py`(`_local_fallback_allowed` 固定 False) | stdout 捕获(`video-summary v1.1+` 横幅写 `run.log`);环境变量临时隔离并 `finally` 恢复;显式指定 provider 并二次断言 `media_info["provider"]` 非本地引擎 |
| 权益判定口径 | `apps/qualitative-station/tools/fetch_course_video.py` | —(只读参考口径) | 不改其文件 |

运行期通过 `paths.apps_dir()` 判定:原件存在则走原件(本机 0 变化),否则统一回退 `video_parse/_vendor/`。

**红线**:
- 老三套(`视频解析` / `finance-intel` / `qualitative-station`)与 `_shared` 一行不动;
  只读 import **绝不写 `.pyc`**(CLI 入口第一行后立刻 `sys.dont_write_bytecode = True`,
  测试用 `PYTHONDONTWRITEBYTECODE=1`)。
- 412 风控**不得视为「无字幕」**,不降级下载 + ASR;禁止隐式付费解析回流;
  充电专属无权益只保留链接与标题,绝不自动购买。
- 不使用 `/tmp` 存大文件;不 commit / push;不装新系统包。

## 6. 凭证与 cookie 发现顺序

**B站 cookie**(只读,绝不修改仓库内 cookie 文件):
`BILIBILI_COOKIE_HEADER` → `BILIBILI_COOKIES_FILE` → `apps/视频解析/state/bilibili_cookies.txt`(存在才用)
→ `~/.config/video-parse/bilibili_cookies.txt`(存在才用,供独立部署用户放置)。
**yt-dlp 回写隔离**:yt-dlp 退出时会执行 `cookiejar.save()` 把新 `Set-Cookie` 写回 `--cookies`
指向的路径,因此本工具**绝不**把原 cookie 路径直接传给 yt-dlp —— 而是先复制到本次
`work_dir` 内的 `.ytdlp-cookies-<pid>.txt`(权限 `0o600`),并在 `finally` 无条件删除,
无论成功/非零退出/超时/`--keep-audio` 都不残留含登录态的副本。
cookie 失效(3)时:本机提示人工用 `apps/视频解析/scripts/bili_login.py` 刷新;
独立环境提示用 `BILIBILI_COOKIE_HEADER` / `BILIBILI_COOKIES_FILE` /
`~/.config/video-parse/bilibili_cookies.txt` 提供已登录 cookie。工具绝不弹扫码。

**在线 ASR key**(由 `asr_online.resolve_config()` 发现):
`ASR_ONLINE_BASE_URL+MODEL` → `MINIMAX_API_KEY` → `~/.zcode/v2/provider_config.json` 的 minimax key
→ LLM 指向 minimaxi → 本机 gemini 网关(`127.0.0.1:8045`,无需 key)。
`auto` 模式显式按 `ASR_ONLINE_PROVIDER=minimax` → `=gemini` 逐家调用,绝不落入 `local_whisper`。

**摘要 key / 端点**:`--summary-api-key` / `--summary-base-url` → `MINIMAX_API_KEY` →
`~/.zcode/v2/provider_config.json` 的 minimax key;默认模型 `MiniMax-M3.1-Flash`。

**FFMPEG_PATH**:老三套 `.env` 里指向已删除的 imageio_ffmpeg 二进制;
本工具在子进程环境里覆盖为 `shutil.which("ffmpeg") or /usr/bin/ffmpeg`,**不改 `.env`**。

---

## 7. result.json 顶层 schema

```json
{
  "version": "1.0.0",
  "status": "succeeded",
  "exit_code": 0,
  "error_code": "",
  "cache_hit": false,
  "input": "https://www.bilibili.com/video/BV1KiJk67EQ9/",
  "canonical_id": "bili:BV1KiJk67EQ9:cid42756868744",
  "idempotency_key": "b4e46bb8de66c38d0feef8779bf5cbfe5a00a8bc177e27324b1fec1cd13b1528",
  "platform": "bilibili",
  "title": "我造了一块会飞的滑板...",
  "source_url": "https://www.bilibili.com/video/BV1KiJk67EQ9/",
  "duration_sec": 598.0,
  "segment_count": 205,
  "char_count": 2964,
  "source_kind": "native_subtitle",
  "timestamp_precision": "exact",
  "asr_provider": "",
  "trusted_ranges": [],
  "coverage": {
    "ratio": 0.7251,
    "max_gap_sec": 46.42,
    "covered_sec": 433.58,
    "gaps": [{"start": 193.52, "end": 239.94, "sec": 46.42}],
    "ratio_basis": "已覆盖区间并集 / 媒体时长"
  },
  "warnings": ["coverage_gap: 存在约 46.4 秒未覆盖间隔(位于 193.5s~239.9s)"],
  "asr_attempts": [],
  "summary_status": "not_requested",
  "summary": "",
  "files": {
    "transcript": "/abs/path/transcript.md",
    "segments": "/abs/path/segments.json",
    "result": "/abs/path/result.json"
  },
  "segments": [{"start": 1.92, "end": 4.48, "text": "为了在现实世界体验超级英雄的装备"}],
  "detail": "",
  "elapsed_sec": 0.74,
  "generated_at": "2026-12-31T16:33:00+08:00"
}
```

`segments[]` 每条含 `start` / `end` / `text`。顶层 `timestamp_precision` 标明精度:
原生字幕 `exact`,ASR `approximate`。摘要成功时额外有 `summary` 与 `files.summary`。

## 8. 退出码表

| 退出码 | status | 含义与典型 error_code |
|---|---|---|
| 0 | `succeeded` | 逐字稿成功(`--summary` 失败也是 0,看 `summary_status`) |
| 2 | `failed` | 参数错误 / 本地文件不存在 / 输入无法识别(`INVALID_INPUT` / `USAGE_ERROR`) |
| 3 | `blocked` | B站风控或需登录(`BILI_RISK_CONTROL` / `AUTH_REQUIRED`)——需人工更新 cookie,agent 不要原地死循环重试 |
| 4 | `blocked` | 平台不在保证范围(`UNSUPPORTED_PLATFORM`) |
| 5 | `blocked` | 充电专属无权益(`NO_ENTITLEMENT`)——只留标题链接,绝不代买 |
| 6 | `failed` | 音轨下载/完整性失败、所有在线 ASR 通道均失败、输出为空或拒答(`AUDIO_DOWNLOAD_FAILED` / `AUDIO_SHORT_READ` / `ALL_ASR_PROVIDERS_FAILED` / `ASR_EMPTY_OR_REFUSAL`) |

## 9. 缓存策略

- `canonical_id`:B站 `bili:<bvid>:cid<cid>`(多 P 含对应 P 的 cid);本地文件 `file:<sha256前16位>`(流式哈希)。
- `idempotency_key` = `sha256("video-parse/v1:" + canonical_id)`。
- 同 `--out` 目录已有 `status="succeeded"` 且 `canonical_id` 相同的 `result.json`,且未传 `--no-cache` →
  直接复用 `segments`,**不重新下载、不调 ASR**,回执 `cache_hit=true`。
- 缓存命中时传 `--summary` 且之前无摘要/传了 `--no-cache`,只补跑摘要。

## 10. 清理策略

- 默认任务成功后删除 `work/` 下的大音轨与切片,保留 `transcript.md` / `segments.json` /
  `result.json` / `summary.md` / `run.log` 等文本产物;清理失败只记 warning。
- `--keep-audio` 保留临时音频路径到 `result.json["files"]["audio"]`。
- 失败路径保留 audio 供排查。大文件落磁盘目录,**绝不放 /tmp**。

## 11. Prompt 设计思路(`--summary`)

- **通用模板**,不绑定任何 UP 主 / 课程 / 主题,不输出 prompt 骨架标题。
- 系统提示要求:忠实原文、不编造原文没有的事实;保留关键数字、结论、时间节点与重要原话;
  不确定的地方写「原文未提及」;输出 Markdown 正文「## 核心要点」+「## 内容脉络」。
- **长文 map-reduce**:>22000 字按 ~15000 字在换行边界切块分别提炼(带时间戳线索与原话),
  再合并成终稿;≤22000 字单次生成。`max_tokens` 先给 16384,被拒降档 8192 重试一次。
- **失败隔离**:摘要失败不影响逐字稿成功(主 status 仍 `succeeded`、退出码 0),
  只写 `summary_status="failed"` / `summary_error` 与 warning。

## 12. 测试命令

```bash
cd 本地应用/tools/video-parse
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

40 条单元测试(全部 mock 外部网络/子进程/ASR,不花钱):输入识别、原生字幕零 ASR、
412 风控零降级、无权益零下载、无字幕下载+ASR、短读重试拦截、MiniMax→Gemini 兜底与 env 恢复、
空/拒答门禁、覆盖缺口告警、缓存命中、摘要失败隔离、CLI 子进程纯 JSON stdout,
yt-dlp cookie 隔离回归(成功/超时/非零退出时原 cookie 内容与 mtime_ns 不变、临时副本必清理),
不 mock `fetch_video` 的真实 B站链路回归(412 风控分类与原生字幕走通),
以及自包含 `_vendor` 独立环境回归(加载器回退、vendored asr_online 合成 MiniMax 响应、
独立环境原生字幕与 cookie 顺序、本机原件优先不变)。

## 13. 已知限制与后续可扩展点

- **B站 DASH 音轨 CDN 403**:本机机房 IP 上 yt-dlp 拉 DASH 音轨常 403,已加只读 WBI legacy
  DURL 兜底(下载整只 mp4 再抽音轨),代价是比只拉音轨多几十 MB 流量。
- **在线 ASR 通道额度**:MiniMax Token Plan 与本机 Gemini 网关可能遇到 429 / 账号封禁 503;
  此时按退出码 6 如实报错,绝不回落本地 whisper,也不在同一家反复烧钱。
- **多 P 边界**:`?p=N` 已支持通过 `view.pages` 切到对应 cid;分享文案若未带 `?p=N` 默认取第 1 P。
- **时间戳精度**:在线 ASR 长段拆句用插值时间轴,统一标 `approximate`,不能当精确锚点;
  `trusted_ranges` 保留 provider 真实时间轴供核验。
- **不含画面 / PPT OCR 理解**:只处理音轨与字幕,不要声称看懂了画面演示。
- 可扩展:更多平台白名单、说话人分离、SRT/VTT 导出、分段级摘要。
