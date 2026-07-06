"""summarize.py - 调 LLM 生成 6 模块总结 → 写单份 markdown

入口:
    summarize_markdown(subtitle_md: str, *, source_url: str = "") -> dict

返回:
    {"path": Path, "title": str, "content": str}

CLI:
    python summarize.py --subtitle PATH [--source-url URL] [--output-dir DIR]
"""
from __future__ import annotations
import argparse
import datetime as dt
import hashlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from .config import CONFIG
except ImportError:
    from config import CONFIG


def _load_prompt() -> str:
    p = Path(__file__).resolve().parent.parent / "references" / "prompts" / "summarize.md"
    return p.read_text(encoding="utf-8")


def _slugify(s: str, max_len: int = 30) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff\-]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s[:max_len] or "untitled"


def _short_hash(s: str, n: int = 4) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:n]


def _strip_thinking(text: str) -> str:
    """剥离 <think>/<thinking> 思考块(MiniMax-M3 / Claude / GPT 都可能产生)"""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = re.sub(r"<thinking>.*?</thinking>", "", text, flags=re.DOTALL)
    text = re.sub(r"<think>.*$", "", text, flags=re.DOTALL)
    return text.strip()


def summarize_markdown(subtitle_md: str, *, source_url: str = "",
                       output_dir: Path = None) -> dict:
    """调 LLM 生成 6 模块总结 → 写到 <output_dir>/<date>__<slug>__<hash>.md

    Args:
        subtitle_md: 字幕文本(可以是 raw subtitle 或 build_subtitle_md 构造的 MD)
        source_url:  原始视频 URL(用于文件名 slug fallback)
        output_dir:  覆盖 CONFIG.paths.outputs (实际 = paths.abs(paths.outputs))

    Returns:
        {"path": Path, "title": str, "content": str}
    """
    out_dir = Path(output_dir) if output_dir else CONFIG.paths.abs(CONFIG.paths.outputs)
    out_dir.mkdir(parents=True, exist_ok=True)

    system = "你是专业的视频内容分析师,严格按照模板输出结构化中文总结。"
    user = _load_prompt() + "\n\n---\n\n## 输入字幕\n\n" + subtitle_md

    raw = CONFIG.llm.chat(system, user, temperature=0.3)
    content = _strip_thinking(raw)

    # 文件名: 从内容首行 # 标题派生;fallback URL/untitled
    title_match = re.search(r"^#\s+(.+?)$", content, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else ""
    slug = _slugify(title or source_url or "untitled")
    date_str = dt.date.today().isoformat()
    h = _short_hash(content + date_str)
    fname = f"{date_str}__{slug}__{h}.md"
    out_path = out_dir / fname
    out_path.write_text(content, encoding="utf-8")

    return {"path": out_path, "title": title, "content": content}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="video-summary summarize")
    ap.add_argument("--subtitle", required=True, help="字幕 MD 文件路径")
    ap.add_argument("--source-url", default="")
    ap.add_argument("--output-dir", default=None)
    args = ap.parse_args()
    sub = Path(args.subtitle).read_text(encoding="utf-8")
    out_dir = Path(args.output_dir).resolve() if args.output_dir else None
    r = summarize_markdown(sub, source_url=args.source_url, output_dir=out_dir)
    print(f"OK: {r['path']}")
    print(f"Title: {r['title']}")