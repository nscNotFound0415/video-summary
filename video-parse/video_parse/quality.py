"""覆盖率与质量元数据。

历史事故教训(必须落成硬门禁/告警):
  * 占位文本(「未检测到音频文件,无法转写」)曾被当成正文入库 → 由 ``asr`` 模块拦截;
  * 音频尾/中段出现 >90 秒响亮语音缺口 → 这里给出 ``max_gap_sec`` 与 ``gaps`` 结构化字段。

口径说明(写进 result.json,避免下游误读):
  * ``ratio`` = 已覆盖时长 / 媒体时长,按「段与段之间的重叠取并集」估算;
  * ``max_gap_sec`` = 相邻段之间最大的空档,含开头(0 → 首段 start)与结尾(末段 end → 媒体时长)。
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: 覆盖缺口告警阈值(秒)
GAP_WARN_SEC = 30.0

#: 覆盖不足告警阈值(媒体时长 > 120s 时生效)
COVERAGE_LOW_RATIO = 0.90
COVERAGE_LOW_MIN_DURATION = 120.0


@dataclass
class Coverage:
    """覆盖统计。"""

    ratio: float = 0.0
    max_gap_sec: float = 0.0
    covered_sec: float = 0.0
    gaps: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "ratio": round(self.ratio, 4),
            "max_gap_sec": round(self.max_gap_sec, 2),
            "covered_sec": round(self.covered_sec, 2),
            "gaps": self.gaps,
            "ratio_basis": "已覆盖区间并集 / 媒体时长",
        }


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    clean = sorted((a, b) for a, b in intervals if b > a)
    merged: list[tuple[float, float]] = []
    for a, b in clean:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def compute_coverage(segments: list[dict], duration_sec: float) -> Coverage:
    """算覆盖率与最大空档。"""
    intervals: list[tuple[float, float]] = []
    for s in segments or []:
        try:
            a = float(s.get("start") or 0.0)
            b = float(s.get("end") or 0.0)
        except (TypeError, ValueError):
            continue
        if b > a:
            intervals.append((a, b))
    if not intervals:
        return Coverage(ratio=0.0, max_gap_sec=float(duration_sec or 0.0),
                        covered_sec=0.0, gaps=[])

    merged = _merge_intervals(intervals)
    covered = sum(b - a for a, b in merged)

    gaps: list[dict] = []
    prev_end = 0.0
    for a, b in merged:
        if a - prev_end > 0.5:
            gaps.append({"start": round(prev_end, 2), "end": round(a, 2),
                         "sec": round(a - prev_end, 2)})
        prev_end = max(prev_end, b)
    if duration_sec and duration_sec - prev_end > 0.5:
        gaps.append({"start": round(prev_end, 2), "end": round(duration_sec, 2),
                     "sec": round(duration_sec - prev_end, 2)})

    max_gap = max((g["sec"] for g in gaps), default=0.0)
    ratio = (covered / duration_sec) if duration_sec and duration_sec > 0 else 0.0
    return Coverage(ratio=min(1.0, ratio), max_gap_sec=max_gap,
                    covered_sec=covered, gaps=gaps)


def build_warnings(segments: list[dict], duration_sec: float, coverage: Coverage,
                   *, failed_chunks: int = 0, extra: list[str] | None = None) -> list[str]:
    """组装 warnings 列表。"""
    warns: list[str] = list(extra or [])

    if coverage.max_gap_sec > GAP_WARN_SEC:
        worst = max(coverage.gaps, key=lambda g: g["sec"]) if coverage.gaps else None
        if worst:
            warns.append(
                f"coverage_gap: 存在约 {worst['sec']:.1f} 秒未覆盖间隔"
                f"(位于 {worst['start']:.1f}s~{worst['end']:.1f}s)"
            )
        else:
            warns.append(f"coverage_gap: 存在约 {coverage.max_gap_sec:.1f} 秒未覆盖间隔")

    if duration_sec and duration_sec > COVERAGE_LOW_MIN_DURATION and coverage.ratio < COVERAGE_LOW_RATIO:
        warns.append(
            f"coverage_low: 媒体时长 {duration_sec:.0f}s,覆盖比仅 {coverage.ratio:.2f}"
            f"(低于 {COVERAGE_LOW_RATIO:.2f}),正文可能不完整"
        )

    if failed_chunks > 0:
        warns.append(f"asr_failed_chunks: 有 {failed_chunks} 个分片转写失败,对应时段内容缺失")

    if not segments:
        warns.append("empty_transcript: 没有解析出任何正文段落")

    return warns


def timestamp_precision(source_kind: str) -> str:
    """时间戳精度标注。

    原生字幕 → ``exact``;在线 ASR → ``approximate``
    (``asr_online`` 对长段做了按字数比例拆句,插值出来的时间轴不是精确锚点)。
    """
    return "exact" if source_kind == "native_subtitle" else "approximate"


def format_timestamp(seconds: float) -> str:
    """秒 → ``HH:MM:SS``。"""
    s = int(max(0.0, float(seconds or 0.0)))
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"
