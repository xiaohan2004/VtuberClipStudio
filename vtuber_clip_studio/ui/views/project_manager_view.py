"""Interface 1: Project Manager page for creating, opening, and deleting VOD projects."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio.models.project import ProjectData
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.paths import ProjectPaths, get_projects_dir
from vtuber_clip_studio.services.youtube_service import fetch_video_info, validate_youtube_url
from vtuber_clip_studio.storage.project_store import (
    create_project,
    delete_project,
    list_projects,
    refresh_project_stage_statuses,
)
from vtuber_clip_studio.ui.styles import open_in_file_manager, stage_label
from vtuber_clip_studio.utils.timecode import format_hms
from vtuber_clip_studio.workers.background_worker import RunningTask, TaskManager


class ProjectManagerView(QWidget):
    """Displays new-project creation bar and existing local projects table."""

    open_project_requested = Signal(object, object)  # (ProjectData, ProjectPaths)

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._task_manager = TaskManager(self)
        self._fetch_task: RunningTask | None = None
        self._projects: list[tuple[ProjectData, ProjectPaths]] = []

        self._build_ui()
        self.refresh_projects()

    def set_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self.refresh_projects()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        # Card 1: Create new project
        create_card = QFrame()
        create_card.setObjectName("Card")
        card_layout = QVBoxLayout(create_card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(10)

        title = QLabel("新建项目")
        title.setObjectName("SectionTitle")
        card_layout.addWidget(title)

        hint = QLabel("粘贴 YouTube 直播回放链接，软件会自动获取标题与时长，并在本地创建独立项目文件夹。")
        hint.setObjectName("MutedText")
        card_layout.addWidget(hint)

        input_row = QHBoxLayout()
        input_row.setSpacing(10)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("粘贴 YouTube 链接，例如 https://www.youtube.com/watch?v=...")
        self.url_edit.returnPressed.connect(self._on_create_project)
        input_row.addWidget(self.url_edit, 3)

        self.custom_name_edit = QLineEdit()
        self.custom_name_edit.setPlaceholderText("可选：自定义项目名（如 Kuro_VOD）")
        input_row.addWidget(self.custom_name_edit, 1)

        self.create_btn = QPushButton("获取视频信息并新建项目")
        self.create_btn.setObjectName("PrimaryBtn")
        self.create_btn.clicked.connect(self._on_create_project)
        input_row.addWidget(self.create_btn)
        card_layout.addLayout(input_row)

        self.create_progress = QProgressBar()
        self.create_progress.setRange(0, 0)
        self.create_progress.setVisible(False)
        card_layout.addWidget(self.create_progress)

        self.create_status = QLabel("")
        self.create_status.setObjectName("MutedText")
        card_layout.addWidget(self.create_status)

        root.addWidget(create_card)

        # Card 2: Existing projects list
        list_header = QHBoxLayout()
        list_title = QLabel("已有项目")
        list_title.setObjectName("SectionTitle")
        list_header.addWidget(list_title)

        self.count_label = QLabel("")
        self.count_label.setObjectName("MutedText")
        list_header.addWidget(self.count_label)
        list_header.addStretch(1)

        open_root_btn = QPushButton("打开项目总目录")
        open_root_btn.clicked.connect(self._open_projects_root)
        refresh_btn = QPushButton("刷新列表")
        refresh_btn.clicked.connect(self.refresh_projects)
        list_header.addWidget(open_root_btn)
        list_header.addWidget(refresh_btn)
        root.addLayout(list_header)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["项目名称 / 标题", "频道", "时长", "阶段进度", "更新时间", "操作"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(52)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 250)

        root.addWidget(self.table, 1)

    def _projects_dir(self):
        return get_projects_dir(custom_dir=self.settings.projects_dir)

    def _open_projects_root(self) -> None:
        root_dir = self._projects_dir()
        root_dir.mkdir(parents=True, exist_ok=True)
        open_in_file_manager(root_dir)

    def refresh_projects(self) -> None:
        proj_dir = self._projects_dir()
        self._projects = list_projects(proj_dir)
        self.table.setRowCount(len(self._projects))
        self.count_label.setText(f"共 {len(self._projects)} 个项目")

        for row, (project, paths) in enumerate(self._projects):
            refresh_project_stage_statuses(project, paths)
            title_item = QTableWidgetItem(project.name)
            title_item.setToolTip(f"{project.video_title}\n{paths.project_dir}")
            self.table.setItem(row, 0, title_item)

            ch_item = QTableWidgetItem(project.channel or "-")
            self.table.setItem(row, 1, ch_item)

            dur_item = QTableWidgetItem(format_hms(project.duration_seconds))
            dur_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 2, dur_item)

            st = project.stage_status
            progress_text = (
                f"转录:{stage_label(st.get('transcription', 'not_started'))} | "
                f"推荐:{stage_label(st.get('recommendations', 'not_started'))} | "
                f"切片:{stage_label(st.get('clips', 'not_started'))} | "
                f"字幕:{stage_label(st.get('subtitles', 'not_started'))}"
            )
            st_item = QTableWidgetItem(progress_text)
            self.table.setItem(row, 3, st_item)

            upd = (project.updated_at or "").replace("T", " ")[:19]
            upd_item = QTableWidgetItem(upd)
            self.table.setItem(row, 4, upd_item)

            actions = QWidget()
            action_layout = QHBoxLayout(actions)
            action_layout.setContentsMargins(6, 4, 6, 4)
            action_layout.setSpacing(6)

            open_btn = QPushButton("打开项目")
            open_btn.setObjectName("PrimaryBtn")
            open_btn.clicked.connect(lambda _c=False, p=project, pp=paths: self.open_project_requested.emit(p, pp))

            dir_btn = QPushButton("目录")
            dir_btn.clicked.connect(lambda _c=False, pp=paths: open_in_file_manager(pp.project_dir))

            del_btn = QPushButton("删除")
            del_btn.setObjectName("DangerBtn")
            del_btn.clicked.connect(lambda _c=False, p=project, pp=paths: self._on_delete_project(p, pp))

            action_layout.addWidget(open_btn)
            action_layout.addWidget(dir_btn)
            action_layout.addWidget(del_btn)
            self.table.setCellWidget(row, 5, actions)

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._projects):
            project, paths = self._projects[row]
            self.open_project_requested.emit(project, paths)

    def _on_create_project(self) -> None:
        if self._fetch_task and self._fetch_task.is_running():
            return
        url = self.url_edit.text().strip()
        try:
            valid_url = validate_youtube_url(url)
        except Exception as exc:
            QMessageBox.warning(self, "链接无效", str(exc))
            return

        custom_name = self.custom_name_edit.text().strip()
        self.create_btn.setEnabled(False)
        self.create_progress.setVisible(True)
        self.create_status.setText("正在通过 yt-dlp 获取 YouTube 视频信息...")
        self.create_status.setStyleSheet("color: #9aa5bc;")

        settings_snapshot = self.settings

        def _work(_p, _l, _c):
            return fetch_video_info(valid_url, settings_snapshot)

        task = self._task_manager.start(_work)
        self._fetch_task = task

        def _on_result(meta: object) -> None:
            try:
                project, paths = create_project(
                    self._projects_dir(),
                    meta if isinstance(meta, dict) else {"webpage_url": valid_url},
                    custom_name=custom_name,
                )
            except Exception as exc:
                QMessageBox.critical(self, "创建失败", f"创建项目文件夹失败：{exc}")
                return
            self.url_edit.clear()
            self.custom_name_edit.clear()
            self.create_status.setText(
                f"✓ 已创建项目：{project.name}（时长 {format_hms(project.duration_seconds)}）"
            )
            self.create_status.setStyleSheet("color: #4cc38a;")
            self.refresh_projects()
            self.open_project_requested.emit(project, paths)

        def _on_error(err: str) -> None:
            self.create_status.setText(f"✗ {err}")
            self.create_status.setStyleSheet("color: #f06e78;")
            QMessageBox.warning(self, "获取视频信息失败", err)

        def _on_done() -> None:
            self.create_btn.setEnabled(True)
            self.create_progress.setVisible(False)

        task.signals.result.connect(_on_result)
        task.signals.error.connect(_on_error)
        task.signals.finished.connect(_on_done)

    def _on_delete_project(self, project: ProjectData, paths: ProjectPaths) -> None:
        reply = QMessageBox.question(
            self,
            "确认删除项目",
            f"确定要删除项目「{project.name}」吗？\n\n这将永久删除整个本地文件夹：\n{paths.project_dir}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_project(paths.project_dir)
        except Exception as exc:
            QMessageBox.critical(self, "删除失败", f"无法删除项目目录：{exc}")
            return
        self.refresh_projects()

    def shutdown(self) -> None:
        self._task_manager.cancel_all_and_wait()
