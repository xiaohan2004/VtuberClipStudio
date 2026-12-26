"""Clip subtitle generation pipeline: Whisper -> AI proofread -> AI translate -> SRT."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from vtuber_clip_studio.models.project import utc_now_iso
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.models.subtitle import BilingualSubtitleEntry, ClipSubtitleState
from vtuber_clip_studio.models.transcript import TranscriptSegment
from vtuber_clip_studio.services.ai_client import AIClient
from vtuber_clip_studio.services.errors import TaskCancelledError
from vtuber_clip_studio.services.ffmpeg_service import extract_wav_16k, get_media_duration
from vtuber_clip_studio.services.subtitle_rules import (
    detect_uncertainty,
    normalize_bilingual_entries,
)
from vtuber_clip_studio.services.whisper_service import WhisperService
from vtuber_clip_studio.storage.json_store import read_json, write_json_atomic
from vtuber_clip_studio.utils.srt import (
    bilingual_entries_to_srt,
    read_srt,
    transcript_segments_to_srt,
    write_text_atomic,
)

ProgressCallback = Callable[[int, str], None]
LogCallback = Callable[[str], None]

_PROOFREAD_SYSTEM_PROMPT = """你是一位专业的英文直播字幕校对员。
任务：对 Whisper 识别出的英文直播字幕进行忠实校对，并将过长的句子适当拆分，便于观众阅读。

必须严格遵守以下规范：
1. 英文保留原话，忠实原文，不擅自删减或添加内容。
2. 仅修正明显的语音识别错误（同音错词、专有名词拼写等）。
3. 无法确认的英文听写必须在对应位置标记 [?]，绝对不能编造！
4. 英文脏话使用星号遮盖，例如 f*ck、sh*t、b*tch。
5. 长句适当拆分为多条短句（每条尽量不超过 12~16 个英文单词），并合理分配起止时间戳 start / end。
6. 英文句末不加标点（不要以 . , ! ? ; : 结尾；[?] 标记可保留）。

严格返回 JSON 对象：
{
  "segments": [
    {"start": 0.5, "end": 2.4, "en": "what the f*ck was that"}
  ]
}
"""

_TRANSLATE_SYSTEM_PROMPT = """你是一位专业的 Vtuber 切片中英双语字幕翻译。
任务：将已经校对好的英文字幕逐条翻译成自然、准确、口语化的中文。

必须严格遵守以下规范：
1. 忠实原文，不擅自删减或添加内容，逐条对应输入 id。
2. 英文中的脏话不要额外翻译或添加脏话到中文中（可自然弱化或跳过该粗口语气词，保持中文表达符合上下文）。
3. 如果英文含有 [?] 无法确认的标记，中文对应处必须标记为 （不确定），不能编造！
4. 中文句末不加标点（不要以 。 ， ！ ？ ； ： 结尾；（不确定） 标记可保留）。
5. 翻译语言为简体中文。

