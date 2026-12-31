"""命令行入口 —— stdout 契约是本模块的第一要务。

契约:
  * 默认:stdout **只输出一个 JSON 对象**(回执 receipt),不含逐字稿正文;
  * ``--stdout``:输出完整 ``result.json``(含全部 segments),仍是纯 JSON;
  * ``--pretty``:缩进美化(仍是纯 JSON);
  * 日志/诊断一律去 stderr 或 ``run.log``,**绝不允许**横幅混进 stdout。

退出码见 README / SKILL.md 的对照表。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .api import VERSION, transcribe

#: 回执里保留的顶层字段顺序
RECEIPT_FIELDS = (
    "status", "exit_code", "error_code", "cache_hit", "input", "canonical_id",
    "idempotency_key", "source_kind", "title", "platform", "duration_sec",
    "segment_count", "char_count", "asr_provider", "timestamp_precision",
    "coverage", "summary_status", "files", "warnings", "elapsed_sec", "detail",
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="video-parse",
        description="把视频/音频解析成带时间戳的全文逐字稿(可选 AI 摘要)。",
        epilog=("支持:B站视频链接/BV号/b23短链/分享文案,或本地音视频文件"
                "(.mp4/.mkv/.mov/.webm/.flv/.ts/.m4v/.avi/.mp3/.wav/.m4a/.flac/.ogg/.opus/.aac)。"
                "退出码:0 成功 / 2 参数错 / 3 B站风控或需登录 / 4 平台不支持 / "
                "5 充电专属无权益 / 6 音轨或 ASR 失败。"),
    )
    p.add_argument("source", help="B站链接/BV号/分享文案,或本地音视频文件路径")
    p.add_argument("--out", dest="out", default=None,
                   help="产物目录(默认 ~/.local/share/video-parse/runs/<key>/)")
    p.add_argument("--summary", action="store_true", help="额外产出 summary.md 与 result.json['summary']")
    p.add_argument("--summary-model", dest="summary_model", default=None,
                   help="摘要模型(默认 MiniMax-M3.1-Flash)")
    p.add_argument("--summary-base-url", dest="summary_base_url", default=None,
                   help="摘要模型端点覆盖(默认 https://api.minimaxi.com/v1)")
    p.add_argument("--summary-api-key", dest="summary_api_key", default=None,
                   help="摘要模型 API key 覆盖(默认自动发现)")
    p.add_argument("--asr-provider", dest="asr_provider", default="auto",
                   choices=("auto", "minimax", "gemini"),
                   help="在线 ASR 通道(默认 auto: MiniMax → Gemini)")
    p.add_argument("--no-cache", dest="no_cache", action="store_true",
                   help="忽略缓存,强制重跑")
    p.add_argument("--keep-audio", dest="keep_audio", action="store_true",
                   help="保留下载的临时音轨(默认任务成功后清理)")
    p.add_argument("--stdout", dest="full_stdout", action="store_true",
                   help="把完整 result.json(含 segments)打到 stdout")
    p.add_argument("--pretty", dest="pretty", action="store_true",
                   help="stdout JSON 缩进美化")
    p.add_argument("--version", action="version", version=f"video-parse {VERSION}")
    return p


def _receipt(result: dict) -> dict:
    """裁出回执(不含 segments / summary 正文)。"""
    out = {k: result.get(k) for k in RECEIPT_FIELDS}
    if result.get("summary_error"):
        out["summary_error"] = result["summary_error"]
    if result.get("asr_attempts"):
        out["asr_attempts"] = result["asr_attempts"]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    result = transcribe(
        args.source,
        out_dir=args.out,
        summary=args.summary,
        summary_model=args.summary_model,
        asr_provider=args.asr_provider,
        no_cache=args.no_cache,
        keep_audio=args.keep_audio,
        summary_base_url=args.summary_base_url,
        summary_api_key=args.summary_api_key,
    )

    payload = result if args.full_stdout else _receipt(result)
    text = json.dumps(payload, ensure_ascii=False,
                      indent=2 if args.pretty else None, sort_keys=False)
    sys.stdout.write(text + "\n")
    sys.stdout.flush()

    exit_code = int(result.get("exit_code") or 0)
    if exit_code != 0:
        detail = result.get("detail") or result.get("error_code") or ""
        sys.stderr.write(f"[video-parse] {result.get('status')}: {detail}\n")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
