"""Main application window hosting Project Manager and Project Workspace."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio import __app_name__, __version__
from vtuber_clip_studio.models.project import ProjectData
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.paths import ProjectPaths
from vtuber_clip_studio.storage.settings_store import load_settings
from vtuber_clip_studio.ui.dialogs.settings_dialog import SettingsDialog
from vtuber_clip_studio.ui.styles import APP_STYLESHEET
from vtuber_clip_studio.ui.views.project_manager_view import ProjectManagerView
from vtuber_clip_studio.ui.views.project_workspace_view import ProjectWorkspaceView


class MainWindow(QMainWindow):
    """Top-level window for Vtuber Clip Studio."""

    def __init__(self, settings: AppSettings | None = None) -> None:
        super().__init__()
        self.settings = settings if settings is not None else load_settings()
        self.setWindowTitle(f"{__app_name__} v{__version__}")
        self.resize(1240, 800)
        self.setStyleSheet(APP_STYLESHEET)

        self._build_ui()

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Global top bar
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_bar.setFixedHeight(52)
        tl = QHBoxLayout(top_bar)
        tl.setContentsMargins(16, 0, 16, 0)
        tl.setSpacing(12)

        self.back_btn = QPushButton("← 返回项目列表")
        self.back_btn.setVisible(False)
        self.back_btn.clicked.connect(self.show_project_manager)
        tl.addWidget(self.back_btn)

        app_label = QLabel(__app_name__)
        app_label.setObjectName("AppTitle")
        tl.addWidget(app_label)

        self.breadcrumb_label = QLabel("")
        self.breadcrumb_label.setObjectName("MutedText")
        tl.addWidget(self.breadcrumb_label, 1)

        settings_btn = QPushButton("⚙ 设置")
        settings_btn.clicked.connect(self._open_settings)
        tl.addWidget(settings_btn)
        root.addWidget(top_bar)

        # View stack: 0 = Project Manager, 1 = Project Workspace
        self.stack = QStackedWidget()
        self.manager_view = ProjectManagerView(self.settings)
        self.workspace_view = ProjectWorkspaceView(self.settings)
        self.stack.addWidget(self.manager_view)
        self.stack.addWidget(self.workspace_view)
        root.addWidget(self.stack, 1)

        self.setCentralWidget(central)

        self.manager_view.open_project_requested.connect(self.open_project)
        self.workspace_view.project_changed.connect(self.manager_view.refresh_projects)

    def open_project(self, project: ProjectData, paths: ProjectPaths) -> None:
        self.workspace_view.load_project(project, paths)
        self.stack.setCurrentIndex(1)
        self.back_btn.setVisible(True)
        self.breadcrumb_label.setText(f"/  {project.name}")

    def show_project_manager(self) -> None:
        self.workspace_view.release_media()
        self.manager_view.refresh_projects()
        self.stack.setCurrentIndex(0)
        self.back_btn.setVisible(False)
        self.breadcrumb_label.setText("")

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, parent=self)
        if dlg.exec() == SettingsDialog.DialogCode.Accepted and dlg.saved_settings is not None:
            self.settings = dlg.saved_settings
            self.manager_view.set_settings(self.settings)
            self.workspace_view.set_settings(self.settings)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.manager_view.shutdown()
        self.workspace_view.shutdown()
        super().closeEvent(event)
