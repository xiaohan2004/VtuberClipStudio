"""Local faster-whisper ASR service with caching and automatic CUDA->CPU fallback."""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Callable

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.models.transcript import FullTranscript, TranscriptSegment
from vtuber_clip_studio.services.errors import ExternalToolError, TaskCancelledError
from vtuber_clip_studio.services.ffmpeg_service import get_media_duration

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, str], None]
LogCallback = Callable[[str], None]


def resolve_device_and_compute(device: str, compute_type: str) -> tuple[str, str]:
    """Resolve ``auto`` device/compute settings safely for local Windows GPUs."""
    req_device = (device or "auto").strip().lower()
    req_compute = (compute_type or "auto").strip().lower()

    if req_device == "auto":
        has_cuda = False
        try:
            import ctranslate2

            has_cuda = ctranslate2.get_cuda_device_count() > 0
        except Exception:
            has_cuda = False
        resolved_device = "cuda" if has_cuda else "cpu"
    else:
        resolved_device = req_device

    if req_compute == "auto":
        # int8_float16 balances accuracy and speed on 4GB VRAM GPUs
        resolved_compute = "int8_float16" if resolved_device == "cuda" else "int8"
    else:
        resolved_compute = req_compute

    return resolved_device, resolved_compute


def _make_hf_progress_tqdm(
    model_size: str,
    progress_cb: ProgressCallback | None,
    log_cb: LogCallback | None,
    cancel_event: threading.Event | None,
):
    """Build a tqdm subclass that reports HuggingFace byte download progress & supports cancel."""
    from tqdm.auto import tqdm as base_tqdm

    state = {
        "last_emit": 0.0,
        "last_pct": -1,
        "last_milestone": -1,
        "saw_bytes": False,
        "lock": threading.Lock(),
    }

    class _HfProgressTqdm(base_tqdm):
        def __init__(self, *args, **kwargs):
            kwargs.pop("name", None)  # huggingface_hub passes `name`
            unit_arg = kwargs.get("unit", "")
            desc_arg = kwargs.get("desc", "")
            init_arg = kwargs.get("initial", 0) or 0
            total_arg = kwargs.get("total", 0) or 0
            kwargs["disable"] = True  # suppress terminal rendering
            super().__init__(*args, **kwargs)
            self._is_byte_bar = str(unit_arg or "").upper().startswith("B")
            self._desc_text = str(desc_arg or "")
            self._current = float(init_arg)
            self.n = init_arg
            self.total = total_arg
            self._bar_start = time.monotonic()

        def update(self, n: float | int = 1):
            if cancel_event is not None and cancel_event.is_set():
                raise TaskCancelledError("任务已取消")
            delta = float(n) if n is not None else 0.0
            self._current += delta
            self.n = self._current
            total = float(self.total or 0)
            current = self._current
            now = time.monotonic()

            if self._is_byte_bar and total > 0:
                pct = int(max(0, min(100, (current / total) * 100)))
                with state["lock"]:
                    state["saw_bytes"] = True
                    should_emit = (
                        pct != state["last_pct"]
                        and (now - state["last_emit"] >= 0.25 or pct >= 100)
                    )
                    if should_emit:
                        state["last_emit"] = now
                        state["last_pct"] = pct
                    milestone = pct // 20
                    should_log = milestone > state["last_milestone"] and pct > 0
                    if should_log:
                        state["last_milestone"] = milestone

                if should_emit and progress_cb:
                    done_mb = current / (1024 * 1024)
                    total_mb = total / (1024 * 1024)
                    elapsed = max(0.001, now - self._bar_start)
                    speed_mb = done_mb / elapsed
                    progress_cb(
                        pct,
                        f"下载 Whisper 模型 {model_size}: "
                        f"{done_mb:.1f} / {total_mb:.1f} MB ({pct}%, {speed_mb:.1f} MB/s)",
                    )
                if should_log and log_cb:
                    done_mb = current / (1024 * 1024)
                    total_mb = total / (1024 * 1024)
                    log_cb(
                        f"模型下载进度 ({model_size}): {done_mb:.1f} / {total_mb:.1f} MB ({pct}%)"
                    )
            elif (
                progress_cb
                and total > 0
                and self._desc_text.startswith("Fetching")
                and not state["saw_bytes"]
            ):
                progress_cb(
                    0,
                    f"检查模型文件 ({model_size}): {int(current)}/{int(total)}",
                )
            return True

        def refresh(self, *args, **kwargs):
            return None

    return _HfProgressTqdm