严格返回 JSON 对象：
{
  "translations": [
    {"id": 1, "zh": "那到底是什么"}
  ]
}
"""


def _load_cached_raw_segments(
    raw_srt_path: Path,
    state_json_path: Path,
) -> list[TranscriptSegment]:
    if state_json_path.exists():
        try:
            data = read_json(state_json_path)
            if isinstance(data, dict) and data.get("raw_segments"):
                return [
                    TranscriptSegment.from_dict(s)
                    for s in data["raw_segments"]
                    if isinstance(s, dict)
                ]
        except Exception:
            pass
    if raw_srt_path.exists():
        items = read_srt(raw_srt_path)
        return [
            TranscriptSegment(
                id=i,
                start=item.start,
                end=item.end,
                text=" ".join(line.strip() for line in item.lines if line.strip()),
            )
            for i, item in enumerate(items, start=1)
        ]
    return []


def _chunk_list(items: list[Any], size: int) -> list[list[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _proofread_batch(
    client: AIClient,
    batch: list[TranscriptSegment],
    context_before: list[TranscriptSegment],
    cancel_event: threading.Event | None,
) -> list[TranscriptSegment]:
    ctx_lines = [
        f"[上下文 {s.start:.2f}s-{s.end:.2f}s] {s.text.strip()}"
        for s in context_before
    ]
    input_lines = [
        {"id": i + 1, "start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip()}
        for i, s in enumerate(batch)
    ]
    user_prompt = ""
    if ctx_lines:
        user_prompt += "前文上下文（仅作参考，不要输出）：\n" + "\n".join(ctx_lines) + "\n\n"
    user_prompt += (
        "请校对并按需拆分以下英文字幕 JSON：\n"
        f"{input_lines}\n"
        "请返回 JSON 对象 {\"segments\": [{\"start\": ..., \"end\": ..., \"en\": \"...\"}]}。"
    )
    payload = client.chat_json(
        _PROOFREAD_SYSTEM_PROMPT,
        user_prompt,
        cancel_event=cancel_event,
    )
    raw_segs = payload.get("segments") if isinstance(payload, dict) else None
    if not isinstance(raw_segs, list) or not raw_segs:
        # Safe fallback: keep original batch verbatim
        return [
            TranscriptSegment(id=s.id, start=s.start, end=s.end, text=s.text.strip())
            for s in batch
        ]
    parsed: list[TranscriptSegment] = []
    for idx, item in enumerate(raw_segs, start=1):
        if not isinstance(item, dict):
            continue
        en_text = str(item.get("en") or item.get("text") or "").strip()
        if not en_text:
            continue
        try:
            start = float(item.get("start", 0.0))
            end = float(item.get("end", start + 1.0))
        except (TypeError, ValueError):
            continue
        if end <= start:
            end = start + 0.5
        parsed.append(TranscriptSegment(id=idx, start=start, end=end, text=en_text))
    return parsed or batch


def _translate_batch(
    client: AIClient,
    batch: list[TranscriptSegment],
    context_before: list[TranscriptSegment],
    cancel_event: threading.Event | None,
) -> list[BilingualSubtitleEntry]:
    ctx_lines = [f"[前文] {s.text.strip()}" for s in context_before]
    input_items = [
        {"id": i + 1, "en": s.text.strip()}
        for i, s in enumerate(batch)
    ]
    user_prompt = ""
    if ctx_lines:
        user_prompt += "前文上下文（仅作参考，不要输出）：\n" + "\n".join(ctx_lines) + "\n\n"
    user_prompt += (
        "请将以下英文字幕逐条翻译为中文（保持 id 一一对应）：\n"
        f"{input_items}\n"
        "请返回 JSON 对象 {\"translations\": [{\"id\": 1, \"zh\": \"...\"}]}。"
    )
    payload = client.chat_json(
        _TRANSLATE_SYSTEM_PROMPT,
        user_prompt,
        cancel_event=cancel_event,
    )
    raw_trans = payload.get("translations") if isinstance(payload, dict) else None
    zh_by_id: dict[int, str] = {}
    if isinstance(raw_trans, list):
        for item in raw_trans:
            if not isinstance(item, dict):
                continue
            try:
                tid = int(item.get("id", 0))
            except (TypeError, ValueError):
                continue
            zh_by_id[tid] = str(item.get("zh") or "").strip()

    entries: list[BilingualSubtitleEntry] = []
    for i, seg in enumerate(batch, start=1):
        zh_text = zh_by_id.get(i, "")
        entries.append(
            BilingualSubtitleEntry(
                index=seg.id,
                start=seg.start,
                end=seg.end,
                zh=zh_text,
                en=seg.text.strip(),
                uncertain=detect_uncertainty(seg.text, zh_text),
            )
        )
    return entries


def generate_clip_subtitles(
    clip_id: str,
    clip_mp4_path: Path,
    raw_srt_path: Path,
    bilingual_srt_path: Path,
    state_json_path: Path,
    settings: AppSettings,
    *,
    whisper_service: WhisperService | None = None,
    ai_client: AIClient | None = None,
    skip_whisper_if_exists: bool = False,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
    status_cb: Callable[[str], None] | None = None,
) -> ClipSubtitleState:
    """Run the full clip subtitle generation pipeline and persist all outputs."""
    clip_duration = get_media_duration(clip_mp4_path, settings.ffmpeg_path)
    raw_segments: list[TranscriptSegment] = []

    if skip_whisper_if_exists:
        raw_segments = _load_cached_raw_segments(raw_srt_path, state_json_path)
        if raw_segments and log_cb:
            log_cb(f"{clip_id}: 复用已有 Whisper 识别结果（{len(raw_segments)} 段）")

    # Step 1: Whisper ASR (0 -> 35%)
    if not raw_segments:
        if status_cb:
            status_cb("transcribing")
        if progress_cb:
            progress_cb(2, f"{clip_id}: 正在提取 16kHz 音频...")
        temp_wav = raw_srt_path.parent / f"_{clip_id}_tmp_16k.wav"
        try:
            extract_wav_16k(clip_mp4_path, temp_wav, settings.ffmpeg_path)
            ws = whisper_service or WhisperService()

            def _whisper_progress(pct: int, msg: str) -> None:
                if progress_cb:
                    progress_cb(int(5 + pct * 0.30), f"{clip_id}: {msg}")

            transcript = ws.transcribe_audio(
                temp_wav,
                settings,
                total_duration=clip_duration,
                word_timestamps=True,
                progress_cb=_whisper_progress,
                log_cb=log_cb,
                cancel_event=cancel_event,
            )
            raw_segments = transcript.segments
        finally:
            if temp_wav.exists():
                try:
                    temp_wav.unlink()
                except OSError:
                    pass

        raw_srt_content = transcript_segments_to_srt(raw_segments)
        write_text_atomic(raw_srt_path, raw_srt_content)
        if log_cb:
            log_cb(f"{clip_id}: 已保存原始英文字幕 {raw_srt_path.name} ({len(raw_segments)} 段)")

    if not raw_segments:
        empty_state = ClipSubtitleState(
            clip_id=clip_id,
            whisper_model=settings.whisper_model_size,
            ai_model=settings.api_model,
            raw_segments=[],
            entries=[],
        )
        write_text_atomic(bilingual_srt_path, "")
        write_json_atomic(state_json_path, empty_state.to_dict())
        if progress_cb:
            progress_cb(100, f"{clip_id}: 未识别到语音内容")
        return empty_state

    client = ai_client or AIClient(settings)
    batch_size = 30
    raw_batches = _chunk_list(raw_segments, batch_size)

    # Step 2: AI English proofreading & sentence splitting (35 -> 65%)
    if status_cb:
        status_cb("proofreading")
    proofread_segments: list[TranscriptSegment] = []
    for idx, batch in enumerate(raw_batches):
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("任务已取消")
        if progress_cb:
            pct = int(35 + (idx / max(1, len(raw_batches))) * 30)
            progress_cb(pct, f"{clip_id}: AI 校对英文字幕 ({idx + 1}/{len(raw_batches)})...")
        ctx_before = proofread_segments[-2:] if proofread_segments else []
        refined = _proofread_batch(client, batch, ctx_before, cancel_event)
        proofread_segments.extend(refined)

    for i, seg in enumerate(proofread_segments, start=1):
        seg.id = i

    # Step 3: AI Chinese translation (65 -> 95%)
    if status_cb:
        status_cb("translating")
    proof_batches = _chunk_list(proofread_segments, batch_size)
    bilingual_entries: list[BilingualSubtitleEntry] = []
    for idx, batch in enumerate(proof_batches):
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("任务已取消")
        if progress_cb:
            pct = int(65 + (idx / max(1, len(proof_batches))) * 30)
            progress_cb(pct, f"{clip_id}: AI 翻译中文字幕 ({idx + 1}/{len(proof_batches)})...")
        ctx_before = proofread_segments[max(0, idx * batch_size - 2) : idx * batch_size]
        translated = _translate_batch(client, batch, ctx_before, cancel_event)
        bilingual_entries.extend(translated)

    # Step 4: Deterministic rules & save outputs (95 -> 100%)
    normalized = normalize_bilingual_entries(
        bilingual_entries,
        max_duration=clip_duration if clip_duration > 0 else None,
    )
    bilingual_srt = bilingual_entries_to_srt(normalized)
    write_text_atomic(bilingual_srt_path, bilingual_srt)

    now = utc_now_iso()
    state = ClipSubtitleState(
        clip_id=clip_id,
        created_at=now,
        updated_at=now,
        whisper_model=settings.whisper_model_size,
        ai_model=settings.api_model,
        raw_segments=raw_segments,
        entries=normalized,
    )
    write_json_atomic(state_json_path, state.to_dict())

    if progress_cb:
        progress_cb(100, f"{clip_id}: 双语字幕生成完成（共 {len(normalized)} 条）")
    if log_cb:
        log_cb(f"{clip_id}: 已保存双语字幕 {bilingual_srt_path.name}")
    return state
