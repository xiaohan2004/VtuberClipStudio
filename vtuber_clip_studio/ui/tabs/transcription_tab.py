"""Tab 1: Full Transcription (yt-dlp audio download + local faster-whisper)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio.models.project import ProjectData
from vtuber_clip_studio.models.settings import WHISPER_MODEL_SIZES, AppSettings
from vtuber_clip_studio.models.transcript import FullTranscript
from vtuber_clip_studio.paths import ProjectPaths
from vtuber_clip_studio.services.ffmpeg_service import extract_wav_16k
from vtuber_clip_studio.services.whisper_service import WhisperService
from vtuber_clip_studio.services.youtube_service import download_audio
from vtuber_clip_studio.storage.project_store import (
    load_transcript,
    save_project,
    save_transcript,
)
from vtuber_clip_studio.ui.styles import open_in_file_manager
from vtuber_clip_studio.utils.srt import transcript_segments_to_srt, write_text_atomic
from vtuber_clip_studio.utils.timecode import format_hms
from vtuber_clip_studio.workers.background_worker import RunningTask, TaskManager


class TranscriptionTab(QWidget):
    """Download VOD audio and transcribe entire stream with local Whisper."""

    project_updated = Signal()
    transcript_ready = Signal(object)  # FullTranscript

    def __init__(
        self,
        settings: AppSettings,
        whisper_service: WhisperService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.whisper_service = whisper_service
        self.project: ProjectData | None = None
        self.paths: ProjectPaths | None = None
        self.transcript: FullTranscript | None = None
        self._task_manager = TaskManager(self)
        self._task: RunningTask | None = None

        self._build_ui()

    def set_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self.model_combo.setCurrentText(settings.whisper_model_size)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        top_card = QFrame()
        top_card.setObjectName("Card")
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(14, 12, 14, 12)
        top_layout.setSpacing(10)

        ctrl_row = QHBoxLayout()
        ctrl_row.addWidget(QLabel("Whisper 模型:"))
        self.model_combo = QComboBox()
        for m in WHISPER_MODEL_SIZES:
            self.model_combo.addItem(m)
        self.model_combo.setCurrentText(self.settings.whisper_model_size)
        ctrl_row.addWidget(self.model_combo)

        self.redownload_cb = QCheckBox("重新下载音频")
        ctrl_row.addWidget(self.redownload_cb)
        ctrl_row.addStretch(1)

        open_dir_btn = QPushButton("打开转录目录")
        open_dir_btn.clicked.connect(self._open_transcript_dir)
        ctrl_row.addWidget(open_dir_btn)

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel)
        ctrl_row.addWidget(self.cancel_btn)

        self.start_btn = QPushButton("开始完整转录")
        self.start_btn.setObjectName("PrimaryBtn")
        self.start_btn.clicked.connect(self._on_start)
        ctrl_row.addWidget(self.start_btn)
        top_layout.addLayout(ctrl_row)

        self.file_status_label = QLabel("音频: 未下载 | 转录: 未生成")
        self.file_status_label.setObjectName("MutedText")
        top_layout.addWidget(self.file_status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        top_layout.addWidget(self.progress_bar)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("MutedText")
        top_layout.addWidget(self.status_label)

        root.addWidget(top_card)

        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索转录关键词...")
        self.search_edit.textChanged.connect(self._render_table)
        search_row.addWidget(self.search_edit, 1)
        self.seg_count_label = QLabel("共 0 段")
        self.seg_count_label.setObjectName("MutedText")
        search_row.addWidget(self.seg_count_label)
        root.addLayout(search_row)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["时间", "英文内容"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 3)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(110)
        self.log_box.setPlaceholderText("任务日志将在此显示...")
        root.addWidget(self.log_box, 1)

    def load_project(self, project: ProjectData, paths: ProjectPaths) -> None:
        self.project = project
        self.paths = paths
        self.model_combo.setCurrentText(self.settings.whisper_model_size)
        self.transcript = load_transcript(paths)
        self.log_box.clear()
        self.progress_bar.setValue(100 if self.transcript else 0)
        self._update_file_status()
        self._render_table()

    def _update_file_status(self) -> None:
        if not self.paths:
            self.file_status_label.setText("")
            return
        audio_ok = self.paths.audio_m4a.exists()
        audio_txt = "已下载 (source/audio.m4a)" if audio_ok else "未下载"
        if self.transcript and self.paths.full_transcript_srt.exists():
            tr_txt = f"已生成 ({len(self.transcript.segments)} 段, 模型 {self.transcript.model_size})"
        elif self.transcript:
            tr_txt = f"已生成 JSON ({len(self.transcript.segments)} 段)"
        else:
            tr_txt = "未生成"
        self.file_status_label.setText(f"音频: {audio_txt}  |  转录: {tr_txt}")

    def _render_table(self) -> None:
        segs = self.transcript.segments if self.transcript else []
        keyword = self.search_edit.text().strip().lower()
        filtered = [s for s in segs if not keyword or keyword in s.text.lower()]
        self.table.setRowCount(len(filtered))
        self.seg_count_label.setText(f"显示 {len(filtered)} / {len(segs)} 段")
        for row, seg in enumerate(filtered):
            t_item = QTableWidgetItem(f"{format_hms(seg.start)} - {format_hms(seg.end)}")
            t_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 0, t_item)
            self.table.setItem(row, 1, QTableWidgetItem(seg.text))

    def _open_transcript_dir(self) -> None:
        if self.paths:
            self.paths.transcript_dir.mkdir(parents=True, exist_ok=True)
            open_in_file_manager(self.paths.transcript_dir)

    def _append_log(self, msg: str) -> None:
        self.log_box.appendPlainText(msg)

    def _on_start(self) -> None:
        if not self.project or not self.paths:
            return
        if self._task and self._task.is_running():
            return

        project = self.project
        paths = self.paths
        settings = self.settings
        model_override = self.model_combo.currentText()
        redownload = self.redownload_cb.isChecked()
        whisper_service = self.whisper_service

        self.start_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setValue(0)
        self.log_box.clear()
        self.status_label.setText("正在准备转录任务...")

        def _work(progress_cb, log_cb, cancel_event):
            if redownload or not paths.audio_m4a.exists():
                def _dl_prog(pct: int, msg: str) -> None:
                    progress_cb(int(pct * 0.25), msg)

                download_audio(
                    project.youtube_url,
                    paths.audio_m4a,
                    settings,
                    progress_cb=_dl_prog,
                    log_cb=log_cb,
                    cancel_event=cancel_event,
                )
            else:
                log_cb(f"复用已有音频文件: {paths.audio_m4a}")
                progress_cb(25, "已复用本地音频，准备进行语音识别...")

            temp_wav = paths.source_dir / "_full_tmp_16k.wav"
            try:
                progress_cb(26, "正在用 FFmpeg 提取 16kHz 识别音轨...")
                extract_wav_16k(paths.audio_m4a, temp_wav, settings.ffmpeg_path)

                def _asr_prog(pct: int, msg: str) -> None:
                    progress_cb(int(26 + pct * 0.74), msg)

                transcript = whisper_service.transcribe_audio(
                    temp_wav,
                    settings,
                    model_size_override=model_override,
                    total_duration=project.duration_seconds,
                    word_timestamps=False,
                    progress_cb=_asr_prog,
                    log_cb=log_cb,
                    cancel_event=cancel_event,
                )
            finally:
                if temp_wav.exists():
                    try:
                        temp_wav.unlink()
                    except OSError:
                        pass

            save_transcript(transcript, paths)
            srt_content = transcript_segments_to_srt(transcript.segments)
            write_text_atomic(paths.full_transcript_srt, srt_content)
            log_cb(f"已保存转录文件: {paths.full_transcript_json.name} 与 {paths.full_transcript_srt.name}")
            progress_cb(100, f"完整转录完成，共 {len(transcript.segments)} 段")
            return transcript

        task = self._task_manager.start(_work)
        self._task = task

        def _on_progress(pct: int, msg: str) -> None:
            self.progress_bar.setValue(pct)
            self.status_label.setText(msg)

        def _on_result(result: object) -> None:
            if isinstance(result, FullTranscript):
                self.transcript = result
                project.stage_status["transcription"] = "done"
                save_project(project, paths)
                self._update_file_status()
                self._render_table()
                self.transcript_ready.emit(result)
                self.project_updated.emit()

        def _on_error(err: str) -> None:
            first_line = (err or "").splitlines()[0].strip() if err else "未知错误"
            summary = first_line[:120] + ("..." if len(first_line) > 120 else "")
            self.status_label.setText(f"✗ 转录失败: {summary}")
            self._append_log(f"[错误] {err}")
            project.stage_status["transcription"] = "failed"
            save_project(project, paths)
            self._update_file_status()
            self.project_updated.emit()
            QMessageBox.warning(self, "完整转录失败", err)

        def _on_cancelled() -> None:
            self.status_label.setText("任务已取消")
            self._append_log("[提示] 用户已取消任务")
            self._update_file_status()

        def _on_finished() -> None:
            self.start_btn.setEnabled(True)
            self.cancel_btn.setEnabled(False)

        task.signals.progress.connect(_on_progress)
        task.signals.log.connect(self._append_log)
        task.signals.result.connect(_on_result)
        task.signals.error.connect(_on_error)
        task.signals.cancelled.connect(_on_cancelled)
        task.signals.finished.connect(_on_finished)

    def _on_cancel(self) -> None:
        if self._task:
            self._task.cancel()
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("正在取消...")

    def shutdown(self) -> None:
        self._task_manager.cancel_all_and_wait()