class WhisperService:
    """Thread-safe wrapper around ``faster_whisper.WhisperModel``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str, str], object] = {}

    def _resolve_model_dir(
        self,
        model_size: str,
        progress_cb: ProgressCallback | None = None,
        log_cb: LogCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Resolve local model path or download public faster-whisper repo without HF auth token."""
        if Path(model_size).is_dir():
            return model_size

        try:
            import huggingface_hub
            from faster_whisper.utils import _MODELS
        except ImportError as exc:
            raise ExternalToolError("未安装 faster-whisper 或 huggingface-hub，请先安装项目依赖。") from exc

        if re.match(r".*/.*", model_size):
            repo_id = model_size
        else:
            repo_id = _MODELS.get(model_size)
            if repo_id is None:
                valid = ", ".join(_MODELS.keys())
                raise ExternalToolError(f"不支持的 Whisper 模型大小 '{model_size}'，可选：{valid}")

        if log_cb:
            log_cb(f"检查/下载 Whisper 模型: {model_size} ({repo_id}，匿名访问)")

        tqdm_cls = _make_hf_progress_tqdm(model_size, progress_cb, log_cb, cancel_event)
        allow_patterns = [
            "config.json",
            "preprocessor_config.json",
            "model.bin",
            "tokenizer.json",
            "vocabulary.*",
        ]
        try:
            # Explicitly pass token=False so stale local HuggingFace tokens
            # are never sent for public Systran/faster-whisper-* repositories.
            return huggingface_hub.snapshot_download(
                repo_id,
                allow_patterns=allow_patterns,
                token=False,
                tqdm_class=tqdm_cls,
            )
        except TaskCancelledError:
            raise
        except Exception as exc:
            raise ExternalToolError(f"下载或读取 Whisper 模型失败 ({model_size}): {exc}") from exc

    def _load_model(self, model_dir: str, device: str, compute_type: str):
        key = (model_dir, device, compute_type)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                return cached
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise ExternalToolError("未安装 faster-whisper，请先安装项目依赖。") from exc

        model = WhisperModel(
            model_dir,
            device=device,
            compute_type=compute_type,
            local_files_only=True,
        )
        with self._lock:
            self._cache[key] = model
        return model

    def _run_transcription(
        self,
        audio_path: Path,
        model_dir: str,
        model_size: str,
        device: str,
        compute_type: str,
        vad_filter: bool,
        total_duration: float,
        word_timestamps: bool,
        progress_cb: ProgressCallback | None,
        log_cb: LogCallback | None,
        cancel_event: threading.Event | None,
    ) -> FullTranscript:
        if log_cb:
            log_cb(f"加载 Whisper 模型: {model_size} (device={device}, compute={compute_type})")
        model = self._load_model(model_dir, device, compute_type)

        if progress_cb:
            progress_cb(5, f"正在识别语音 ({model_size} / {device})...")

        segments_iter, info = model.transcribe(
            str(audio_path),
            language="en",
            vad_filter=vad_filter,
            word_timestamps=word_timestamps,
        )

        duration = total_duration or float(getattr(info, "duration", 0.0) or 0.0)
        results: list[TranscriptSegment] = []

        for idx, seg in enumerate(segments_iter, start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise TaskCancelledError("任务已取消")
            text = (seg.text or "").strip()
            if not text:
                continue
            words_list: list[dict] = []
            if word_timestamps and getattr(seg, "words", None):
                for w in seg.words:
                    words_list.append(
                        {
                            "start": round(float(w.start), 3),
                            "end": round(float(w.end), 3),
                            "word": str(w.word),
                            "probability": round(float(getattr(w, "probability", 1.0)), 4),
                        }
                    )
            results.append(
                TranscriptSegment(
                    id=idx,
                    start=float(seg.start),
                    end=float(seg.end),
                    text=text,
                    words=words_list,
                )
            )
            if progress_cb and duration > 0:
                pct = int(min(99, max(5, 5 + (float(seg.end) / duration) * 94)))
                progress_cb(pct, f"语音识别中: {int(seg.end)}s / {int(duration)}s（已识别 {len(results)} 段）")

        return FullTranscript(
            language=str(getattr(info, "language", "en") or "en"),
            language_probability=float(getattr(info, "language_probability", 1.0) or 1.0),
            duration_seconds=duration,
            model_size=model_size,
            segments=results,
        )

    def transcribe_audio(
        self,
        audio_path: Path,
        settings: AppSettings,
        *,
        model_size_override: str | None = None,
        total_duration: float = 0.0,
        word_timestamps: bool = False,
        progress_cb: ProgressCallback | None = None,
        log_cb: LogCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> FullTranscript:
        """Transcribe an English audio file with automatic CUDA->CPU fallback."""
        if not audio_path.exists():
            raise ExternalToolError(f"找不到待识别的音频文件: {audio_path}")

        model_size = (model_size_override or settings.whisper_model_size or "small").strip()
        duration = total_duration or get_media_duration(audio_path, settings.ffmpeg_path)
        device, compute_type = resolve_device_and_compute(
            settings.whisper_device,
            settings.whisper_compute_type,
        )

        # Download/resolve the model ONCE before CUDA->CPU fallback so download errors
        # are never misclassified as CUDA errors or retried unnecessarily.
        if progress_cb:
            progress_cb(1, f"正在检查/下载 Whisper 模型 ({model_size})...")

        def _dl_prog(pct: int, msg: str) -> None:
            if progress_cb:
                progress_cb(int(pct * 0.25), msg)

        model_dir = self._resolve_model_dir(
            model_size,
            progress_cb=_dl_prog,
            log_cb=log_cb,
            cancel_event=cancel_event,
        )

        def _asr_prog(pct: int, msg: str) -> None:
            if progress_cb:
                progress_cb(int(25 + pct * 0.75), msg)

        try:
            transcript = self._run_transcription(
                audio_path,
                model_dir,
                model_size,
                device,
                compute_type,
                settings.whisper_vad_filter,
                duration,
                word_timestamps,
                _asr_prog,
                log_cb,
                cancel_event,
            )
        except TaskCancelledError:
            raise
        except Exception as exc:
            # Automatically fall back to CPU if CUDA DLLs or VRAM fail
            if device == "cuda" and settings.whisper_device.strip().lower() in {"auto", "cuda"}:
                msg = f"CUDA 加速初始化或运行失败，已自动回退到 CPU (int8)。原因: {exc}"
                logger.warning(msg)
                if log_cb:
                    log_cb(msg)
                if progress_cb:
                    progress_cb(25, "CUDA 不可用，正在切换到 CPU 模式...")
                try:
                    transcript = self._run_transcription(
                        audio_path,
                        model_dir,
                        model_size,
                        "cpu",
                        "int8",
                        settings.whisper_vad_filter,
                        duration,
                        word_timestamps,
                        _asr_prog,
                        log_cb,
                        cancel_event,
                    )
                except TaskCancelledError:
                    raise
                except Exception as cpu_exc:
                    raise ExternalToolError(f"Whisper 语音识别失败: {cpu_exc}") from cpu_exc
            else:
                raise ExternalToolError(f"Whisper 语音识别失败: {exc}") from exc

        if progress_cb:
            progress_cb(100, f"语音识别完成，共 {len(transcript.segments)} 段")
        return transcript
