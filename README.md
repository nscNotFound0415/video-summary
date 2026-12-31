# video-summary

## 2026-12-31 更新：`video-parse` 通用视频转写原子能力（推荐）

这次更新把仓库从**绑死知识库 / 付费 `vlogdownloader` 下载 / 本地 `faster_whisper` 降级**的旧管线，升级为一个**可被任意 agent 直接调用的独立视频转写原子能力** `video-parse/`：不依赖本仓库其它目录、不写知识库、不调付费下载服务、永不回落本地 Whisper，默认输出带时间戳的逐字稿，可选 AI 摘要。

**特性要点**

- 原生字幕优先（B站 `exact` 时间戳锚点，零下载零 ASR），无字幕才拉音轨走在线 ASR（MiniMax → Gemini，禁用本地 Whisper）
- 包内 `video_parse/_vendor/` 自包含后备：本机可复用 `agent-new` 原件，独立克隆自动切后备，功能一致
- 纯标准库 HTTP + CLI，stdout 默认只有一个 JSON 回执（正文落盘，避免撑爆 agent 上下文）
- 幂等缓存、覆盖率/缺口质检告警、cookie 只读隔离、摘要失败隔离
- 不保证抖音 / YouTube / 小红书 / 微博 / 快手 / 微信视频号（返回码 4，如实告知）

**诚实的平台支持矩阵**

| 平台 | 状态 |
|---|---|
| B站（链接 / BV号 / b23 短链 / 分享文案 / `?p=N` 分P） | ✅ 保证（原生字幕优先） |
| 本地音视频文件（mp4/mkv/mov/webm/m4a/mp3/wav 等） | ✅ 保证（在线 ASR） |
| 抖音 / YouTube / 小红书 / 微博 / 快手 / 微信视频号 | ❌ 不保证，返回退出码 4 |

**30 秒快速上手**（`git clone` 后直接跑，无需 `pip install`）：

```bash
git clone https://github.com/nscNotFound0415/video-summary.git
python3 video-summary/video-parse/bin/video-parse \
  "https://www.bilibili.com/video/BV15qQwB4EZ9" \
  --out ~/scratch/vp-bili
# 回执里读 files.transcript（transcript.md）拿逐字稿；--summary 可额外出摘要
```

**文档入口**：[`video-parse/README.md`](video-parse/README.md)（完整说明）、[`video-parse/skill/SKILL.md`](video-parse/skill/SKILL.md)（agent 技能契约）、[根 `SKILL.md`](SKILL.md)（`video-summary` 技能入口，已升级至 2.0.0）。

**Python API**：

```python
import sys
sys.path.insert(0, "video-summary/video-parse")
from video_parse import transcribe

res = transcribe("https://www.bilibili.com/video/BV15qQwB4EZ9",
                 out_dir="/home/ubuntu/scratch/vp-bili", summary=True)
print(res["status"], res["exit_code"], res["files"]["transcript"])
```

`transcribe()` 绝不调用 `sys.exit()`：预期内失败通过返回字典的 `status` / `error_code` 表达。

---

## 历史归档：video-summary v1.1.3 原始说明（仅存档，不建议新接入使用）

> ⚠️ **注意**：下方旧 `scripts/` 依赖付费 `vlogdownloader` 余额（原账户已欠费）、含本地 `faster_whisper` 降级、输出目录按旧约定写入。**新接入请一律使用上方的 `video-parse/`**，不要再运行 `scripts/dispatch.py`。

# video-summary

视频 URL → 自动转写 → LLM 6 模块总结 → 单份 markdown。

**`fetch_url` → `qwen_filetrans(URL)` → LLM 总结 → `done.json`**, 全程在线, 默认 **0 字节落盘**(只有本地 cache)。

> 📌 **v1.1.3** (2026-07-06) — locked pipeline. B 站 / 抖音 / YouTube / X / TikTok / Vimeo / Twitch / 小红书 / 微博全平台支持。

---

## 1. 这个 skill 干了什么

把"视频链接"作为输入,自动产出"结构化文字总结"(适合知识管理 / 内容摘要 / 视频转笔记)。

### 输入

- 视频 URL(9 大平台,见下方)
- 或本地视频/音频文件路径

### 输出

```
outputs/
└── 2026-07-06__<中文标题-slug>__<4位hash>.md   # 单份 markdown, 6 模块结构化总结
```

### 核心特性

