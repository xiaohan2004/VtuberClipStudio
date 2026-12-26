"""Tab 2: AI Clip Recommendations with review, time editing, and confirm/ignore actions."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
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
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio.models.candidate import CandidatesFile, ClipCandidate
from vtuber_clip_studio.models.project import ProjectData
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.models.transcript import FullTranscript
from vtuber_clip_studio.paths import ProjectPaths
from vtuber_clip_studio.services.recommendation_service import (
    analyze_transcript_for_clips,
    extract_transcript_excerpt,
)
from vtuber_clip_studio.storage.project_store import (
    load_candidates,
    load_transcript,
    save_candidates,
    save_project,
    sync_confirmed_candidates_to_clips,
)
from vtuber_clip_studio.utils.timecode import format_hms, parse_timecode
from vtuber_clip_studio.workers.background_worker import RunningTask, TaskManager

_STATUS_TEXT = {
    "pending": "待定",
    "confirmed": "✓ 已确认",
    "ignored": "已忽略",
}


class RecommendationsTab(QWidget):
    """Run AI recommendation batches over 5-min windows and curate candidate clips."""

    project_updated = Signal()
    clips_synced = Signal()

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.project: ProjectData | None = None
        self.paths: ProjectPaths | None = None
        self.transcript: FullTranscript | None = None
        self.candidates_file: CandidatesFile | None = None
        self._visible_candidates: list[ClipCandidate] = []
        self._current_candidate: ClipCandidate | None = None
        self._task_manager = TaskManager(self)
        self._task: RunningTask | None = None

        self._build_ui()

    def set_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self.window_spin.setValue(settings.recommend_window_minutes)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        top_card = QFrame()
        top_card.setObjectName("Card")
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(14, 12, 14, 12)
        top_layout.setSpacing(8)

        ctrl_row = QHBoxLayout()
        ctrl_row.addWidget(QLabel("分析窗口:"))
        self.window_spin = QSpinBox()
        self.window_spin.setRange(2, 20)
        self.window_spin.setSuffix(" 分钟")
        self.window_spin.setValue(self.settings.recommend_window_minutes)
        ctrl_row.addWidget(self.window_spin)

        ctrl_row.addSpacing(12)
        ctrl_row.addWidget(QLabel("筛选:"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItem("全部", "all")
        self.filter_combo.addItem("待处理", "pending")
        self.filter_combo.addItem("已确认", "confirmed")
        self.filter_combo.addItem("已忽略", "ignored")
        self.filter_combo.currentIndexChanged.connect(self._render_list)
        ctrl_row.addWidget(self.filter_combo)

        ctrl_row.addWidget(QLabel("排序:"))
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("按时间顺序", "time")
        self.sort_combo.addItem("按综合评分", "score")
        self.sort_combo.currentIndexChanged.connect(self._render_list)
        ctrl_row.addWidget(self.sort_combo)

        ctrl_row.addStretch(1)

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel)
        ctrl_row.addWidget(self.cancel_btn)

        self.run_btn = QPushButton("开始 AI 片段推荐")
        self.run_btn.setObjectName("PrimaryBtn")
        self.run_btn.clicked.connect(self._on_run_recommend)
        ctrl_row.addWidget(self.run_btn)
        top_layout.addLayout(ctrl_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        top_layout.addWidget(self.progress_bar)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("MutedText")
        top_layout.addWidget(self.status_label)
        root.addWidget(top_card)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left candidate table
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["状态", "标题", "时间范围", "时长", "评分"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        splitter.addWidget(self.table)

        # Right detail panel
        detail_card = QFrame()
        detail_card.setObjectName("Card")
        detail = QVBoxLayout(detail_card)
        detail.setContentsMargins(16, 14, 16, 14)
        detail.setSpacing(10)

        self.detail_title = QLabel("请选择一个推荐片段查看详情")
        self.detail_title.setObjectName("SectionTitle")
        self.detail_title.setWordWrap(True)
        detail.addWidget(self.detail_title)

        time_row = QHBoxLayout()
        time_row.addWidget(QLabel("开始:"))
        self.start_edit = QLineEdit()
        self.start_edit.setFixedWidth(96)
        time_row.addWidget(self.start_edit)

        time_row.addWidget(QLabel("结束:"))
        self.end_edit = QLineEdit()
        self.end_edit.setFixedWidth(96)
        time_row.addWidget(self.end_edit)

        self.duration_badge = QLabel("时长: --")
        self.duration_badge.setObjectName("MutedText")
        time_row.addWidget(self.duration_badge)

        self.save_time_btn = QPushButton("保存时间")
        self.save_time_btn.clicked.connect(self._on_save_time)
        time_row.addWidget(self.save_time_btn)
        time_row.addStretch(1)
        detail.addLayout(time_row)

        self.scores_label = QLabel("评分: 综合 - | 趣味 - | 完整 - | 独立理解 - | 可剪辑 -")
        self.scores_label.setStyleSheet("color: #c5d1f5; font-weight: 600;")
        detail.addWidget(self.scores_label)

        action_row = QHBoxLayout()
        self.confirm_btn = QPushButton("✓ 确认片段")
        self.confirm_btn.setObjectName("SuccessBtn")
        self.confirm_btn.clicked.connect(lambda: self._set_current_status("confirmed"))

        self.ignore_btn = QPushButton("✕ 忽略")
        self.ignore_btn.setObjectName("DangerBtn")
        self.ignore_btn.clicked.connect(lambda: self._set_current_status("ignored"))

        self.reset_btn = QPushButton("↺ 设为待定")
        self.reset_btn.clicked.connect(lambda: self._set_current_status("pending"))

        action_row.addWidget(self.confirm_btn)
        action_row.addWidget(self.ignore_btn)
        action_row.addWidget(self.reset_btn)
        action_row.addStretch(1)
        detail.addLayout(action_row)

        detail.addWidget(QLabel("内容概要:"))
        self.summary_box = QPlainTextEdit()
        self.summary_box.setReadOnly(True)
        self.summary_box.setMaximumHeight(72)
        detail.addWidget(self.summary_box)

        detail.addWidget(QLabel("推荐理由:"))
        self.reason_box = QPlainTextEdit()
        self.reason_box.setReadOnly(True)
        self.reason_box.setMaximumHeight(72)
        detail.addWidget(self.reason_box)

        detail.addWidget(QLabel("对应原始字幕:"))
        self.excerpt_box = QPlainTextEdit()
        self.excerpt_box.setReadOnly(True)
        detail.addWidget(self.excerpt_box, 1)

        splitter.addWidget(detail_card)
        splitter.setSizes([520, 480])
        root.addWidget(splitter, 1)

        self._set_detail_enabled(False)

    def _set_detail_enabled(self, enabled: bool) -> None:
        for widget in (
            self.start_edit,
            self.end_edit,
            self.save_time_btn,
            self.confirm_btn,
            self.ignore_btn,
            self.reset_btn,
        ):
            widget.setEnabled(enabled)

    def load_project(self, project: ProjectData, paths: ProjectPaths) -> None:
        self.project = project
        self.paths = paths
        self.transcript = load_transcript(paths)
        self.candidates_file = load_candidates(paths)
        self._current_candidate = None
        self.progress_bar.setValue(100 if (self.candidates_file and self.candidates_file.candidates) else 0)
        count = len(self.candidates_file.candidates) if self.candidates_file else 0
        self.status_label.setText(f"已加载 {count} 个推荐片段" if count else "尚未运行 AI 片段推荐")
        self._render_list()

    def set_transcript(self, transcript: FullTranscript) -> None:
        self.transcript = transcript

    def _render_list(self) -> None:
        selected_id = self._current_candidate.id if self._current_candidate else None
        all_cands = list(self.candidates_file.candidates) if self.candidates_file else []

        flt = self.filter_combo.currentData()
        if flt and flt != "all":
            items = [c for c in all_cands if c.status == flt]
        else:
            items = all_cands

        sort_mode = self.sort_combo.currentData()
        if sort_mode == "score":
            items.sort(key=lambda c: (-c.scores.overall, c.start_sec))
        else:
            items.sort(key=lambda c: c.start_sec)

        self._visible_candidates = items
        self.table.setRowCount(len(items))

        row_to_select = -1
        for row, cand in enumerate(items):
            status_item = QTableWidgetItem(_STATUS_TEXT.get(cand.status, cand.status))
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if cand.status == "confirmed":
                status_item.setForeground(Qt.GlobalColor.green)
            elif cand.status == "ignored":
                status_item.setForeground(Qt.GlobalColor.gray)
            self.table.setItem(row, 0, status_item)

            self.table.setItem(row, 1, QTableWidgetItem(cand.title))
            range_item = QTableWidgetItem(f"{format_hms(cand.start_sec)} - {format_hms(cand.end_sec)}")
            range_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 2, range_item)

            dur_item = QTableWidgetItem(f"{int(round(cand.duration_sec))}s")
            dur_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 3, dur_item)

            score_item = QTableWidgetItem(f"{cand.scores.overall:.1f}")
            score_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 4, score_item)

            if selected_id and cand.id == selected_id:
                row_to_select = row

        if row_to_select >= 0:
            self.table.selectRow(row_to_select)
        elif items:
            self.table.selectRow(0)
        else:
            self._current_candidate = None
            self._show_candidate(None)

    def _on_selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self._current_candidate = None
            self._show_candidate(None)
            return
        idx = rows[0].row()
        if 0 <= idx < len(self._visible_candidates):
            self._current_candidate = self._visible_candidates[idx]
            self._show_candidate(self._current_candidate)

    def _show_candidate(self, cand: ClipCandidate | None) -> None:
        if cand is None:
            self.detail_title.setText("请选择一个推荐片段查看详情")
            self.start_edit.clear()
            self.end_edit.clear()
            self.duration_badge.setText("时长: --")
            self.scores_label.setText("评分: 综合 - | 趣味 - | 完整 - | 独立理解 - | 可剪辑 -")
            self.summary_box.clear()
            self.reason_box.clear()
            self.excerpt_box.clear()
            self._set_detail_enabled(False)
            return

        self._set_detail_enabled(True)
        clip_suffix = f"  [{cand.clip_id}]" if cand.clip_id else ""
        self.detail_title.setText(f"{cand.title}{clip_suffix}")
        self.start_edit.setText(format_hms(cand.start_sec))
        self.end_edit.setText(format_hms(cand.end_sec))
        self.duration_badge.setText(f"时长: {int(round(cand.duration_sec))} 秒")
        sc = cand.scores
        self.scores_label.setText(
            f"综合 {sc.overall:.1f}  |  趣味 {sc.funniness:.1f}  |  "
            f"故事完整 {sc.story_completeness:.1f}  |  独立理解 {sc.standalone_clarity:.1f}  |  "
            f"可剪辑 {sc.clippability:.1f}"
        )
        self.summary_box.setPlainText(cand.summary)
        self.reason_box.setPlainText(cand.reason)
        self.excerpt_box.setPlainText(cand.transcript_excerpt)

    def _persist_and_sync(self, *, force_update_times: bool = False) -> None:
        if not self.project or not self.paths or not self.candidates_file:
            return
        save_candidates(self.candidates_file, self.paths)
        changed = sync_confirmed_candidates_to_clips(
            self.project,
            self.candidates_file,
            force_update_times=force_update_times,
        )
        if changed:
            save_candidates(self.candidates_file, self.paths)
            save_project(self.project, self.paths)
            self.clips_synced.emit()
            self.project_updated.emit()

    def _on_save_time(self) -> None:
        cand = self._current_candidate
        if cand is None or not self.project:
            return
        try:
            start = parse_timecode(self.start_edit.text())
            end = parse_timecode(self.end_edit.text())
        except ValueError as exc:
            QMessageBox.warning(self, "时间格式错误", str(exc))
            return
        if end <= start:
            QMessageBox.warning(self, "时间范围无效", "结束时间必须大于开始时间。")
            return
        if self.project.duration_seconds > 0:
            end = min(end, self.project.duration_seconds)

        cand.start_sec = start
        cand.end_sec = end
        if self.transcript:
            cand.transcript_excerpt = extract_transcript_excerpt(self.transcript.segments, start, end)
        self._persist_and_sync(force_update_times=True)
        self._render_list()
        self.status_label.setText(f"已更新「{cand.title}」时间：{format_hms(start)} - {format_hms(end)}")

    def _set_current_status(self, status: str) -> None:
        cand = self._current_candidate
        if cand is None:
            return
        cand.status = status
        self._persist_and_sync()
        self._render_list()
        label = _STATUS_TEXT.get(status, status)
        extra = f"（已加入切片列表：{cand.clip_id}）" if status == "confirmed" and cand.clip_id else ""
        self.status_label.setText(f"「{cand.title}」已标记为：{label}{extra}")

    def _on_run_recommend(self) -> None:
        if not self.project or not self.paths:
            return
        if self._task and self._task.is_running():
            return
        transcript = self.transcript or load_transcript(self.paths)
        if not transcript or not transcript.segments:
            QMessageBox.warning(self, "缺少转录文件", "请先在「1. 完整转录」中生成整场直播的英文字幕。")
            return
        self.transcript = transcript

        project = self.project
        paths = self.paths
        settings = self.settings
        window_min = int(self.window_spin.value())

        self.run_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setValue(0)
        self.status_label.setText("正在分段调用 AI 分析字幕...")

        def _work(progress_cb, log_cb, cancel_event):
            return analyze_transcript_for_clips(
                transcript,
                settings,
                window_minutes=window_min,
                progress_cb=progress_cb,
                log_cb=log_cb,
                cancel_event=cancel_event,
            )

        task = self._task_manager.start(_work)
        self._task = task

        def _on_progress(pct: int, msg: str) -> None:
            self.progress_bar.setValue(pct)
            self.status_label.setText(msg)

        def _on_result(result: object) -> None:
            if isinstance(result, CandidatesFile):
                self.candidates_file = result
                save_candidates(result, paths)
                project.stage_status["recommendations"] = "done"
                save_project(project, paths)
                self._render_list()
                self.project_updated.emit()

        def _on_error(err: str) -> None:
            self.status_label.setText(f"✗ 推荐失败: {err}")
            QMessageBox.warning(self, "AI 片段推荐失败", err)

        def _on_cancelled() -> None:
            self.status_label.setText("任务已取消")

        def _on_finished() -> None:
            self.run_btn.setEnabled(True)
            self.cancel_btn.setEnabled(False)

        task.signals.progress.connect(_on_progress)
        task.signals.log.connect(self.status_label.setText)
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
