"""可选摘要 —— 通用模板,面向信息提取,长文 map-reduce。

Prompt 设计原则:
  * **通用**:不绑定任何特定 UP 主 / 课程 / 主题,不要课程模板、不要 prompt 骨架标题;
  * **忠实**:原文没有的事实不许编;关键数字、结论、时间节点、重要原话要保留;
  * **简洁**:输出 Markdown 正文,「核心要点」+「按内容脉络展开」两段就够。

失败隔离:摘要失败**不影响逐字稿成功** —— 主 status 仍是 ``succeeded``、退出码仍是 0,
只把 ``summary_status`` 置为 ``failed`` 并记 warning。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

#: 超过这个字数就按块 map-reduce
MAP_REDUCE_THRESHOLD = 22000
#: 单块提炼的目标字数
CHUNK_CHARS = 15000
#: 单块提炼的 max_tokens
CHUNK_MAX_TOKENS = 8192
#: 终稿 max_tokens
FINAL_MAX_TOKENS = 16384

DEFAULT_SUMMARY_MODEL = "MiniMax-M3.1-Flash"
DEFAULT_SUMMARY_BASE_URL = "https://api.minimaxi.com/v1"

SYSTEM_PROMPT = (
    "你是一个严谨的信息提炼助手。用户会给你一段视频/音频的逐字稿(含时间戳)。"
    "请忠实于原文做信息提炼,不要编造原文没有的事实、数字或结论。"
    "保留关键数字、结论、时间节点与重要原话;不确定的地方明确写「原文未提及」。"
    "输出 Markdown 正文,先用「## 核心要点」列 3~8 条要点,"
    "再用「## 内容脉络」按原文顺序展开(分段叙述,保留时间戳线索)。"
    "不要输出任何 prompt 骨架、任务说明或自评。"
)

REDUCE_SYSTEM_PROMPT = (
    "你正在合并多段视频/音频的逐字稿提炼结果。"
    "请去重、合并、排序,保留所有关键数字、结论与重要原话,不要编造。"
    "输出 Markdown 正文:「## 核心要点」+「## 内容脉络」。"
)


class SummaryError(RuntimeError):
    """摘要失败(不致命)。"""


def discover_minimax_key() -> str:
    """从 ZCode provider 配置里发现 MiniMax key(与 ``asr_online`` 同源)。"""
    env_key = (os.environ.get("MINIMAX_API_KEY") or "").strip()
    if env_key:
        return env_key
    cfg_path = Path(
        os.environ.get("ZCODE_PROVIDER_CONFIG")
        or (Path.home() / ".zcode" / "v2" / "provider_config.json")
    )
    if not cfg_path.exists():
        return ""
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        rules = (cfg.get("config", {})
                     .get("providerConfigRules", {})
                     .get("providerRules", []))
    except Exception:
        return ""
    for r in rules:
        pid = str(r.get("providerId") or "").lower()
        if "minimax" not in pid and "minimaxi" not in pid:
            continue
        key = (((r.get("config") or {}).get("access") or {}).get("apiKey") or "").strip()
        if key:
            return key
    return ""


def _chat(base_url: str, api_key: str, model: str, system: str, user: str,
          *, max_tokens: int, timeout: int = 300) -> str:
    """调 OpenAI 兼容 ``/chat/completions``(纯标准库)。"""
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + (api_key or "no-key")},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:400]
        raise SummaryError(f"摘要模型返回 HTTP {e.code}: {body}") from e
    except urllib.error.URLError as e:
        raise SummaryError(f"摘要模型连接失败: {e}") from e
    except Exception as e:  # noqa: BLE001
        raise SummaryError(f"摘要模型调用失败: {e}") from e

    try:
        content = data["choices"][0]["message"]["content"]
    except Exception as e:  # noqa: BLE001
        raise SummaryError(f"摘要模型返回结构异常: {str(data)[:200]}") from e
    if not isinstance(content, str) or not content.strip():
        raise SummaryError("摘要模型返回空内容")
    return content.strip()


def _strip_think(text: str) -> str:
    """剥掉 ``<think>`` 思考块(MiniMax / Claude 倾向)。"""
    import re
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def split_chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """按 ~``size`` 字在换行/句号边界切块。"""
    if len(text) <= size:
        return [text]
    chunks: list[str] = []
    buf: list[str] = []
    size_now = 0
    for line in text.splitlines(keepends=True):
        buf.append(line)
        size_now += len(line)
        if size_now >= size:
            chunks.append("".join(buf))
            buf = []
            size_now = 0
    if buf:
        chunks.append("".join(buf))
    return [c for c in chunks if c.strip()]


def summarize_transcript(segments: list[dict], *, model: str | None = None,
                         base_url: str | None = None, api_key: str | None = None,
                         timeout: int = 300) -> str:
    """生成摘要。失败抛 :class:`SummaryError`。"""
    model = model or DEFAULT_SUMMARY_MODEL
    base_url = base_url or DEFAULT_SUMMARY_BASE_URL
    key = api_key if api_key is not None else discover_minimax_key()
    if not key:
        raise SummaryError("找不到 MiniMax API key(查 ~/.zcode/v2/provider_config.json)")

    body = "\n".join(
        f"[{int(s.get('start') or 0) // 60:02d}:{int(s.get('start') or 0) % 60:02d}] {s.get('text')}"
        for s in segments or []
    )
    if not body.strip():
        raise SummaryError("逐字稿为空,无法摘要")

    if len(body) <= MAP_REDUCE_THRESHOLD:
        try:
            return _strip_think(_chat(base_url, key, model, SYSTEM_PROMPT,
                                      _user_prompt(body), max_tokens=FINAL_MAX_TOKENS,
                                      timeout=timeout))
        except SummaryError as e:
            # 被拒 / 参数不合适 → 降档重试一次
            try:
                return _strip_think(_chat(base_url, key, model, SYSTEM_PROMPT,
                                          _user_prompt(body), max_tokens=CHUNK_MAX_TOKENS,
                                          timeout=timeout))
            except SummaryError:
                raise e

    # 长文 map-reduce
    chunks = split_chunks(body)
    partials: list[str] = []
    for i, chunk in enumerate(chunks, 1):
        prompt = _user_prompt(chunk) + f"\n\n(这是第 {i}/{len(chunks)} 段,请只提炼本段要点。)"
        try:
            partials.append(_strip_think(_chat(base_url, key, model, SYSTEM_PROMPT, prompt,
                                               max_tokens=CHUNK_MAX_TOKENS, timeout=timeout)))
        except SummaryError as e:
            raise SummaryError(f"第 {i}/{len(chunks)} 段提炼失败: {e}") from e

    merged = "\n\n".join(f"### 第 {i} 段要点\n{p}" for i, p in enumerate(partials, 1))
    return _strip_think(_chat(base_url, key, model, REDUCE_SYSTEM_PROMPT,
                              _user_prompt(merged), max_tokens=FINAL_MAX_TOKENS,
                              timeout=timeout))


def _user_prompt(body: str) -> str:
    return f"以下是逐字稿,请据此提炼:\n\n{body}"