| 特性 | 说明 |
|---|---|
| **全程在线** | 视频不下到本地, aliyun qwen_filetrans 服务端自取自抽自识 |
| **0 字节落盘** | 默认主路径本地不写视频/音频(只有 cache dict ~几 KB) |
| **B 站实测通** | akamaized.net / bilivideo.com / cosov 都过 qwen_filetrans(2026-07-06 实测) |
| **多引擎 fallback** | qwen_filetrans → cloud_dashscope → faster_whisper → funasr, 失败自动降级 |
| **URL 过期防御** | cache deadline 校验 + dispatch 调度前 Range 探测 + bust 重试 |
| **多平台** | B 站 / 抖音 / YouTube / X / TikTok / Vimeo / Twitch / 小红书 / 微博 |

---

## 2. 快速开始（开箱即用）

### 2.1 一键安装

```bash
git clone https://github.com/nscNotFound0415/video-summary.git
cd video-summary
pip install -e .
```

> 💡 `pip install -e .` 会自动安装所有依赖（PyYAML、faster-whisper、imageio-ffmpeg、openai 等），无需手动逐个安装。

### 2.2 首次运行（自动创建配置文件）

```bash
video-summary "https://www.bilibili.com/video/BVxxxxxx"
```

首次运行时，程序会自动：
1. 检测到 `config.yaml` 不存在
2. 自动复制 `config.example.yaml` → `config.yaml`
3. 在 stderr 输出警告：`[config] ⚠ auto-copied config.example.yaml → config.yaml; edit config.yaml and fill YOUR_*_API_KEY_HERE placeholders.`
4. 因 API key 未填而报错退出（这是预期的）

### 2.3 编辑 config.yaml 填入 API key

打开 `config.yaml`，找到三个 `YOUR_XXX_API_KEY_HERE` 占位符，替换为真实值：

| 占位符 | 含义 | 申请地址 |
|---|---|---|
| `llm.api_key` | LLM 用的 API key（任意 OpenAI 兼容平台） | 见下方 6.1 节 |
| `aliyun_dashscope.api_key` | 阿里云百炼 key，qwen_filetrans ASR 用 | 见下方 6.2 节 |
| `vlogdownloader.api_token` | vlogdownloader 视频解析 token，0.1 元/次 | 见下方 6.3 节 |

### 2.4 再次运行（正常工作）

```bash
video-summary "https://www.bilibili.com/video/BVxxxxxx"
```

程序会：
1. 调用 vlogdownloader 获取视频直链
2. 调用 aliyun qwen_filetrans 进行 ASR 转写
3. 调用 LLM 生成 6 模块总结
4. 输出到 `outputs/2026-07-06__<标题-slug>__<hash>.md`

---

## 3. 调用方式

### 命令行

```bash
# 视频 URL(任一支持的平台)
python scripts/dispatch.py "https://www.bilibili.com/video/BVxxxxxx"

# 本地视频
python scripts/dispatch.py /path/to/video.mp4

# 自定义输出目录
python scripts/dispatch.py "URL" --output-dir /tmp/summary

# 强制 fallback 到本地离线引擎(qwen_filetrans 真失败时)
python scripts/dispatch.py "URL" --force-fallback faster_whisper

# 保留中间文件(默认自动删)
python scripts/dispatch.py "URL" --keep-downloads
```

### Python import

```python
from scripts.dispatch import process
result = process("https://www.bilibili.com/video/BVxxxxxx")
# 返回: {status, video_url, asr_engine, segments_count, report_path}
```

---

## 4. 配置详解

所有配置都集中在 `config.yaml` 文件, 8 个 section:

| Section | 内容 |
|---|---|
| `llm` | LLM (OpenAI 兼容, 6 模块总结) |
| `aliyun_dashscope` | aliyun 百炼 (qwen_filetrans ASR) |
| `vlogdownloader` | 视频解析 (拿 CDN 直链) |
| `asr` | ASR 引擎主路径 + fallback 链 |
| `whisper` | faster_whisper 配置(fallback 用) |
| `paths` | 所有目录(相对路径) |
| `http` | HTTP 探测 / 下载配置 |
| `report` | 报告命名规则 |

### 4.1 路径全部相对 skill 根目录

默认所有路径都是相对 `./` 的:

```yaml
paths:
  downloads: "./downloads"           # 主路径 qwen_filetrans 不落盘
  outputs: "./outputs"               # 总结 MD
  cache: "./state"                   # vlog_cache.json
  done: "./.video-summary-done"      # done.json
  knowledge_entries: "./wiki/entries"  # 哈宝/知识库
  env_file: "./.env"                 # 可选 .env 覆盖
  config_file: "./config.yaml"       # 当前配置文件
```

**改路径**: 直接在 config.yaml 里改相对路径, 运行时自动 resolve 成 skill 根目录的绝对路径。

### 4.2 配置优先级

```
shell 环境变量 > .env 文件 > config.yaml > 代码默认
```

任何字段都支持环境变量覆盖(字段名转大写),例如:

