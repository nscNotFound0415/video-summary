"""pipeline_version.py - video-summary v1.1.2 锁死护栏

启动历史:
  v1.0  (2026-06-14)  老版: 下整个 mp4(200MB+) → 本地 ffmpeg 抽音 → 本地 ASR
  v1.1  (2026-07-02)  修正版: 拿公网直链 → 阿里云 qwen_filetrans 服务端抽音
                      节省 200MB+ 下载 + 本地磁盘 I/O + 服务端转码
  v1.1.1(2026-07-06)  紧急补丁: B 站所有 CDN 节点(Akamai + cosov)实测都拒
                      qwen_filetrans(CONTENT_LENGTH_CHECK_FAILED), 临时默认改为
                      cloud_dashscope 本地抽音+切片
  v1.1.2(2026-07-06)  重置默认回到 qwen_filetrans(URL), 强制聚焦该引擎: B 站
                      也要走 qwen_filetrans, 不许偷懒到 cloud_dashscope(fallback
                      等级)。v1.1.2 的目标 = 找 qwen_filetrans 过 B 站的方法,
                      中间所有 CDN 不兼容的问题都必须从 qwen_filetrans 自己上解,
                      不允许用 cloud_dashscope / faster_whisper 等 fallback 绕过。

v1.1.2 改动事实(用户拍板, 用户原话 "先聚焦 qwen_filetrans"):
  ① DEFAULT_ASR_ENGINE = qwen_filetrans(回到 v1.1 默认)
  ② B 站 / akamaized.net / cosov 等不再加 CDN_BLOCKED_BY_QWEN_FILETRANS
     (白名单保持 v1.1 状态, 即 cosov ⚠️ 但默认仍走 qwen_filetrans 尝试)
  ③ FALLBACK_ASR_ENGINES 仍保留 (qwen_filetrans / cloud_dashscope / faster_whisper / funasr),
     但只在 qwen_filetrans 真出现技术错误时报, 不允许 dispatch 默认绕过
  ④ dispatch.py 的"URL 命中 blocked CDN 强制 cloud_dashscope"逻辑被移除;
     只有 qwen_filetrans 主动 FAILED 才走 fallback
  ⑤ dispatch.py 增加新参数 `--strict-qwen-filetrans`(默认开): 任何 fallback 触发前
     都先尝试 qwen_filetrans 完整等待直到 PENDING 状态耗尽, 然后才允许降级

已知 CDN 实测结论(2026-07-06):
  - upos-hz-mirrorakam.akamaized.net (B 站 Akamai 杭州)   ❌ CONTENT_LENGTH_CHECK_FAILED(待解)
  - upos-sz-mirrorcosov.bilivideo.com (B 站 cosov 深圳)   ❌ CONTENT_LENGTH_CHECK_FAILED(待解)
  - 其他平台(抖音/微博/小红书/YouTube/X 等 CDN)          ✅ qwen_filetrans 实测可用

v1.1.2 待解决(本次会话要解):
  - 找到 qwen_filetrans 能过 B 站 Akamai + cosov 的方法
  - 候选: ① aliyun filetrans 是否接受 headers 参数(模拟浏览器 Range) ② 中转代理方案
       ③ 让 aliyun 通过 OSS 间接访问 B 站 ④ qwen-filetrans 模型是否还有别的子参数
"""

# 2026-07-06 v1.1.2 写死(用户原话: "先聚焦 qwen_filetrans, B 站也优先 qwen_filetrans")
# 唯一允许修改的方式: 用户在 MEMORY.md / SOUL.md 显式说明 + 修改 __version__ 字段
# 严禁: 静默回滚到 v1.0 / v1.1 / v1.1.1(任何默认 cloud_dashscope 的版本)
PIPELINE_VERSION = "v1.1.3"
PIPELINE_LOCKED_AT = "2026-07-06"
PIPELINE_LOCKED_BY = "用户原话: 「方案 1 + 方案 4 组合」"
PIPELINE_VERSION_NOTES = (
    "v1.1.2 → v1.1.3 加 URL 过期防御: 方案 1 cache deadline 校验 + 方案 4 dispatch 调度前 Range 探测 + bust 重试"
)

# 2026-07-03 补钉: 4 个写死的 SOP(代码 pipeline + 沉淀询问 + 总结附件 + 端到端)
# 详见 scripts/sop.md
SOP_VERSION = "sop.v1"  # 与 pipeline_version 互不干扰, 独立记号
SOP_LOCKED_AT = "2026-07-03"

# 流程 2: 沉淀询问护栏(沉询问一律纯文字,严禁飞书卡片)
SINK_PROMPT_FORMAT = "text"   # 只允许 text,不允许 feishu_ask_user_question
SINK_PROMPT_OPTIONS = ("a", "b", "c")  # (a) 沉淀 (b) 不沉淀 (c) 先看报告

