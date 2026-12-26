"""AI clip recommendation windowing, prompting, parsing, and deduplication."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

from vtuber_clip_studio.models.candidate import (
    CandidateScores,
    CandidatesFile,
    ClipCandidate,
)
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.models.transcript import FullTranscript, TranscriptSegment
from vtuber_clip_studio.services.ai_client import AIClient
from vtuber_clip_studio.services.errors import TaskCancelledError
from vtuber_clip_studio.utils.timecode import format_hms, parse_timecode

ProgressCallback = Callable[[int, str], None]
LogCallback = Callable[[str], None]

_RECOMMEND_SYSTEM_PROMPT = """你是一位资深的 Vtuber 英文直播切片策划。
请阅读提供的英文直播转录片段（带时间戳），找出最值得剪辑成独立切片的精彩片段。

评判维度（每项 0~10 分）：
1. funniness: 趣味性、笑点、节目效果、反应强烈程度
2. story_completeness: 故事完整性（有起因、经过、结果或包袱）
3. standalone_clarity: 独立理解性（不看整场直播也能听懂）
4. clippability: 可剪辑性（起止清晰、时长合适，建议 20 秒到 4 分钟）

输出要求：
- 严格返回 JSON 对象，格式如下：
{
  "clips": [
    {
      "title": "简短有吸引力的中文标题",
      "start_sec": 120.5,
      "end_sec": 215.0,
      "summary": "2~3句中文内容概要",
      "reason": "中文推荐理由",
      "scores": {
        "funniness": 8.5,
        "story_completeness": 8.0,
        "standalone_clarity": 9.0,
        "clippability": 8.5,
        "overall": 8.5
      }
    }
  ]
}
- 时间戳必须基于输入转录中的真实秒数，不能编造不存在的内容。
- 如果本时间窗口内没有值得剪辑的片段，返回 {"clips": []}。
"""


@dataclass
class TranscriptWindow:
    index: int
    start_sec: float
    end_sec: float
    segments: list[TranscriptSegment]

    def render_text(self) -> str:
        lines: list[str] = []
        for seg in self.segments:
            lines.append(
                f"[{seg.start:.1f}s - {seg.end:.1f}s | {format_hms(seg.start)}] {seg.text.strip()}"
            )
        return "\n".join(lines)


def build_transcript_windows(
    segments: list[TranscriptSegment],
    window_sec: float = 300.0,
    overlap_sec: float = 30.0,
) -> list[TranscriptWindow]:
    """Split transcript segments into overlapping time windows."""
    if not segments:
        return []
    win = max(60.0, float(window_sec))
    overlap = max(0.0, min(float(overlap_sec), win * 0.5))
    step = win - overlap

    first_start = min(seg.start for seg in segments)
    last_end = max(seg.end for seg in segments)

    windows: list[TranscriptWindow] = []
    cur_start = first_start
    idx = 1
    while cur_start <= last_end:
        cur_end = cur_start + win
        chunk = [s for s in segments if s.end > cur_start and s.start < cur_end]
        if chunk:
            windows.append(
                TranscriptWindow(
                    index=idx,
                    start_sec=cur_start,
                    end_sec=min(cur_end, last_end),
                    segments=chunk,
                )
            )
            idx += 1
        if cur_end >= last_end:
            break
        cur_start += step
    return windows


def extract_transcript_excerpt(
    segments: list[TranscriptSegment],
    start_sec: float,
    end_sec: float,
) -> str:
    """Extract formatted original transcript lines overlapping ``[start_sec, end_sec]``."""
    lines: list[str] = []
    for seg in segments:
        if seg.end >= start_sec and seg.start <= end_sec:
            lines.append(f"[{format_hms(seg.start)}] {seg.text.strip()}")
    return "\n".join(lines)


def _parse_sec(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return parse_timecode(str(val))
    except ValueError:
        return None


def parse_window_recommendations(payload: Any) -> list[ClipCandidate]:
    """Parse raw AI JSON output into :class:`ClipCandidate` objects."""
    raw_items: list[Any] = []
    if isinstance(payload, dict):
        for key in ("clips", "candidates", "recommendations", "items"):
            if isinstance(payload.get(key), list):
                raw_items = payload[key]
                break
    elif isinstance(payload, list):
        raw_items = payload

    parsed: list[ClipCandidate] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        start = _parse_sec(item.get("start_sec", item.get("start")))
        end = _parse_sec(item.get("end_sec", item.get("end")))
        if start is None or end is None or end <= start:
            continue
        title = str(item.get("title") or "精彩片段").strip()
        summary = str(item.get("summary") or "").strip()
        reason = str(item.get("reason") or "").strip()
        scores = CandidateScores.from_dict(item.get("scores"))
        parsed.append(
            ClipCandidate(
                id="cand_tmp",
                title=title,
                start_sec=start,
                end_sec=end,
                summary=summary,
                reason=reason,
                scores=scores,
                status="pending",
            )
        )
    return parsed


def deduplicate_candidates(
    candidates: list[ClipCandidate],
    *,
    video_duration: float | None = None,
    overlap_threshold: float = 0.5,
    min_duration_sec: float = 10.0,
) -> list[ClipCandidate]:
    """Clamp, filter, merge overlapping recommendations, and assign stable IDs."""
    valid: list[ClipCandidate] = []
    for cand in candidates:
        start = max(0.0, float(cand.start_sec))
        end = float(cand.end_sec)
        if video_duration and video_duration > 0:
            end = min(end, float(video_duration))
        if end - start < min_duration_sec:
            continue
        valid.append(
            ClipCandidate(
                id=cand.id,
                title=cand.title,
                start_sec=start,
                end_sec=end,
                summary=cand.summary,
                reason=cand.reason,
                scores=cand.scores,
                transcript_excerpt=cand.transcript_excerpt,
                status=cand.status,
                clip_id=cand.clip_id,
            )
        )

    valid.sort(key=lambda c: (c.start_sec, -c.scores.overall))
    merged: list[ClipCandidate] = []

    for cand in valid:
        merged_into_existing = False
        for idx, existing in enumerate(merged):
            overlap = min(existing.end_sec, cand.end_sec) - max(existing.start_sec, cand.start_sec)
            if overlap <= 0:
                continue
            shorter = min(existing.duration_sec, cand.duration_sec)
            if shorter <= 0:
                continue
            if overlap / shorter >= overlap_threshold:
                # Keep the higher-scored metadata and span (bounded union up to 360s)
                winner = cand if cand.scores.overall > existing.scores.overall else existing
                union_start = min(existing.start_sec, cand.start_sec)
                union_end = max(existing.end_sec, cand.end_sec)
                if union_end - union_start <= 360.0:
                    new_start, new_end = union_start, union_end
                else:
                    new_start, new_end = winner.start_sec, winner.end_sec
                merged[idx] = ClipCandidate(
                    id=existing.id,
                    title=winner.title,
                    start_sec=new_start,
                    end_sec=new_end,
                    summary=winner.summary,
                    reason=winner.reason,
                    scores=winner.scores,
                    status=existing.status if existing.status != "pending" else winner.status,
                    clip_id=existing.clip_id or winner.clip_id,
                )
                merged_into_existing = True
                break
        if not merged_into_existing:
            merged.append(cand)

    merged.sort(key=lambda c: c.start_sec)
    for idx, cand in enumerate(merged, start=1):
        cand.id = f"cand_{idx:03d}"
    return merged


def analyze_transcript_for_clips(
    transcript: FullTranscript,
    settings: AppSettings,
    *,
    window_minutes: int | None = None,
    ai_client: AIClient | None = None,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> CandidatesFile:
    """Analyze a full transcript in ~5-minute overlapping windows using AI."""
    win_min = max(1, int(window_minutes or settings.recommend_window_minutes or 5))
    overlap_sec = max(0, int(settings.recommend_overlap_seconds))
    windows = build_transcript_windows(
        transcript.segments,
        window_sec=win_min * 60.0,
        overlap_sec=float(overlap_sec),
    )
    if not windows:
        return CandidatesFile(
            window_minutes=win_min,
            overlap_seconds=overlap_sec,
            model=settings.api_model,
            candidates=[],
        )

    client = ai_client or AIClient(settings)
    raw_candidates: list[ClipCandidate] = []
    total = len(windows)
    failed_windows = 0

    for i, window in enumerate(windows, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("任务已取消")
        pct = int(((i - 1) / total) * 90)
        if progress_cb:
            progress_cb(
                pct,
                f"正在分析第 {i}/{total} 个时间窗口 ({format_hms(window.start_sec)} - {format_hms(window.end_sec)})",
            )

        user_prompt = (
            f"当前时间窗口：{window.start_sec:.1f}s - {window.end_sec:.1f}s "
            f"({format_hms(window.start_sec)} - {format_hms(window.end_sec)})\n"
            f"以下是该窗口内的英文直播字幕：\n\n{window.render_text()}\n\n"
            "请返回值得制作切片的候选片段 JSON。"
        )
        try:
            payload = client.chat_json(
                _RECOMMEND_SYSTEM_PROMPT,
                user_prompt,
                cancel_event=cancel_event,
            )
            found = parse_window_recommendations(payload)
            raw_candidates.extend(found)
            if log_cb:
                log_cb(f"窗口 {i}/{total} 分析完成，发现 {len(found)} 个候选片段")
        except TaskCancelledError:
            raise
        except Exception as exc:
            failed_windows += 1
            if log_cb:
                log_cb(f"窗口 {i}/{total} 分析失败（已跳过）: {exc}")

    if failed_windows == total and total > 0:
        raise RuntimeError("所有时间窗口均分析失败，请检查 AI API 配置和网络。")

    deduped = deduplicate_candidates(
        raw_candidates,
        video_duration=transcript.duration_seconds or None,
    )
    for cand in deduped:
        cand.transcript_excerpt = extract_transcript_excerpt(
            transcript.segments,
            cand.start_sec,
            cand.end_sec,
        )

    if progress_cb:
        progress_cb(100, f"片段推荐完成，共整理出 {len(deduped)} 个候选片段")
    if log_cb:
        log_cb(f"去重前 {len(raw_candidates)} 个，去重后 {len(deduped)} 个候选片段。")

    return CandidatesFile(
        window_minutes=win_min,
        overlap_seconds=overlap_sec,
        model=settings.api_model,
        candidates=deduped,
    )
