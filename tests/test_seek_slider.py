"""Offscreen Qt tests for ClickableSeekSlider click-to-seek, drag-commit, and guard."""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.ui.tabs.clip_processing_tab import (
    ClickableSeekSlider,
    ClipProcessingTab,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _mouse_event(ev_type: QEvent.Type, x: float, y: float = 12.0, btn=Qt.MouseButton.LeftButton):
    pos = QPointF(x, y)
    buttons = btn if ev_type != QEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    return QMouseEvent(ev_type, pos, pos, btn, buttons, Qt.KeyboardModifier.NoModifier)


def test_clickable_seek_slider_click_and_drag(qapp) -> None:
    slider = ClickableSeekSlider(Qt.Orientation.Horizontal)
    slider.resize(200, 24)
    slider.setRange(0, 10000)

    previews: list[int] = []
    commits: list[int] = []
    slider.seek_preview.connect(previews.append)
    slider.seek_committed.connect(commits.append)

    # Press near middle -> preview emitted, not yet committed
    slider.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, 100.0))
    assert slider.is_dragging is True
    assert len(previews) == 1
    assert 4000 <= previews[0] <= 6000
    assert commits == []

    # Drag to ~75% -> preview updated, still no commit
    slider.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, 150.0))
    assert len(previews) == 2
    assert previews[1] > previews[0]
    assert commits == []

    # Release -> single commit with final position
    slider.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, 150.0))
    assert slider.is_dragging is False
    assert len(commits) == 1
    assert commits[0] == slider.value()


def test_clip_processing_tab_seek_guard_blocks_stale_position(qapp, monkeypatch) -> None:
    tab = ClipProcessingTab(AppSettings())
    tab.seek_slider.setRange(0, 30000)

    set_positions: list[int] = []
    monkeypatch.setattr(tab.player, "setPosition", set_positions.append)

    tab._on_seek_committed(15000)
    assert set_positions == [15000]
    assert tab.seek_slider.value() == 15000

    # Stale position tick immediately after seek must NOT snap slider back
    tab._on_position_changed(2000)
    assert tab.seek_slider.value() == 15000

    # Once guard window expires, normal updates apply again
    tab._seek_guard_until = time.monotonic() - 1.0
    tab._on_position_changed(15500)
    assert tab.seek_slider.value() == 15500
    tab.shutdown()