# 流程 3: 总结附件护栏(.md 必发,严禁卡片/云文档)
REPORT_DELIVERY_FORMAT = "md_attachment"  # 只允许 .md 源文件附件
REPORT_DELIVERY_CHANNEL = "feishu_dm"     # 只允许飞书 DM
REPORT_DELIVERY_ORDER = "attachment_first_then_ask_sink"  # 先发附件再问沉淀

# 流程 4: 端到端路径(主 agent 不派 subagent)
EXECUTION_PATH = "main_agent_only"  # 不允许 subagent
# 实际路径通过 config.yaml / env 配置, 详见 config.py:PathsConfig
# 这些常量只作为 fallback glob pattern
DONE_FILE_GLOB = "./*.video-summary-done/*.json"   # 路径在 config.yaml: paths.done
REPORT_GLOB = "./*.outputs/*.md"                    # 路径在 config.yaml: paths.outputs

# 写死的不变参数(锁死的常量,改这些值等于把 pipeline 退回 v1.0/v1.1/v1.1.1)
# v1.1.2 改动: DEFAULT_ASR_ENGINE 重置回 qwen_filetrans
DEFAULT_ASR_ENGINE = "qwen_filetrans"
DEFAULT_DOWNLOADS_RETENTION = False     # 解析完默认清理(不再保留 mp4)
MIN_DISK_PER_VIDEO_BYTES = 0           # 期望: 一条视频 0 字节落盘(只有 cache)

# 已知 CDN 白名单(v1.1.2 重置 — v1.1 状态)
CDN_ALLOWLIST = {
    "akamaized.net": "Akamai 全球 CDN, 历史 v1.1 备注可用, v1.1.1 实测拒接 - 等 v1.1.2 解决",
    "bilivideo.com": "B 站自建 cosov CDN, 实测 CONTENT_LENGTH_CHECK_FAILED ⚠️ - 等 v1.1.2 解决",
}

# 已知 ASR fallback 引擎(只在 qwen_filetrans 失败时降级, 严禁无脑换)
FALLBACK_ASR_ENGINES = ("cloud_dashscope", "faster_whisper", "funasr")

# 这些 CDN qwen_filetrans 已知拒接(待 v1.1.2 解决, 暂时保留作 warning 用)
# v1.1.2 调整: 不再在 dispatch.py 做"命中就跳过 qwen_filetrans"的硬拦截
# 只对显式 CDN blocked 做日志 warning, qwen_filetrans 该跑就跑, 该错才错
CDN_BLOCKED_BY_QWEN_FILETRANS = (
    "bilivideo.com",   # B 站自建 cosov CDN (CONTENT_LENGTH_CHECK_FAILED / FILE_DOWNLOAD_FAILED)
    "akamaized.net",   # B 站 Akamai CDN (CONTENT_LENGTH_CHECK_FAILED)
    "cosov",           # 备用子串匹配
)
# 当 qwen_filetrans 返回以下错码之一, 才允许自动降级
QWEN_FILETRANS_AUTO_FALLBACK_ERROR_CODES = (
    "CONTENT_LENGTH_CHECK_FAILED",
    "FILE_DOWNLOAD_FAILED",
    "UNSUPPORTED_CONTENT_TYPE",
)


def assert_v1_1_invariants(engine: str, expected_engine: str = DEFAULT_ASR_ENGINE) -> None:
    """dispatch.py 启动时调用, 确保 pipeline 走 v1.1 主路径

    Raises:
        RuntimeError: 任何违规修改时 throw
    """
    if engine != expected_engine:
        raise RuntimeError(
            f"[pipeline] ❌ v1.1 写死: 当前 ASR_ENGINE='{engine}',"
            f"必须为 '{expected_engine}'。"
            f"如需临时降级到 {FALLBACK_ASR_ENGINES}, 在 dispatcher 里显式判断失败率后降级, 不允许默认走。"
            f"Pipeline 版本锁: {PIPELINE_VERSION} (锁定时间 {PIPELINE_LOCKED_AT})"
        )


def get_pipeline_banner() -> str:
    """返回 pipeline 版本横幅, dispatch.py 启动时打印"""
    return (
        f"\n{'='*60}\n"
        f"  video-summary {PIPELINE_VERSION} (locked @ {PIPELINE_LOCKED_AT})\n"
        f"  锁死项: ASR 默认 qwen_filetrans(URL) — 不许降级, 必须解 B 站\n"
        f"  允许 fallback: {FALLBACK_ASR_ENGINES} (仅在 qwen_filetrans 失败时)\n"
        f"  缓存防过期: 方案 1 (URL deadline) + 方案 4 (Range 探测 + bust 重试)\n"
        f"{'='*60}\n"
    )