```bash
# 临时换 LLM 跑测试
LLM_API_KEY=sk-test LLM_MODEL=qwen-turbo python scripts/dispatch.py "URL"
```

### 4.3 配置文件最小化示例

如果你不想用 yaml, 只要 `config.yaml` 填三个 API key 就能跑:

```yaml
llm:
  api_key: "sk-YOUR_LLM_KEY"
aliyun_dashscope:
  api_key: "YOUR_ALIYUN_KEY"
vlogdownloader:
  api_token: "YOUR_VLOG_TOKEN"
```

其他都用代码默认(LLM 走 dashscope, model = qwen-plus, ASR 主路径 qwen_filetrans, 路径都用 `./` 相对路径)。

---

## 5. 架构(4 步 pipeline)

```
输入 URL (B站/抖音/YouTube/X/TikTok/Vimeo/Twitch/小红书/微博)
  │
Step 1: vlogdownloader.fetch_url(URL)              # 拿 CDN video_url 直链
  ↓                                                  # 24h URL 缓存 + deadline 过期校验 (方案 1)
Step 2: qwen_filetrans(URL) → aliyun 处理          # 全程在线, 0 字节落盘
  ↓                                                  # dispatch 调度前 Range 探测 (方案 4)
Step 3: LLM 总结 (OpenAI 兼容, 见 config.yaml:llm) # 6 模块总结
  ↓
Step 4: 落盘 outputs/*.md + 可选 done.json         # 主 agent 读 → 发飞书 DM
```

### Step 1: fetch_url(拿公网直链)

```python
from scripts.vlogdownloader import fetch_url
fetch = fetch_url(url)
# 返回: {status, platform, title, video_url, format, ...}
video_url = fetch["video_url"]  # CDN 直链, 0 字节落盘
```

24h URL 缓存 + **方案 1**: `_get_cached()` 校验 video_url 自带的 `deadline=xxx`,过期强制 miss。

### Step 2: qwen_filetrans(URL) (主路径)

```python
os.environ["VIDEO_PUBLIC_URL"] = video_url
transcribe(None, engine="qwen_filetrans")
# aliyun 服务端自己下 + 抽音 + 识别, 零本地磁盘 I/O
```

**方案 4**: dispatch 调度前 `Range: bytes=0-0` 探测 URL 活性,失败 `?bust=随机数` 重新 fetch。

### Step 3: LLM 6 模块总结

`summarize.py:summarize_markdown()` 用 `references/prompts/summarize.md` 模板生成:

1. 视频基本信息
2. 结构化时间轴总结
3. 关键概念解释
4. 主要观点 / 论证
5. 数据 / 案例引用
6. 总结 + 行动建议

输出 `outputs/<YYYY-MM-DD>__<slug>__<4位hash>.md`。

### Step 4: done.json (可选)

`done_marker.py` 写 `<config.yaml: paths.done>/<ts>.json`。主 agent 读这个文件 → 推送飞书 DM。

如果 `report.write_done: false`, 跳过这一步。

---

## 6. API 申请地址

### 6.1 LLM (任意 OpenAI 兼容平台)

`config.yaml:llm` 段。推荐选择:

| 平台 | base_url | 申请地址 |
|---|---|---|
| **阿里云百炼** | `https://dashscope.aliyuncs.com/compatible-mode/v1` | https://bailian.console.aliyun.com/ |
| **OpenAI** | `https://api.openai.com/v1` | https://platform.openai.com/api-keys |
| **自建代理** | 你的代理地址 | 自定 |

任意 chat 模型都行(推荐 qwen-plus / gpt-4o-mini / deepseek-chat)。

### 6.2 aliyun DashScope (qwen_filetrans 必需)

`config.yaml:aliyun_dashscope` 段。

- **申请地址**: https://bailian.console.aliyun.com/
- **API key 控制台**: https://bailian.console.aliyun.com/api-key
- **支持的模型**: `qwen3-asr-flash-filetrans`(异步, 主路径) / `qwen3-asr-flash`(同步, fallback)

aliyun 平台用 `dashscope.aliyuncs.com` 这个域名(不是 `dashscope-intl.aliyuncs.com`),需要中国 region。

### 6.3 vlogdownloader (视频解析)

`config.yaml:vlogdownloader` 段。

- **平台**: https://pv.vlogdownloader.com/
- **API 文档**: https://pv.vlogdownloader.com/ 站内说明
- **价格**: 0.1 元/次, 10 元起充
- **token 申请**: 注册账号后从用户中心获取(一串 16+ 字符的字符串)

填到 `config.yaml: vlogdownloader.api_token`。

**注意**: `api_path_prefix: "/interface/pVbE/"` 是平台固定前缀(公开), 不要改。

