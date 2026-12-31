"""产物落盘 —— result.json / transcript.md / segments.json / summary.md。

**绝不写 Vault**:本模块只往本次运行的输出目录写,不碰 ``obsidian/`` 或任何
Vault 目录,也不在任何 git 仓库工作区里制造垃圾。
"""
from __future__ import annotations

import json
from pathlib import Path

from .quality import format_timestamp

#: 阅读段合并目标窗口(秒):相邻极短句合并成 15~30 秒的阅读段
MERGE_TARGET_SEC = 30.0
MERGE_MIN_SEC = 15.0


def write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def merge_for_reading(segments: list[dict]) -> list[dict]:
    """把相邻极短句合并成 15~30 秒的阅读段(仅用于 transcript.md)。

    ``segments.json`` 里的原始逐段**保持不变**。
    """
    out: list[dict] = []
    for s in segments or []:
        try:
            start = float(s.get("start") or 0.0)
            end = float(s.get("end") or 0.0)
        except (TypeError, ValueError):
            continue
        text = str(s.get("text") or "").strip()
        if not text:
            continue
        if out:
            prev = out[-1]
            span = end - prev["start"]
            if (span <= MERGE_TARGET_SEC and
                    prev["end"] - prev["start"] < MERGE_MIN_SEC):
                prev["end"] = max(prev["end"], end)
                prev["text"] = prev["text"] + text
                continue
        out.append({"start": start, "end": end, "text": text})
    return out


def render_transcript_md(result: dict) -> str:
    """渲染 ``transcript.md``。

    开头是来源说明(标题 / 来源 / 时长 / 来源类型 / ASR 供应商 / 时间戳精度),
    正文是带 ``[HH:MM:SS]`` 的分段。
    """
    lines: list[str] = []
    title = result.get("title") or "(无标题)"
    lines.append(f"# {title}")
    lines.append("")
    lines.append("## 来源说明")
    lines.append("")
    lines.append(f"- 来源: {result.get('source_url') or result.get('input') or '(本地文件)'}")
    lines.append(f"- 平台: {result.get('platform') or 'local'}")
    lines.append(f"- 时长: {_fmt_dur(result.get('duration_sec'))}")
    lines.append(f"- 来源类型: `{result.get('source_kind')}`"
                 + ("(B站原生字幕)" if result.get("source_kind") == "native_subtitle"
                    else "(在线 ASR 转写)"))
    if result.get("source_kind") == "native_subtitle":
        lines.append(f"- 字幕语言: {result.get('subtitle_lang') or 'zh'}")
    else:
        lines.append(f"- ASR 供应商: {result.get('asr_provider') or '(未记录)'}")
    precision = result.get("timestamp_precision") or "approximate"
    if precision == "exact":
        lines.append("- 时间戳精度: `exact`(原生字幕锚点)")
    else:
        lines.append("- 时间戳精度: `approximate`(在线 ASR 插值估算,不要当作逐字精确锚点)")
    cov = result.get("coverage") or {}
    if cov:
        lines.append(f"- 覆盖率: {float(cov.get('ratio') or 0):.2f}"
                     f"(最大空档 {float(cov.get('max_gap_sec') or 0):.1f}s)")
    lines.append(f"- 段落数: {result.get('segment_count')} / 字数: {result.get('char_count')}")
    if result.get("warnings"):
        lines.append("- 质量提示:")
        for w in result["warnings"]:
            lines.append(f"  - {w}")
    lines.append("")
    lines.append("## 逐字稿")
    lines.append("")

    segments = result.get("segments") or []
    for seg in merge_for_reading(segments):
        ts = format_timestamp(seg["start"])
        lines.append(f"[{ts}] {seg['text']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _fmt_dur(seconds) -> str:
    try:
        s = int(float(seconds or 0))
    except (TypeError, ValueError):
        return "(未知)"
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def write_transcript(out_dir: Path, result: dict) -> Path:
    path = Path(out_dir) / "transcript.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_transcript_md(result), encoding="utf-8")
    return path


def write_segments(out_dir: Path, result: dict) -> Path:
    path = Path(out_dir) / "segments.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {
        "canonical_id": result.get("canonical_id"),
        "idempotency_key": result.get("idempotency_key"),
        "title": result.get("title"),
        "source_kind": result.get("source_kind"),
        "timestamp_precision": result.get("timestamp_precision"),
        "duration_sec": result.get("duration_sec"),
        "segment_count": result.get("segment_count"),
        "char_count": result.get("char_count"),
        "coverage": result.get("coverage"),
        "asr_provider": result.get("asr_provider"),
        "trusted_ranges": result.get("trusted_ranges"),
        "generated_at": result.get("generated_at"),
    }
    payload = {"segments": result.get("segments") or [], "meta": meta}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def write_summary(out_dir: Path, summary_text: str) -> Path:
    path = Path(out_dir) / "summary.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(summary_text.rstrip() + "\n", encoding="utf-8")
    return path


def write_run_log(out_dir: Path, lines: list[str]) -> Path:
    path = Path(out_dir) / "run.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path
