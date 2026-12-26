"""Interface 2: Inside-project workspace hosting the 4 workflow tabs."""

from __future__ import annotations

from PySide6.QtCore import QSize, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio.models.project import ProjectData
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.paths import ProjectPaths
from vtuber_clip_studio.services.whisper_service import WhisperService
from vtuber_clip_studio.ui.styles import open_in_file_manager, stage_label
from vtuber_clip_studio.ui.tabs.clip_processing_tab import ClipProcessingTab
from vtuber_clip_studio.ui.tabs.recommendations_tab import RecommendationsTab
from vtuber_clip_studio.ui.tabs.subtitle_export_tab import SubtitleExportTab
from vtuber_clip_studio.ui.tabs.transcription_tab import TranscriptionTab
from vtuber_clip_studio.utils.timecode import format_hms


class ProjectWorkspaceView(QWidget):
    """Project workspace with sidebar navigation and 4 workflow tabs."""

    project_changed = Signal()

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.whisper_service = WhisperService()
        self.project: ProjectData | None = None
        self.paths: ProjectPaths | None = None

        self._build_ui()
        self._connect_signals()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Sidebar navigation
        nav_frame = QFrame()
        nav_frame.setObjectName("SideNav")
        nav_frame.setFixedWidth(224)
        nav_layout = QVBoxLayout(nav_frame)
        nav_layout.setContentsMargins(8, 16, 8, 16)
        nav_layout.setSpacing(10)

        nav_title = QLabel("工作流程")
        nav_title.setObjectName("MutedText")
        nav_title.setContentsMargins(10, 0, 0, 4)
        nav_layout.addWidget(nav_title)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("NavList")
        self.nav_list.setIconSize(QSize(18, 18))
        for label in (
            "1. 完整转录",
            "2. 片段推荐",
            "3. 切片处理",
            "4. 字幕导出",
        ):
            item = QListWidgetItem(label)
            item.setSizeHint(QSize(200, 56))
            self.nav_list.addItem(item)
        self.nav_list.setCurrentRow(0)
        nav_layout.addWidget(self.nav_list, 1)

        self.open_folder_btn = QPushButton("打开项目文件夹")
        self.open_folder_btn.clicked.connect(self._open_project_folder)
        nav_layout.addWidget(self.open_folder_btn)
        root.addWidget(nav_frame)

        # Right area: project header + stacked tab content
        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        header = QFrame()
        header.setObjectName("TopBar")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 10, 18, 10)
        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        self.proj_title_label = QLabel("未打开项目")
        self.proj_title_label.setObjectName("SectionTitle")
        self.proj_meta_label = QLabel("")
        self.proj_meta_label.setObjectName("MutedText")
        info_col.addWidget(self.proj_title_label)
        info_col.addWidget(self.proj_meta_label)
        hl.addLayout(info_col, 1)
        cl.addWidget(header)

        self.stack = QStackedWidget()
        self.transcription_tab = TranscriptionTab(self.settings, self.whisper_service)
        self.recommendations_tab = RecommendationsTab(self.settings)
        self.clip_processing_tab = ClipProcessingTab(self.settings)
        self.subtitle_export_tab = SubtitleExportTab(self.settings, self.whisper_service)

        self.stack.addWidget(self.transcription_tab)
        self.stack.addWidget(self.recommendations_tab)
        self.stack.addWidget(self.clip_processing_tab)
        self.stack.addWidget(self.subtitle_export_tab)
        cl.addWidget(self.stack, 1)
        root.addWidget(content, 1)

    def _connect_signals(self) -> None:
        self.nav_list.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.transcription_tab.transcript_ready.connect(self.recommendations_tab.set_transcript)
        self.recommendations_tab.clips_synced.connect(self.clip_processing_tab.refresh_clips)
        self.clip_processing_tab.clips_downloaded.connect(self.subtitle_export_tab.refresh_clips)

        for tab in (
            self.transcription_tab,
            self.recommendations_tab,
            self.clip_processing_tab,
            self.subtitle_export_tab,
        ):
            tab.project_updated.connect(self._on_project_updated)

    def set_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self.transcription_tab.set_settings(settings)
        self.recommendations_tab.set_settings(settings)
        self.clip_processing_tab.set_settings(settings)
        self.subtitle_export_tab.set_settings(settings)

    def load_project(self, project: ProjectData, paths: ProjectPaths) -> None:
        self.project = project
        self.paths = paths
        self._refresh_header_and_nav()
        self.transcription_tab.load_project(project, paths)
        self.recommendations_tab.load_project(project, paths)
        self.clip_processing_tab.load_project(project, paths)
        self.subtitle_export_tab.load_project(project, paths)
        self.nav_list.setCurrentRow(0)

    def release_media(self) -> None:
        self.clip_processing_tab.release_media()

    def _on_project_updated(self) -> None:
        self._refresh_header_and_nav()
        self.project_changed.emit()

    def _refresh_header_and_nav(self) -> None:
        if not self.project:
            return
        p = self.project
        self.proj_title_label.setText(p.name)
        meta_parts = []
        if p.channel:
            meta_parts.append(p.channel)
        meta_parts.append(f"时长 {format_hms(p.duration_seconds)}")
        if p.youtube_url:
            meta_parts.append(p.youtube_url)
        self.proj_meta_label.setText("  |  ".join(meta_parts))

        st = p.stage_status
        nav_labels = [
            f"1. 完整转录\n    {stage_label(st.get('transcription', 'not_started'))}",
            f"2. 片段推荐\n    {stage_label(st.get('recommendations', 'not_started'))}",
            f"3. 切片处理\n    {stage_label(st.get('clips', 'not_started'))}",
            f"4. 字幕导出\n    {stage_label(st.get('subtitles', 'not_started'))}",
        ]
        for idx, text in enumerate(nav_labels):
            item = self.nav_list.item(idx)
            if item:
                item.setText(text)

    def _open_project_folder(self) -> None:
        if self.paths:
            open_in_file_manager(self.paths.project_dir)

    def shutdown(self) -> None:
        self.transcription_tab.shutdown()
        self.recommendations_tab.shutdown()
        self.clip_processing_tab.shutdown()
        self.subtitle_export_tab.shutdown()