---

## 7. 平台支持(9 大平台)

| 平台 | URL 形式 |
|---|---|
| B 站 | `bilibili.com/video/BV...` 或 `b23.tv/...` |
| 抖音 | `douyin.com/video/...` 或 `v.douyin.com/...` |
| YouTube | `youtube.com/watch?v=...` 或 `youtu.be/...` |
| X (Twitter) | `x.com/<user>/status/<id>` |
| TikTok | `tiktok.com/@<user>/video/...` |
| Vimeo | `vimeo.com/<id>` |
| Twitch | `twitch.tv/videos/<id>` / `clips.twitch.tv/...` |
| 小红书 | `xiaohongshu.com/explore/...` 或 `xhslink.com/...` |
| 微博 | `weibo.com/<id>` 或 `weibo.cn/...` |

所有平台都走 vlogdownloader(6.3 节)。

---

## 8. 项目结构

```
video-summary/
├── README.md                    # 本文件
├── LICENSE                      # MIT
├── config.example.yaml          # 配置示例(无真实 key)
├── config.yaml                  # 你的真实配置(自己填, 不进 git)
├── .env.example                 # 可选环境变量覆盖示例
├── .env                         # 可选环境变量覆盖(自己填, 不进 git)
├── .gitignore
├── scripts/
│   ├── pipeline_version.py      # v1.1.3 集中护栏常量
│   ├── config.py                # 配置加载(读 config.yaml + .env + env)
│   ├── dispatch.py              # 主入口, 4 步 pipeline
│   ├── vlogdownloader.py        # URL 解析 + 缓存 + deadline 校验
│   ├── asr_local.py             # 5 个 ASR 引擎实现
│   ├── summarize.py             # LLM 6 模块总结
│   ├── setup.py                 # 首次安装配置向导
│   ├── done_marker.py           # 写 done.json 通知主 agent
│   └── sop.md                   # 端到端 SOP 文档
└── references/
    └── prompts/
        └── summarize.md         # LLM 总结 prompt 模板
```

---

## 9. 故障排查

| 错码 / 现象 | 原因 | 处理 |
|---|---|---|
| `[pipeline] ❌ v1.1.3 写死` | 改了 ASR_ENGINE 默认值 | 改回 `qwen_filetrans` 或加 `--force-fallback` |
| `CONTENT_LENGTH_CHECK_FAILED` | CDN URL 过期 / 网络抖 | 自动 bust 重试(方案 4); 仍失败降级 cloud_dashscope |
| `InvalidApiKey` | aliyun / LLM key 失效 | 检查 config.yaml: aliyun_dashscope.api_key / llm.api_key |
| `ModuleNotFoundError: yaml` | PyYAML 没装 | `pip install PyYAML` |
| `ModuleNotFoundError: faster_whisper` | 没装 | `pip install faster-whisper imageio-ffmpeg` |
| B 站视频识别空 | vlogdownloader 余额用完 | 在 https://pv.vlogdownloader.com/ 充值 |
| B 站"无法解析" | vlogdownloader API key 失效 | 检查 config.yaml: vlogdownloader.api_token |

---

## 10. 进一步阅读

- `scripts/sop.md` — 端到端 SOP, 写死护栏 + fallback 决策表
- `scripts/pipeline_version.py` — `PIPELINE_VERSION` / `FALLBACK_ASR_ENGINES` / `CDN_BLOCKED_BY_QWEN_FILETRANS` 等集中常量
- `references/prompts/summarize.md` — LLM 总结 prompt 模板(可改)
- `config.example.yaml` — 所有配置字段说明(填到 `config.yaml`)

---

## 11. 版本历史

| 版本 | 日期 | 核心改动 |
|---|---|---|
| v1.0 | 2026-06-14 | 整段下 mp4 (200MB+) → 本地 ffmpeg 抽音 → 本地 ASR |
| v1.1 | 2026-07-02 | fetch_url 公网直链 → aliyun qwen_filetrans 服务端抽音 |
| v1.1.1 | 2026-07-06 | (已撤锁) 误判 B 站 Akamai 不兼容, 强拦截降级 cloud_dashscope |
| v1.1.2 | 2026-07-06 | 撤锁 v1.1.1, 重置 qwen_filetrans 主路径 |
| **v1.1.3** | **2026-07-06** | **加 URL 过期防御: 方案 1 cache deadline 校验 + 方案 4 dispatch Range 探测 + bust 重试** |

**严禁默默回退到任何旧版本**(`pipeline_version.py:PIPELINE_VERSION` 锁死, 改必须用户主动拍板)。

---

## 12. License

MIT — 见 [LICENSE](LICENSE)。