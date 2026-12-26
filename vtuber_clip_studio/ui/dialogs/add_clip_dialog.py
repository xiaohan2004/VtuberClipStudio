"""Dialog to manually add a custom clip range."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio.utils.timecode import format_hms, parse_timecode


class AddClipDialog(QDialog):
    """Collects title, start time, and end time for a manual clip."""

    def __init__(self, max_duration: float = 0.0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("手动添加切片")
        self.resize(400, 200)
        self._max_duration = max_duration
        self.clip_spec: tuple[str, float, float] | None = None

        root = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("例如：突然破防大笑")
        form.addRow("片段标题:", self.title_edit)

        self.start_edit = QLineEdit("00:00:00")
        self.start_edit.setPlaceholderText("HH:MM:SS 或 MM:SS")
        form.addRow("开始时间:", self.start_edit)

        default_end = format_hms(min(60.0, max_duration)) if max_duration > 0 else "00:01:00"
        self.end_edit = QLineEdit(default_end)
        self.end_edit.setPlaceholderText("HH:MM:SS 或 MM:SS")
        form.addRow("结束时间:", self.end_edit)

        root.addLayout(form)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("添加片段")
        ok_btn.setObjectName("PrimaryBtn")
        ok_btn.clicked.connect(self._on_accept)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(ok_btn)
        root.addLayout(buttons)

    def _on_accept(self) -> None:
        try:
            start = parse_timecode(self.start_edit.text())
            end = parse_timecode(self.end_edit.text())
        except ValueError as exc:
            QMessageBox.warning(self, "时间格式错误", str(exc))
            return

        if end <= start:
            QMessageBox.warning(self, "时间范围无效", "结束时间必须大于开始时间。")
            return
        if self._max_duration > 0 and end > self._max_duration + 1.0:
            end = self._max_duration

        title = self.title_edit.text().strip() or f"手动片段 {format_hms(start)}"
        self.clip_spec = (title, start, end)
        self.accept()
