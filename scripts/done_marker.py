"""done_marker.py - video-summary 跑完后,生成 done.json 供主 agent 读取

主 agent 拿到 done.json 后:
1. 用 message tool 发 .md 源文件附件 + 简短文案到飞书 DM
2. 再发一条沉淀询问短卡片(「✅ 沉淀 / ❌ 跳过」按钮)
3. 用户按按钮 → 主 agent 调 habao_sink.py 沉淀

done.json schema:
{
  "status": "ok" | "error",
  "report_path": "/path/to/report.md",      # 总结产物
  "title": "视频标题",                        # 用于文案/沉淀命名
  "source_url": "原始视频URL",
  "stats": {                                # ASR/总结 跑出来的统计
    "asr_engine": "qwen_filetrans",
    "asr_seconds": 65,
    "segments": 166,
    "chars": 7951,
    "words": 7232,
    "llm_model": "MiniMax-M3"
  },
  "done_at": "2026-07-02T15:40:00+08:00"
}
"""
from __future__ import annotations
import datetime as dt
import json
from pathlib import Path


def write_done_marker(
    *,
    report_path: Path,
    title: str,
    source_url: str = "",
    stats: dict | None = None,
    status: str = "ok",
    marker_dir: Path | None = None,
) -> Path:
    """写 done.json,返回文件路径

    Args:
        report_path: 总结 MD 文件路径
        title: 视频标题(用于沉淀命名)
        source_url: 原始 URL
        stats: ASR/LLM 跑出来的统计(可空)
        status: ok / error
        marker_dir: 覆盖默认 marker 目录(默认 config.yaml paths.done, 相对 skill 根目录)

    Returns:
        done.json 路径
    """
    if marker_dir is None:
        # 从 CONFIG 拿, 避免硬编码任何路径
        # 必须 install 时填 config.yaml: paths.done
        try:
            from config import CONFIG
            marker_dir = CONFIG.paths.abs(CONFIG.paths.done)
        except Exception as e:
            raise RuntimeError(
                "done_marker 无法加载 config.yaml paths.done, "
                "请复制 config.example.yaml 为 config.yaml 后填 paths.done"
            ) from e
    marker_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "status": status,
        "report_path": str(report_path),
        "title": title,
        "source_url": source_url,
        "stats": stats or {},
        "done_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }

    # 文件名: 用时间戳避免冲突
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out = marker_dir / f"{ts}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def list_pending_markers(marker_dir: Path | None = None) -> list[Path]:
    """列出所有未消费的 done.json(主 agent 启动时调用)"""
    if marker_dir is None:
        try:
            from config import CONFIG
            marker_dir = CONFIG.paths.abs(CONFIG.paths.done)
        except Exception:
            return []
    if not marker_dir.exists():
        return []
    return sorted(marker_dir.glob("*.json"))


if __name__ == "__main__":
    # 自测
    p = write_done_marker(
        report_path=Path("/tmp/test.md"),
        title="测试视频",
        source_url="https://www.bilibili.com/video/BVxxx",
        stats={"asr_seconds": 65, "segments": 166, "chars": 7951, "words": 7232},
    )
    print(f"Written: {p}")
    print(p.read_text(encoding="utf-8"))