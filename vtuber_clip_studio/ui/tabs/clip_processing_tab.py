"""Tab 3: Clip Processing (batch yt-dlp section download, FFmpeg MP4, embedded playback)."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSlider,
    QSplitter,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio.models.project import ClipRecord, ProjectData, next_clip_id
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.paths import ProjectPaths
from vtuber_clip_studio.services.errors import TaskCancelledError
from vtuber_clip_studio.services.youtube_service import (
    download_clip_section,
    extract_clip_stream_info,
)
from vtuber_clip_studio.storage.project_store import (
    refresh_project_stage_statuses,
    save_project,
)
from vtuber_clip_studio.ui.dialogs.add_clip_dialog import AddClipDialog
from vtuber_clip_studio.ui.styles import open_in_file_manager, open_with_default_app, stage_label
from vtuber_clip_studio.utils.timecode import format_hms, parse_timecode
from vtuber_clip_studio.workers.background_worker import RunningTask, TaskManager


class ClickableSeekSlider(QSlider):
    """Horizontal seek slider supporting click-to-jump and single-commit drag seeking."""

    seek_preview = Signal(int)
    seek_committed = Signal(int)

    def __init__(self, orientation: Qt.Orientation = Qt.Orientation.Horizontal, parent: QWidget | None = None) -> None:
        super().__init__(orientation, parent)
        self._dragging = False
        self.setMinimumHeight(24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def is_dragging(self) -> bool:
        return self._dragging

    def _pos_to_value(self, x: float) -> int:
        val = QStyle.sliderValueFromPosition(
            self.minimum(),
            self.maximum(),
            int(x),
            max(1, self.width()),
        )
        return max(self.minimum(), min(self.maximum(), int(val)))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > self.minimum():
            self._dragging = True
            val = self._pos_to_value(event.position().x())
            self.setValue(val)
            self.seek_preview.emit(val)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging and self.maximum() > self.minimum():
            val = self._pos_to_value(event.position().x())
            self.setValue(val)
            self.seek_preview.emit(val)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            val = self._pos_to_value(event.position().x())
            self.setValue(val)
            self._dragging = False
            self.seek_committed.emit(val)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ClipProcessingTab(QWidget):
    """Manage confirmed clips, batch download MP4 files, and preview video playback."""

    project_updated = Signal()
    clips_downloaded = Signal()
    _clip_status_signal = Signal(str, str, str)  # (clip_id, status, error_msg)

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.project: ProjectData | None = None
        self.paths: ProjectPaths | None = None
        self._task_manager = TaskManager(self)
        self._task: RunningTask | None = None
        self._updating_table = False
        self._playing_clip_path: str = ""
        self._seek_guard_until: float = 0.0

        # Embedded media player
        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.8)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)

        self._build_ui()
        self._connect_player()
        self._clip_status_signal.connect(self._on_clip_status_updated)

    def set_settings(self, settings: AppSettings) -> None:
        self.settings = settings

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        toolbar_card = QFrame()
        toolbar_card.setObjectName("Card")
        tb_layout = QVBoxLayout(toolbar_card)
        tb_layout.setContentsMargins(14, 12, 14, 12)
        tb_layout.setSpacing(8)

        row1 = QHBoxLayout()
        sel_all_btn = QPushButton("全选")
        sel_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        sel_none_btn = QPushButton("取消全选")
        sel_none_btn.clicked.connect(lambda: self._set_all_checked(False))
        add_btn = QPushButton("+ 手动添加片段")
        add_btn.clicked.connect(self._on_add_manual_clip)
        open_dir_btn = QPushButton("打开切片目录")
        open_dir_btn.clicked.connect(self._open_clips_dir)

        row1.addWidget(sel_all_btn)
        row1.addWidget(sel_none_btn)
        row1.addWidget(add_btn)
        row1.addWidget(open_dir_btn)
        row1.addStretch(1)

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel)
        row1.addWidget(self.cancel_btn)

        self.redownload_btn = QPushButton("重新下载选中")
        self.redownload_btn.clicked.connect(lambda: self._on_batch_download(force=True))
        row1.addWidget(self.redownload_btn)

        self.download_btn = QPushButton("批量下载选中片段")
        self.download_btn.setObjectName("PrimaryBtn")
        self.download_btn.clicked.connect(lambda: self._on_batch_download(force=False))
        row1.addWidget(self.download_btn)
        tb_layout.addLayout(row1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        tb_layout.addWidget(self.progress_bar)

        self.status_label = QLabel("在「2. 片段推荐」中确认片段，或手动添加切片时间段")
        self.status_label.setObjectName("MutedText")
        tb_layout.addWidget(self.status_label)
        root.addWidget(toolbar_card)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left side: Clips table + log
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["选择", "编号", "标题", "开始时间", "结束时间", "时长", "状态", "操作"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(7, 130)
        self.table.itemChanged.connect(self._on_table_item_changed)
        left_layout.addWidget(self.table, 3)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(105)
        self.log_box.setPlaceholderText("下载与 FFmpeg 处理日志...")
        left_layout.addWidget(self.log_box, 1)
        splitter.addWidget(left_widget)

        # Right side: Embedded video player
        player_card = QFrame()
        player_card.setObjectName("Card")
        pl = QVBoxLayout(player_card)
        pl.setContentsMargins(12, 12, 12, 12)
        pl.setSpacing(8)

        self.now_playing_label = QLabel("未选择视频")
        self.now_playing_label.setStyleSheet("font-weight: 600;")
        pl.addWidget(self.now_playing_label)

        self.video_widget = QVideoWidget()
        self.video_widget.setMinimumSize(320, 220)
        self.video_widget.setStyleSheet("background-color: #0b0d12; border-radius: 6px;")
        self.player.setVideoOutput(self.video_widget)
        pl.addWidget(self.video_widget, 1)

        self.seek_slider = ClickableSeekSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 0)
        self.seek_slider.seek_preview.connect(self._on_seek_preview)
        self.seek_slider.seek_committed.connect(self._on_seek_committed)
        pl.addWidget(self.seek_slider)

        ctrl = QHBoxLayout()
        self.play_pause_btn = QPushButton("播放")
        self.play_pause_btn.clicked.connect(self._toggle_play)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.clicked.connect(self.release_media)
        self.time_label = QLabel("00:00:00 / 00:00:00")
        self.time_label.setObjectName("MutedText")
        ctrl.addWidget(self.play_pause_btn)
        ctrl.addWidget(self.stop_btn)
        ctrl.addWidget(self.time_label, 1)

        ctrl.addWidget(QLabel("音量"))
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(75)
        self.volume_slider.valueChanged.connect(lambda v: self.audio_output.setVolume(v / 100.0))
        ctrl.addWidget(self.volume_slider)
        pl.addLayout(ctrl)

        ext_btn = QPushButton("用系统播放器打开")
        ext_btn.clicked.connect(self._open_current_in_system_player)
        pl.addWidget(ext_btn)

        splitter.addWidget(player_card)
        splitter.setSizes([640, 380])
        root.addWidget(splitter, 1)

    def _connect_player(self) -> None:
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.playbackStateChanged.connect(self._on_playback_state_changed)

    def release_media(self) -> None:
        """Stop playback and release file handle (critical on Windows before overwriting/deleting)."""
        self.player.stop()
        self.player.setSource(QUrl())
        self._playing_clip_path = ""
        self.now_playing_label.setText("未选择视频")
        self.time_label.setText("00:00:00 / 00:00:00")
        self.seek_slider.setRange(0, 0)

    def load_project(self, project: ProjectData, paths: ProjectPaths) -> None:
        self.release_media()
        self.project = project
        self.paths = paths
        self.log_box.clear()
        self.refresh_clips()

    def refresh_clips(self) -> None:
        self._updating_table = True
        try:
            clips = list(self.project.clips) if self.project else []
            self.table.setRowCount(len(clips))
            for row, clip in enumerate(clips):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                chk_item.setCheckState(
                    Qt.CheckState.Checked if clip.status != "done" else Qt.CheckState.Unchecked
                )
                chk_item.setData(Qt.ItemDataRole.UserRole, clip.clip_id)
                self.table.setItem(row, 0, chk_item)

                id_item = QTableWidgetItem(clip.clip_id)
                id_item.setFlags(id_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                id_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, 1, id_item)

                title_item = QTableWidgetItem(clip.title)
                self.table.setItem(row, 2, title_item)

                start_item = QTableWidgetItem(format_hms(clip.start_sec))
                start_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, 3, start_item)

                end_item = QTableWidgetItem(format_hms(clip.end_sec))
                end_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, 4, end_item)

                dur_item = QTableWidgetItem(f"{int(round(clip.duration_sec))}s")
                dur_item.setFlags(dur_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                dur_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, 5, dur_item)

                st_item = QTableWidgetItem(stage_label(clip.status))
                st_item.setFlags(st_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                st_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if clip.status == "done":
                    st_item.setForeground(Qt.GlobalColor.green)
                elif clip.status == "failed":
                    st_item.setForeground(Qt.GlobalColor.red)
                    st_item.setToolTip(clip.error_message)
                self.table.setItem(row, 6, st_item)

                actions = QWidget()
                al = QHBoxLayout(actions)
                al.setContentsMargins(4, 2, 4, 2)
                al.setSpacing(4)
                play_btn = QPushButton("播放")
                play_btn.setEnabled(
                    bool(self.paths and self.paths.clip_mp4(clip.clip_id).exists())
                )
                play_btn.clicked.connect(lambda _c=False, cid=clip.clip_id: self._play_clip(cid))
                del_btn = QPushButton("移除")
                del_btn.clicked.connect(lambda _c=False, cid=clip.clip_id: self._remove_clip(cid))
                al.addWidget(play_btn)
                al.addWidget(del_btn)
                self.table.setCellWidget(row, 7, actions)
        finally:
            self._updating_table = False

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table or not self.project or not self.paths:
            return
        col = item.column()
        if col not in (2, 3, 4):
            return
        row = item.row()
        id_item = self.table.item(row, 1)
        if not id_item:
            return
        clip = self.project.get_clip(id_item.text())
        if not clip:
            return

        if col == 2:
            clip.title = item.text().strip() or clip.clip_id
            save_project(self.project, self.paths)
            return

        try:
            new_val = parse_timecode(item.text())
        except ValueError as exc:
            QMessageBox.warning(self, "时间格式错误", str(exc))
            self.refresh_clips()
            return

        if col == 3:
            if new_val >= clip.end_sec:
                QMessageBox.warning(self, "时间范围无效", "开始时间必须小于结束时间。")
                self.refresh_clips()
                return
            clip.start_sec = new_val
        elif col == 4:
            if new_val <= clip.start_sec:
                QMessageBox.warning(self, "时间范围无效", "结束时间必须大于开始时间。")
                self.refresh_clips()
                return
            clip.end_sec = new_val

        save_project(self.project, self.paths)
        self._updating_table = True
        try:
            dur_item = self.table.item(row, 5)
            if dur_item:
                dur_item.setText(f"{int(round(clip.duration_sec))}s")
        finally:
            self._updating_table = False

    def _set_all_checked(self, checked: bool) -> None:
        self._updating_table = True
        try:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item:
                    item.setCheckState(state)
        finally:
            self._updating_table = False

    def _selected_clip_ids(self) -> list[str]:
        ids: list[str] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                cid = item.data(Qt.ItemDataRole.UserRole)
                if cid:
                    ids.append(str(cid))
        return ids

    def _on_add_manual_clip(self) -> None:
        if not self.project or not self.paths:
            return
        dlg = AddClipDialog(max_duration=self.project.duration_seconds, parent=self)
        if dlg.exec() != AddClipDialog.DialogCode.Accepted or not dlg.clip_spec:
            return
        title, start, end = dlg.clip_spec
        cid = next_clip_id(self.project)
        self.project.clips.append(
            ClipRecord(
                clip_id=cid,
                title=title,
                start_sec=start,
                end_sec=end,
                video_path=f"clips/{cid}.mp4",
                status="pending",
            )
        )
        refresh_project_stage_statuses(self.project, self.paths)
        save_project(self.project, self.paths)
        self.refresh_clips()
        self.project_updated.emit()

    def _remove_clip(self, clip_id: str) -> None:
        if not self.project or not self.paths:
            return
        clip = self.project.get_clip(clip_id)
        if not clip:
            return
        reply = QMessageBox.question(
            self,
            "确认移除",
            f"确定要从切片列表移除 {clip_id}（{clip.title}）吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        mp4 = self.paths.clip_mp4(clip_id)
        if self._playing_clip_path and self._playing_clip_path == str(mp4):
            self.release_media()
        self.project.clips = [c for c in self.project.clips if c.clip_id != clip_id]
        refresh_project_stage_statuses(self.project, self.paths)
        save_project(self.project, self.paths)
        self.refresh_clips()
        self.project_updated.emit()

    def _on_batch_download(self, *, force: bool = False) -> None:
        if not self.project or not self.paths:
            return
        if self._task and self._task.is_running():
            return
        selected_ids = self._selected_clip_ids()
        if not selected_ids:
            QMessageBox.information(self, "未选择片段", "请先勾选需要下载的切片。")
            return

        targets: list[ClipRecord] = []
        for cid in selected_ids:
            clip = self.project.get_clip(cid)
            if not clip:
                continue
            mp4 = self.paths.clip_mp4(cid)
            if not force and clip.status == "done" and mp4.exists():
                continue
            targets.append(clip)

        if not targets:
            self.status_label.setText("所选片段均已下载完成（如需覆盖请点击「重新下载选中」）")
            return

        # Release media player handle before overwriting any MP4 on Windows
        self.release_media()

        project = self.project
        paths = self.paths
        settings = self.settings
        snapshots = [(c.clip_id, c.start_sec, c.end_sec, c.title) for c in targets]

        self.download_btn.setEnabled(False)
        self.redownload_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setValue(0)
        self.log_box.clear()
        self.status_label.setText(f"正在准备下载 {len(targets)} 个片段...")
        self.log_box.appendPlainText(f"开始批量下载 {len(targets)} 个片段...")

        def _work(progress_cb, log_cb, cancel_event):
            total = len(snapshots)
            results: list[tuple[str, bool, str]] = []
            preloaded_info = None
            has_cached_video = paths.video_mp4.exists() and paths.video_mp4.stat().st_size > 0
            if not has_cached_video:
                try:
                    progress_cb(2, "正在解析 YouTube 视频流地址...")
                    log_cb("正在解析 YouTube 视频流地址...")
                    preloaded_info = extract_clip_stream_info(project.youtube_url, settings, log_cb=log_cb)
                except TaskCancelledError:
                    raise
                except Exception as exc:
                    log_cb(f"预解析视频流失败，将在单个片段中重试: {exc}")
            else:
                log_cb(f"检测到本地原视频缓存，直接本地切片: {paths.video_mp4.name}")

            for idx, (cid, start, end, _title) in enumerate(snapshots):
                if cancel_event.is_set():
                    raise TaskCancelledError("任务已取消")
                out_mp4 = paths.clip_mp4(cid)
                self._clip_status_signal.emit(cid, "downloading", "")

                def _clip_prog(pct: int, msg: str, i=idx) -> None:
                    overall = int(((i + pct / 100.0) / total) * 100)
                    progress_cb(overall, f"[{i + 1}/{total}] {msg}")

                try:
                    download_clip_section(
                        project.youtube_url,
                        start,
                        end,
                        out_mp4,
                        settings,
                        progress_cb=_clip_prog,
                        log_cb=log_cb,
                        cancel_event=cancel_event,
                        preloaded_info=preloaded_info,
                        source_video_cache_path=paths.video_mp4,
                    )
                    self._clip_status_signal.emit(cid, "done", "")
                    results.append((cid, True, ""))
                except TaskCancelledError:
                    self._clip_status_signal.emit(cid, "pending", "")
                    raise
                except Exception as exc:
                    log_cb(f"[错误] {cid}: {exc}")
                    self._clip_status_signal.emit(cid, "failed", str(exc))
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
            ok_count = sum(1 for _cid, ok, _err in res if ok)
            refresh_project_stage_statuses(project, paths)
            save_project(project, paths)
            self.refresh_clips()
            self.clips_downloaded.emit()
            self.project_updated.emit()
            self.progress_bar.setValue(100 if ok_count == len(res) else self.progress_bar.value())
            self.status_label.setText(f"批量下载结束：成功 {ok_count} / {len(res)}")

        def _on_error(err: str) -> None:
            first_line = (err or "").splitlines()[0].strip() if err else "未知错误"
            summary = first_line[:120] + ("..." if len(first_line) > 120 else "")
            self.status_label.setText(f"✗ 下载任务失败: {summary}")
            self.log_box.appendPlainText(f"[错误] {err}")
            QMessageBox.warning(self, "切片下载失败", err)

        def _on_cancelled() -> None:
            self.status_label.setText("下载已取消")
            self.log_box.appendPlainText("[提示] 用户已取消下载")
            self.refresh_clips()

        def _on_finished() -> None:
            self.download_btn.setEnabled(True)
            self.redownload_btn.setEnabled(True)
            self.cancel_btn.setEnabled(False)

        task.signals.progress.connect(_on_progress)
        task.signals.log.connect(self.log_box.appendPlainText)
        task.signals.result.connect(_on_result)
        task.signals.error.connect(_on_error)
        task.signals.cancelled.connect(_on_cancelled)
        task.signals.finished.connect(_on_finished)

    def _on_clip_status_updated(self, clip_id: str, status: str, error_msg: str) -> None:
        if not self.project or not self.paths:
            return
        clip = self.project.get_clip(clip_id)
        if not clip:
            return
        clip.status = status
        if status == "done":
            clip.video_path = f"clips/{clip_id}.mp4"
            clip.error_message = ""
        elif status == "failed":
            clip.error_message = error_msg
        elif status == "pending":
            clip.error_message = ""

        # Update that single row's status cell and play button immediately
        for row in range(self.table.rowCount()):
            id_item = self.table.item(row, 1)
            if id_item and id_item.text() == clip_id:
                st_item = self.table.item(row, 6)
                if st_item:
                    st_item.setText(stage_label(status))
                    if status == "done":
                        st_item.setForeground(Qt.GlobalColor.green)
                        st_item.setToolTip("")
                    elif status == "failed":
                        st_item.setForeground(Qt.GlobalColor.red)
                        st_item.setToolTip(error_msg)
                    elif status == "downloading":
                        st_item.setForeground(Qt.GlobalColor.cyan)
                    else:
                        st_item.setForeground(Qt.GlobalColor.white)
                actions = self.table.cellWidget(row, 7)
                if actions:
                    btns = actions.findChildren(QPushButton)
                    if btns:
                        btns[0].setEnabled(self.paths.clip_mp4(clip_id).exists())
                break

        if status in {"done", "failed"}:
            refresh_project_stage_statuses(self.project, self.paths)
            save_project(self.project, self.paths)
            self.clips_downloaded.emit()
            self.project_updated.emit()

    def _on_cancel(self) -> None:
        if self._task:
            self._task.cancel()
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("正在取消...")

    def _play_clip(self, clip_id: str) -> None:
        if not self.paths:
            return
        mp4 = self.paths.clip_mp4(clip_id)
        if not mp4.exists():
            QMessageBox.warning(self, "文件不存在", f"未找到视频文件：{mp4}")
            return
        self._playing_clip_path = str(mp4)
        self.now_playing_label.setText(f"正在播放: {mp4.name}")
        self.player.setSource(QUrl.fromLocalFile(str(mp4)))
        self.player.play()

    def _toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        self.play_pause_btn.setText(
            "暂停" if state == QMediaPlayer.PlaybackState.PlayingState else "播放"
        )

    def _on_seek_preview(self, pos_ms: int) -> None:
        dur_ms = self.player.duration()
        self.time_label.setText(f"{format_hms(pos_ms / 1000.0)} / {format_hms(dur_ms / 1000.0)}")

    def _on_seek_committed(self, pos_ms: int) -> None:
        self._seek_guard_until = time.monotonic() + 0.35
        self.seek_slider.setValue(pos_ms)
        dur_ms = self.player.duration()
        self.time_label.setText(f"{format_hms(pos_ms / 1000.0)} / {format_hms(dur_ms / 1000.0)}")
        self.player.setPosition(pos_ms)

    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            dur_ms = self.player.duration()
            if dur_ms > 0:
                self.seek_slider.setRange(0, dur_ms)

    def _on_position_changed(self, pos_ms: int) -> None:
        if self.seek_slider.is_dragging or time.monotonic() < self._seek_guard_until:
            return
        self.seek_slider.setValue(pos_ms)
        dur_ms = self.player.duration()
        self.time_label.setText(f"{format_hms(pos_ms / 1000.0)} / {format_hms(dur_ms / 1000.0)}")

    def _on_duration_changed(self, dur_ms: int) -> None:
        self.seek_slider.setRange(0, dur_ms)

    def _open_current_in_system_player(self) -> None:
        if self._playing_clip_path:
            from pathlib import Path

            open_with_default_app(Path(self._playing_clip_path))

    def _open_clips_dir(self) -> None:
        if self.paths:
            self.paths.clips_dir.mkdir(parents=True, exist_ok=True)
            open_in_file_manager(self.paths.clips_dir)

    def shutdown(self) -> None:
        self.release_media()
        self._task_manager.cancel_all_and_wait()
