"""Tab 4: Subtitle Export (Whisper -> AI proofread -> AI translate -> bilingual SRT)."""

from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio.models.project import ClipRecord, ProjectData, utc_now_iso
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.models.subtitle import BilingualSubtitleEntry, ClipSubtitleState
from vtuber_clip_studio.paths import ProjectPaths
from vtuber_clip_studio.services.errors import TaskCancelledError
from vtuber_clip_studio.services.subtitle_rules import normalize_bilingual_entries
from vtuber_clip_studio.services.subtitle_service import generate_clip_subtitles
from vtuber_clip_studio.services.whisper_service import WhisperService
from vtuber_clip_studio.storage.project_store import (
    load_subtitle_state,
    refresh_project_stage_statuses,
    save_project,
    save_subtitle_state,
)
from vtuber_clip_studio.ui.styles import open_in_file_manager, stage_label
from vtuber_clip_studio.utils.srt import bilingual_entries_to_srt, write_text_atomic
from vtuber_clip_studio.utils.timecode import format_srt_time
from vtuber_clip_studio.workers.background_worker import RunningTask, TaskManager


class SubtitleExportTab(QWidget):
    """Generate, inspect, tweak, and export bilingual SRT subtitles for downloaded clips."""

    project_updated = Signal()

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
        self._current_clip_id: str | None = None
        self._current_state: ClipSubtitleState | None = None
        self._task_manager = TaskManager(self)
        self._task: RunningTask | None = None

        self._build_ui()

    def set_settings(self, settings: AppSettings) -> None:
        self.settings = settings

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        top_card = QFrame()
        top_card.setObjectName("Card")
        tl = QVBoxLayout(top_card)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(8)

        row1 = QHBoxLayout()
        sel_all_btn = QPushButton("全选")
        sel_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        sel_none_btn = QPushButton("取消全选")
        sel_none_btn.clicked.connect(lambda: self._set_all_checked(False))

        self.skip_whisper_cb = QCheckBox("跳过已有 Whisper 识别（仅重新 AI 校对与翻译）")
        self.skip_whisper_cb.setChecked(False)

        row1.addWidget(sel_all_btn)
        row1.addWidget(sel_none_btn)
        row1.addSpacing(8)
        row1.addWidget(self.skip_whisper_cb)
        row1.addStretch(1)

        export_btn = QPushButton("导出选中字幕...")
        export_btn.clicked.connect(self._on_export_selected)
        open_dir_btn = QPushButton("打开字幕目录")
        open_dir_btn.clicked.connect(self._open_subtitles_dir)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel)
        self.gen_btn = QPushButton("批量生成双语字幕")
        self.gen_btn.setObjectName("PrimaryBtn")
        self.gen_btn.clicked.connect(self._on_batch_generate)

        row1.addWidget(export_btn)
        row1.addWidget(open_dir_btn)
        row1.addWidget(self.cancel_btn)
        row1.addWidget(self.gen_btn)
        tl.addLayout(row1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        tl.addWidget(self.progress_bar)

        self.status_label = QLabel("仅显示已下载完成的 MP4 切片")
        self.status_label.setObjectName("MutedText")
        tl.addWidget(self.status_label)
        root.addWidget(top_card)

        splitter = QSplitter(Qt.Orientation.Vertical)

        # Top: clips table
        self.clips_table = QTableWidget(0, 5)
        self.clips_table.setHorizontalHeaderLabels(
            ["选择", "编号", "标题", "原始英文字幕", "双语字幕状态"]
        )
        self.clips_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.clips_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.clips_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.clips_table.setAlternatingRowColors(True)
        self.clips_table.verticalHeader().setVisible(False)
        hdr = self.clips_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.clips_table.itemSelectionChanged.connect(self._on_clip_selected)
        splitter.addWidget(self.clips_table)

        # Bottom: preview & tweak tabs
        preview_widget = QWidget()
        pl = QVBoxLayout(preview_widget)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)

        self.preview_tabs = QTabWidget()

        # Tab A: Bilingual table editor
        bilingual_page = QWidget()
        bl = QVBoxLayout(bilingual_page)
        bl.setContentsMargins(8, 8, 8, 8)
        bl.setSpacing(6)

        b_bar = QHBoxLayout()
        legend = QLabel("规范：第1行中文 / 第2行英文 | 句末无标点 | 脏话星号遮盖 | 琥珀色高亮为 [?] / （不确定） 条目")
        legend.setObjectName("MutedText")
        b_bar.addWidget(legend, 1)
        self.save_edits_btn = QPushButton("保存微调并重新生成 SRT")
        self.save_edits_btn.setObjectName("SuccessBtn")
        self.save_edits_btn.setEnabled(False)
        self.save_edits_btn.clicked.connect(self._on_save_edits)
        b_bar.addWidget(self.save_edits_btn)
        bl.addLayout(b_bar)

        self.sub_table = QTableWidget(0, 4)
        self.sub_table.setHorizontalHeaderLabels(["序号", "时间", "中文字幕（第1行）", "英文字幕（第2行）"])
        self.sub_table.verticalHeader().setVisible(False)
        self.sub_table.setAlternatingRowColors(True)
        sh = self.sub_table.horizontalHeader()
        sh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        sh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        bl.addWidget(self.sub_table, 1)
        self.preview_tabs.addTab(bilingual_page, "双语字幕预览与微调")

        # Tab B: Bilingual SRT text
        self.bilingual_srt_edit = QPlainTextEdit()
        self.bilingual_srt_edit.setReadOnly(True)
        self.preview_tabs.addTab(self.bilingual_srt_edit, "双语 SRT 预览")

        # Tab C: Raw English SRT text
        self.raw_srt_edit = QPlainTextEdit()
        self.raw_srt_edit.setReadOnly(True)
        self.preview_tabs.addTab(self.raw_srt_edit, "原始英文 SRT 预览")

        pl.addWidget(self.preview_tabs, 1)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(85)
        self.log_box.setPlaceholderText("字幕识别、校对、翻译日志...")
        pl.addWidget(self.log_box)

        splitter.addWidget(preview_widget)
        splitter.setSizes([200, 420])
        root.addWidget(splitter, 1)

    def load_project(self, project: ProjectData, paths: ProjectPaths) -> None:
        self.project = project
        self.paths = paths
        self._current_clip_id = None
        self._current_state = None
        self.log_box.clear()
        self.refresh_clips()

    def _ready_clips(self) -> list[ClipRecord]:
        if not self.project or not self.paths:
            return []
        return [
            c
            for c in self.project.clips
            if c.status == "done" or self.paths.clip_mp4(c.clip_id).exists()
        ]

    def refresh_clips(self) -> None:
        prev_id = self._current_clip_id
        clips = self._ready_clips()
        self.clips_table.setRowCount(len(clips))

        select_row = 0 if clips else -1
        for row, clip in enumerate(clips):
            chk = QTableWidgetItem()
            chk.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            chk.setCheckState(Qt.CheckState.Checked)
            chk.setData(Qt.ItemDataRole.UserRole, clip.clip_id)
            self.clips_table.setItem(row, 0, chk)

            id_item = QTableWidgetItem(clip.clip_id)
            id_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.clips_table.setItem(row, 1, id_item)
            self.clips_table.setItem(row, 2, QTableWidgetItem(clip.title))

            raw_exists = bool(self.paths and self.paths.clip_raw_srt(clip.clip_id).exists())
            raw_item = QTableWidgetItem("已生成" if raw_exists else "未生成")
            raw_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.clips_table.setItem(row, 3, raw_item)

            bi_exists = bool(self.paths and self.paths.clip_bilingual_srt(clip.clip_id).exists())
            st_text = stage_label(clip.subtitle_status)
            if bi_exists and clip.subtitle_status == "not_started":
                st_text = "已完成"
            bi_item = QTableWidgetItem(st_text)
            bi_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if bi_exists or clip.subtitle_status == "done":
                bi_item.setForeground(Qt.GlobalColor.green)
            elif clip.subtitle_status == "failed":
                bi_item.setForeground(Qt.GlobalColor.red)
                bi_item.setToolTip(clip.subtitle_error)
            self.clips_table.setItem(row, 4, bi_item)

            if prev_id and clip.clip_id == prev_id:
                select_row = row

        if select_row >= 0:
            self.clips_table.selectRow(select_row)
            self._load_preview(clips[select_row].clip_id)
        else:
            self._clear_preview()

    def _on_clip_selected(self) -> None:
        rows = self.clips_table.selectionModel().selectedRows()
        if not rows:
            return
        id_item = self.clips_table.item(rows[0].row(), 1)
        if id_item:
            self._load_preview(id_item.text())

    def _clear_preview(self) -> None:
        self._current_clip_id = None
        self._current_state = None
        self.sub_table.setRowCount(0)
        self.bilingual_srt_edit.clear()
        self.raw_srt_edit.clear()
        self.save_edits_btn.setEnabled(False)

    def _load_preview(self, clip_id: str) -> None:
        if not self.paths:
            return
        self._current_clip_id = clip_id

        raw_path = self.paths.clip_raw_srt(clip_id)
        self.raw_srt_edit.setPlainText(
            raw_path.read_text(encoding="utf-8") if raw_path.exists() else ""
        )

        bi_path = self.paths.clip_bilingual_srt(clip_id)
        self.bilingual_srt_edit.setPlainText(
            bi_path.read_text(encoding="utf-8") if bi_path.exists() else ""
        )

        state = load_subtitle_state(self.paths, clip_id)
        self._current_state = state
        entries = state.entries if state else []
        self.sub_table.setRowCount(len(entries))
        self.save_edits_btn.setEnabled(bool(entries))

        amber_bg = QColor("#4d3c16")
        for row, entry in enumerate(entries):
            idx_item = QTableWidgetItem(str(entry.index))
            idx_item.setFlags(idx_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            time_item = QTableWidgetItem(
                f"{format_srt_time(entry.start)} --> {format_srt_time(entry.end)}"
            )
            time_item.setFlags(time_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            zh_item = QTableWidgetItem(entry.zh)
            en_item = QTableWidgetItem(entry.en)

            if entry.uncertain:
                for cell in (idx_item, time_item, zh_item, en_item):
                    cell.setBackground(amber_bg)
                    cell.setToolTip("包含无法确认的听写标记，请人工复核")

            self.sub_table.setItem(row, 0, idx_item)
            self.sub_table.setItem(row, 1, time_item)
            self.sub_table.setItem(row, 2, zh_item)
            self.sub_table.setItem(row, 3, en_item)

    def _on_save_edits(self) -> None:
        if not self.paths or not self._current_clip_id or not self._current_state:
            return
        updated_entries: list[BilingualSubtitleEntry] = []
        for row, orig in enumerate(self._current_state.entries):
            zh_item = self.sub_table.item(row, 2)
            en_item = self.sub_table.item(row, 3)
            zh = zh_item.text().strip() if zh_item else orig.zh
            en = en_item.text().strip() if en_item else orig.en
            updated_entries.append(
                BilingualSubtitleEntry(
                    index=row + 1,
                    start=orig.start,
                    end=orig.end,
                    zh=zh,
                    en=en,
                    uncertain=False,
                )
            )

        normalized = normalize_bilingual_entries(updated_entries)
        self._current_state.entries = normalized
        self._current_state.updated_at = utc_now_iso()
        save_subtitle_state(self._current_state, self.paths)
        bi_path = self.paths.clip_bilingual_srt(self._current_clip_id)
        write_text_atomic(bi_path, bilingual_entries_to_srt(normalized))
        self._load_preview(self._current_clip_id)
        self.status_label.setText(f"✓ 已保存 {self._current_clip_id} 的双语字幕修改")

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.clips_table.rowCount()):
            item = self.clips_table.item(row, 0)
            if item:
                item.setCheckState(state)

    def _selected_clip_ids(self) -> list[str]:
        ids: list[str] = []
        for row in range(self.clips_table.rowCount()):
            item = self.clips_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                cid = item.data(Qt.ItemDataRole.UserRole)
                if cid:
                    ids.append(str(cid))
        return ids

    def _on_batch_generate(self) -> None:
        if not self.project or not self.paths:
            return
        if self._task and self._task.is_running():
            return
        clip_ids = self._selected_clip_ids()
        if not clip_ids:
            QMessageBox.information(self, "未选择切片", "请先勾选需要生成字幕的视频切片。")
            return

        project = self.project
        paths = self.paths
        settings = self.settings
        skip_whisper = self.skip_whisper_cb.isChecked()
        whisper_service = self.whisper_service

        self.gen_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setValue(0)
        self.log_box.clear()

        def _work(progress_cb, log_cb, cancel_event):
            results: list[tuple[str, bool, str]] = []
            total = len(clip_ids)
            for idx, cid in enumerate(clip_ids):
                if cancel_event.is_set():
                    raise TaskCancelledError("任务已取消")
                mp4 = paths.clip_mp4(cid)
                if not mp4.exists():
                    results.append((cid, False, f"找不到视频文件: {mp4.name}"))
                    continue

                def _sub_prog(pct: int, msg: str, i=idx) -> None:
                    overall = int(((i + pct / 100.0) / total) * 100)
                    progress_cb(overall, f"[{i + 1}/{total}] {msg}")

                try:
                    generate_clip_subtitles(
                        cid,
                        mp4,
                        paths.clip_raw_srt(cid),
                        paths.clip_bilingual_srt(cid),
                        paths.clip_subtitle_state_json(cid),
                        settings,
                        whisper_service=whisper_service,
                        skip_whisper_if_exists=skip_whisper,
                        progress_cb=_sub_prog,
                        log_cb=log_cb,
                        cancel_event=cancel_event,
                    )
                    results.append((cid, True, ""))
                except TaskCancelledError:
                    raise
                except Exception as exc:
                    log_cb(f"[错误] {cid}: {exc}")
                    results.append((cid, False, str(exc)))
            return results

        task = self._task_manager.start(_work)
        self._task = task

        def _on_progress(pct: int, msg: str) -> None:
            self.progress_bar.setValue(pct)
            self.status_label.setText(msg)

        def _on_result(res: object) -> None:
            if not isinstance(res, list):
                return
            ok_count = 0
            for cid, ok, err in res:
                clip = project.get_clip(cid)
                if not clip:
                    continue
                if ok:
                    clip.subtitle_status = "done"
                    clip.raw_srt_path = f"subtitles/{cid}_raw.srt"
                    clip.bilingual_srt_path = f"subtitles/{cid}_bilingual.srt"
                    clip.subtitle_error = ""
                    ok_count += 1
                else:
                    clip.subtitle_status = "failed"
                    clip.subtitle_error = err
            refresh_project_stage_statuses(project, paths)
            save_project(project, paths)
            self.refresh_clips()
            self.project_updated.emit()
            self.status_label.setText(f"字幕生成完成：成功 {ok_count} / {len(res)}")

        def _on_error(err: str) -> None:
            self.status_label.setText(f"✗ 字幕生成失败: {err}")
            QMessageBox.warning(self, "字幕生成失败", err)

        def _on_cancelled() -> None:
            self.status_label.setText("字幕任务已取消")

        def _on_finished() -> None:
            self.gen_btn.setEnabled(True)
            self.cancel_btn.setEnabled(False)

        task.signals.progress.connect(_on_progress)
        task.signals.log.connect(self.log_box.appendPlainText)
        task.signals.result.connect(_on_result)
        task.signals.error.connect(_on_error)
        task.signals.cancelled.connect(_on_cancelled)
        task.signals.finished.connect(_on_finished)

    def _on_cancel(self) -> None:
        if self._task:
            self._task.cancel()
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("正在取消...")

    def _on_export_selected(self) -> None:
        if not self.paths:
            return
        clip_ids = self._selected_clip_ids()
        available = [
            self.paths.clip_bilingual_srt(cid)
            for cid in clip_ids
            if self.paths.clip_bilingual_srt(cid).exists()
        ]
        if not available:
            QMessageBox.information(self, "无可导出字幕", "所选切片尚未生成双语 SRT 字幕。")
            return
        dest_dir = QFileDialog.getExistingDirectory(self, "选择字幕导出目录", "")
        if not dest_dir:
            return
        target_root = Path(dest_dir)
        for src in available:
            shutil.copy2(src, target_root / src.name)
        QMessageBox.information(
            self,
            "导出成功",
            f"已导出 {len(available)} 个双语 SRT 文件到：\n{target_root}",
        )

    def _open_subtitles_dir(self) -> None:
        if self.paths:
            self.paths.subtitles_dir.mkdir(parents=True, exist_ok=True)
            open_in_file_manager(self.paths.subtitles_dir)

    def shutdown(self) -> None:
        self._task_manager.cancel_all_and_wait()
