"""Modern dark studio stylesheet and shared UI helper utilities."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt

APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #14171f;
    color: #e6eaf2;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}

QWidget {
    color: #e6eaf2;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}

QFrame#TopBar {
    background-color: #1a1f2b;
    border-bottom: 1px solid #2a3142;
}

QLabel#AppTitle {
    font-size: 17px;
    font-weight: 700;
    color: #f3f6fc;
}

QLabel#SectionTitle {
    font-size: 15px;
    font-weight: 600;
    color: #f0f4ff;
}

QLabel#MutedText {
    color: #9aa5bc;
    font-size: 12px;
}

QFrame#Card {
    background-color: #1b202c;
    border: 1px solid #2b3346;
    border-radius: 10px;
}

QFrame#SideNav {
    background-color: #181c26;
    border-right: 1px solid #2a3142;
}

QPushButton {
    background-color: #283044;
    color: #e6eaf2;
    border: 1px solid #39445f;
    border-radius: 6px;
    padding: 6px 14px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #323c55;
    border-color: #4f5e82;
}
QPushButton:pressed {
    background-color: #232a3b;
}
QPushButton:disabled {
    background-color: #1e2330;
    color: #667085;
    border-color: #2a3142;
}

QPushButton#PrimaryBtn {
    background-color: #5b6ef5;
    border-color: #6c7ef7;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background-color: #6c7ef7;
}
QPushButton#PrimaryBtn:pressed {
    background-color: #4b5de0;
}
QPushButton#PrimaryBtn:disabled {
    background-color: #2f3654;
    border-color: #384061;
    color: #7e88a6;
}

QPushButton#SuccessBtn {
    background-color: #1f7a53;
    border-color: #289466;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#SuccessBtn:hover {
    background-color: #269163;
}

QPushButton#DangerBtn {
    background-color: #8f2d38;
    border-color: #ad3846;
    color: #ffffff;
}
QPushButton#DangerBtn:hover {
    background-color: #ab3643;
}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {
    background-color: #11151d;
    border: 1px solid #313a4f;
    border-radius: 6px;
    padding: 6px 10px;
    color: #e6eaf2;
    selection-background-color: #5b6ef5;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {
    border-color: #6c7ef7;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #1b202c;
    border: 1px solid #39445f;
    selection-background-color: #5b6ef5;
    color: #e6eaf2;
}

QTableWidget, QListWidget {
    background-color: #161a24;
    alternate-background-color: #1b202c;
    border: 1px solid #2b3346;
    border-radius: 8px;
    gridline-color: #252c3c;
    color: #e6eaf2;
}
QTableWidget::item, QListWidget::item {
    padding: 6px;
}
QTableWidget::item:selected, QListWidget::item:selected {
    background-color: #2e3b64;
    color: #ffffff;
}

QHeaderView::section {
    background-color: #202636;
    color: #c5cde0;
    padding: 7px 8px;
    border: none;
    border-right: 1px solid #2b3346;
    border-bottom: 1px solid #2b3346;
    font-weight: 600;
}

QProgressBar {
    background-color: #11151d;
    border: 1px solid #2b3346;
    border-radius: 6px;
    text-align: center;
    color: #e6eaf2;
    min-height: 20px;
}
QProgressBar::chunk {
    background-color: #5b6ef5;
    border-radius: 5px;
}

QTabWidget::pane {
    border: 1px solid #2b3346;
    border-radius: 8px;
    background-color: #181c26;
}
QTabBar::tab {
    background-color: #1e2433;
    color: #a9b3c9;
    border: 1px solid #2b3346;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 7px 14px;
    margin-right: 3px;
}
QTabBar::tab:selected {
    background-color: #293247;
    color: #ffffff;
    font-weight: 600;
}

QGroupBox {
    border: 1px solid #2b3346;
    border-radius: 8px;
    margin-top: 10px;
    padding-top: 12px;
    font-weight: 600;
    color: #d6dceb;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}

QListWidget#NavList {
    background-color: transparent;
    border: none;
    outline: none;
}
QListWidget#NavList::item {
    border-radius: 8px;
    padding: 8px 12px;
    margin: 3px 8px;
    color: #b7c1d6;
}
QListWidget#NavList::item:selected {
    background-color: #2c385e;
    color: #ffffff;
    font-weight: 600;
}
QListWidget#NavList::item:hover {
    background-color: #232a3c;
}

QScrollBar:vertical {
    background: #14171f;
    width: 10px;
    border-radius: 5px;
}
QScrollBar::handle:vertical {
    background: #364057;
    min-height: 24px;
    border-radius: 5px;
}
QScrollBar::handle:vertical:hover {
    background: #4b5878;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}

QSlider::groove:horizontal {
    height: 6px;
    background: #2b3346;
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: #5b6ef5;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    width: 14px;
    height: 14px;
    margin: -4px 0;
    border-radius: 7px;
    background: #eef1f8;
}
"""

STAGE_LABELS = {
    "not_started": "未开始",
    "pending": "待处理",
    "partial": "部分完成",
    "done": "已完成",
    "failed": "失败",
    "downloading": "下载中",
    "transcribing": "识别中",
    "proofreading": "校对中",
    "translating": "翻译中",
}


def stage_label(status: str) -> str:
    return STAGE_LABELS.get(status, status or "未开始")


def open_in_file_manager(path: Path) -> None:
    """Open a directory or file in Windows Explorer / OS default handler."""
    target = Path(path)
    if not target.exists():
        return
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def open_with_default_app(path: Path) -> None:
    open_in_file_manager(path)


def align_center() -> Qt.AlignmentFlag:
    return Qt.AlignmentFlag.AlignCenter
