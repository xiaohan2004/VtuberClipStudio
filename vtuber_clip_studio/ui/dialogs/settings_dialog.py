"""Application settings dialog with DPAPI-backed API key storage and connectivity test."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vtuber_clip_studio.models.settings import (
    API_PRESETS,
    WHISPER_MODEL_SIZES,
    AppSettings,
)
from vtuber_clip_studio.services.ai_client import test_connection
from vtuber_clip_studio.services.ffmpeg_service import find_ffmpeg
from vtuber_clip_studio.services.youtube_service import (
    get_yt_dlp_diagnostics,
    upgrade_yt_dlp,
)
from vtuber_clip_studio.storage.settings_store import save_settings
from vtuber_clip_studio.workers.background_worker import RunningTask, TaskManager


class SettingsDialog(QDialog):
    """Modal dialog for editing AI API, Whisper, and tool settings."""

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("设置 - Vtuber Clip Studio")
        self.resize(620, 480)
        self._settings = settings
        self._task_manager = TaskManager(self)
        self._test_task: RunningTask | None = None
        self.saved_settings: AppSettings | None = None

        self._build_ui()
        self._load_values(settings)
        self._refresh_ffmpeg_status()
        self._refresh_ytdlp_status()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        tabs = QTabWidget()
        tabs.addTab(self._build_ai_tab(), "AI API 配置")
        tabs.addTab(self._build_whisper_tab(), "Whisper 本地识别")
        tabs.addTab(self._build_tools_tab(), "工具与网络")
        root.addWidget(tabs, 1)

        footer = QHBoxLayout()
        note = QLabel("API Key 通过 Windows DPAPI 加密保存在本地 config/settings.json")
        note.setObjectName("MutedText")
        footer.addWidget(note, 1)

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("保存设置")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._on_save)
        footer.addWidget(cancel_btn)
        footer.addWidget(save_btn)
        root.addLayout(footer)

    def _build_ai_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(12)

        self.preset_combo = QComboBox()
        for name in API_PRESETS:
            self.preset_combo.addItem(name)
        self.preset_combo.currentTextChanged.connect(self._on_preset_changed)
        form.addRow("服务商预设:", self.preset_combo)

        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("例如 https://api.openai.com/v1")
        form.addRow("API Base URL:", self.base_url_edit)

        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("例如 gpt-4o-mini / deepseek-chat / gemini-2.5-flash")
        form.addRow("模型名称:", self.model_edit)

        key_row = QHBoxLayout()
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("输入 API Key（本地 Ollama 可留空）")
        self.toggle_key_btn = QPushButton("显示")
        self.toggle_key_btn.setCheckable(True)
        self.toggle_key_btn.toggled.connect(self._toggle_api_key_visibility)
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(self.toggle_key_btn)
        form.addRow("API Key:", key_row)

        self.temp_spin = QDoubleSpinBox()
        self.temp_spin.setRange(0.0, 2.0)
        self.temp_spin.setSingleStep(0.1)
        self.temp_spin.setDecimals(1)
        form.addRow("Temperature:", self.temp_spin)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(15, 600)
        self.timeout_spin.setSuffix(" 秒")
        form.addRow("请求超时:", self.timeout_spin)

        test_row = QHBoxLayout()
        self.test_btn = QPushButton("测试连接")
        self.test_btn.clicked.connect(self._on_test_connection)
        self.test_status_label = QLabel("")
        self.test_status_label.setWordWrap(True)
        test_row.addWidget(self.test_btn)
        test_row.addWidget(self.test_status_label, 1)
        form.addRow("连通性测试:", test_row)

        return page

    def _build_whisper_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(12)

        self.whisper_model_combo = QComboBox()
        for m in WHISPER_MODEL_SIZES:
            self.whisper_model_combo.addItem(m)
        form.addRow("默认模型大小:", self.whisper_model_combo)

        self.device_combo = QComboBox()
        self.device_combo.addItem("auto（优先 CUDA，失败自动回退 CPU）", "auto")
        self.device_combo.addItem("cuda（NVIDIA GPU）", "cuda")
        self.device_combo.addItem("cpu（仅 CPU）", "cpu")
        form.addRow("计算设备:", self.device_combo)

        self.compute_combo = QComboBox()
        for val in ("auto", "int8_float16", "float16", "int8"):
            self.compute_combo.addItem(val, val)
        form.addRow("量化精度:", self.compute_combo)

        self.vad_checkbox = QCheckBox("启用 VAD 静音过滤（推荐，减少幻听和空段）")
        form.addRow("VAD 过滤:", self.vad_checkbox)

        tip = QLabel(
            "提示：4GB 显存显卡建议使用 small 或 medium 模型，\n"
            "compute_type 选择 auto（CUDA 下默认 int8_float16）。"
        )
        tip.setObjectName("MutedText")
        form.addRow("", tip)
        return page

    def _build_tools_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(12)

        ff_row = QHBoxLayout()
        self.ffmpeg_edit = QLineEdit()
        self.ffmpeg_edit.setPlaceholderText("留空则自动从系统 PATH 检测")
        self.ffmpeg_edit.textChanged.connect(self._refresh_ffmpeg_status)
        browse_ff_btn = QPushButton("浏览...")
        browse_ff_btn.clicked.connect(self._browse_ffmpeg)
        ff_row.addWidget(self.ffmpeg_edit, 1)
        ff_row.addWidget(browse_ff_btn)
        form.addRow("FFmpeg 路径:", ff_row)

        self.ffmpeg_badge = QLabel("")
        self.ffmpeg_badge.setObjectName("MutedText")
        form.addRow("FFmpeg 检测:", self.ffmpeg_badge)

        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("可选，例如 http://127.0.0.1:7890")
        form.addRow("yt-dlp 代理:", self.proxy_edit)

        self.ytdlp_badge = QLabel("")
        self.ytdlp_badge.setObjectName("MutedText")
        self.ytdlp_badge.setWordWrap(True)
        form.addRow("yt-dlp 环境:", self.ytdlp_badge)

        upd_row = QHBoxLayout()
        self.update_ytdlp_btn = QPushButton("更新 yt-dlp")
        self.update_ytdlp_btn.clicked.connect(self._on_update_ytdlp)
        self.nightly_cb = QCheckBox("包含 nightly 版")
        upd_row.addWidget(self.update_ytdlp_btn)
        upd_row.addWidget(self.nightly_cb)
        upd_row.addStretch(1)
        form.addRow("组件更新:", upd_row)

        self.cookies_combo = QComboBox()
        self.cookies_combo.setEditable(True)
        for browser in ("", "chrome", "edge", "firefox", "brave"):
            self.cookies_combo.addItem(browser)
        form.addRow("Cookies 浏览器:", self.cookies_combo)

        proj_row = QHBoxLayout()
        self.projects_dir_edit = QLineEdit()
        self.projects_dir_edit.setPlaceholderText("默认为软件目录下的 projects")
        browse_proj_btn = QPushButton("浏览...")
        browse_proj_btn.clicked.connect(self._browse_projects_dir)
        proj_row.addWidget(self.projects_dir_edit, 1)
        proj_row.addWidget(browse_proj_btn)
        form.addRow("项目保存目录:", proj_row)

        self.window_min_spin = QSpinBox()
        self.window_min_spin.setRange(2, 20)
        self.window_min_spin.setSuffix(" 分钟")
        form.addRow("推荐分析窗口:", self.window_min_spin)

        self.overlap_sec_spin = QSpinBox()
        self.overlap_sec_spin.setRange(0, 120)
        self.overlap_sec_spin.setSuffix(" 秒")
        form.addRow("窗口重叠时长:", self.overlap_sec_spin)

        return page

    def _load_values(self, s: AppSettings) -> None:
        self.base_url_edit.setText(s.api_base_url)
        self.model_edit.setText(s.api_model)
        self.api_key_edit.setText(s.api_key)
        self.temp_spin.setValue(s.api_temperature)
        self.timeout_spin.setValue(s.api_timeout_seconds)

        # Match preset silently
        self.preset_combo.blockSignals(True)
        matched = "自定义"
        for name, (url, model) in API_PRESETS.items():
            if url and url.rstrip("/") == s.api_base_url.rstrip("/") and (not model or model == s.api_model):
                matched = name
                break
        self.preset_combo.setCurrentText(matched)
        self.preset_combo.blockSignals(False)

        self.whisper_model_combo.setCurrentText(s.whisper_model_size)
        dev_idx = self.device_combo.findData(s.whisper_device)
        self.device_combo.setCurrentIndex(max(0, dev_idx))
        comp_idx = self.compute_combo.findData(s.whisper_compute_type)
        self.compute_combo.setCurrentIndex(max(0, comp_idx))
        self.vad_checkbox.setChecked(s.whisper_vad_filter)

        self.ffmpeg_edit.setText(s.ffmpeg_path)
        self.proxy_edit.setText(s.yt_dlp_proxy)
        self.cookies_combo.setCurrentText(s.yt_dlp_cookies_browser)
        self.projects_dir_edit.setText(s.projects_dir)
        self.window_min_spin.setValue(s.recommend_window_minutes)
        self.overlap_sec_spin.setValue(s.recommend_overlap_seconds)

    def _collect_values(self) -> AppSettings:
        return AppSettings(
            api_base_url=self.base_url_edit.text().strip(),
            api_model=self.model_edit.text().strip(),
            api_key=self.api_key_edit.text().strip(),
            api_temperature=float(self.temp_spin.value()),
            api_timeout_seconds=int(self.timeout_spin.value()),
            whisper_model_size=self.whisper_model_combo.currentText(),
            whisper_device=str(self.device_combo.currentData() or "auto"),
            whisper_compute_type=str(self.compute_combo.currentData() or "auto"),
            whisper_vad_filter=self.vad_checkbox.isChecked(),
            ffmpeg_path=self.ffmpeg_edit.text().strip(),
            yt_dlp_proxy=self.proxy_edit.text().strip(),
            yt_dlp_cookies_browser=self.cookies_combo.currentText().strip(),
            projects_dir=self.projects_dir_edit.text().strip() or "projects",
            recommend_window_minutes=int(self.window_min_spin.value()),
            recommend_overlap_seconds=int(self.overlap_sec_spin.value()),
        )

    def _on_preset_changed(self, preset_name: str) -> None:
        url, model = API_PRESETS.get(preset_name, ("", ""))
        if url:
            self.base_url_edit.setText(url)
        if model:
            self.model_edit.setText(model)

    def _toggle_api_key_visibility(self, checked: bool) -> None:
        self.api_key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )
        self.toggle_key_btn.setText("隐藏" if checked else "显示")

    def _browse_ffmpeg(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 ffmpeg.exe",
            "",
            "可执行文件 (ffmpeg.exe);;所有文件 (*)",
        )
        if file_path:
            self.ffmpeg_edit.setText(file_path)

    def _browse_projects_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择项目保存目录", "")
        if folder:
            self.projects_dir_edit.setText(folder)

    def _refresh_ffmpeg_status(self) -> None:
        found = find_ffmpeg(self.ffmpeg_edit.text().strip())
        if found:
            self.ffmpeg_badge.setText(f"✓ 已检测到: {found}")
            self.ffmpeg_badge.setStyleSheet("color: #4cc38a;")
        else:
            self.ffmpeg_badge.setText("✗ 未检测到 FFmpeg，请安装或手动选择路径")
            self.ffmpeg_badge.setStyleSheet("color: #f06e78;")

    def _refresh_ytdlp_status(self) -> None:
        info = get_yt_dlp_diagnostics()
        ver = info.get("version") or "未安装"
        ejs_txt = "已安装" if info.get("ejs_installed") else "未安装"
        rts = info.get("js_runtimes") or {}
        rt_txt = ", ".join(f"{name} ({path})" for name, path in rts.items()) if rts else "未检测到"
        if ver != "未安装" and info.get("ejs_installed") and rts:
            self.ytdlp_badge.setText(f"✓ yt-dlp {ver} | yt-dlp-ejs {ejs_txt} | JS: {rt_txt}")
            self.ytdlp_badge.setStyleSheet("color: #4cc38a;")
        else:
            self.ytdlp_badge.setText(f"! yt-dlp {ver} | yt-dlp-ejs {ejs_txt} | JS: {rt_txt}")
            self.ytdlp_badge.setStyleSheet("color: #e6b85c;")

    def _on_update_ytdlp(self) -> None:
        if self._test_task and self._test_task.is_running():
            return
        include_nightly = self.nightly_cb.isChecked()
        self.update_ytdlp_btn.setEnabled(False)
        self.ytdlp_badge.setText("正在更新 yt-dlp[default,deno]...")
        self.ytdlp_badge.setStyleSheet("color: #9aa5bc;")

        def _work(_p, _l, cancel_event):
            return upgrade_yt_dlp(include_nightly=include_nightly, cancel_event=cancel_event)

        task = self._task_manager.start(_work)
        self._test_task = task

        def _ok(msg: object) -> None:
            self._refresh_ytdlp_status()
            QMessageBox.information(self, "更新完成", str(msg))

        def _err(err: str) -> None:
            self._refresh_ytdlp_status()
            QMessageBox.warning(self, "更新失败", err)

        def _done() -> None:
            self.update_ytdlp_btn.setEnabled(True)

        task.signals.result.connect(_ok)
        task.signals.error.connect(_err)
        task.signals.finished.connect(_done)

    def _on_test_connection(self) -> None:
        if self._test_task and self._test_task.is_running():
            return
        candidate = self._collect_values()
        self.test_btn.setEnabled(False)
        self.test_status_label.setText("正在测试连接...")
        self.test_status_label.setStyleSheet("color: #9aa5bc;")

        def _work(_p, _l, _c):
            return test_connection(candidate)

        task = self._task_manager.start(_work)
        self._test_task = task

        def _ok(msg: object) -> None:
            self.test_status_label.setText(f"✓ {msg}")
            self.test_status_label.setStyleSheet("color: #4cc38a;")

        def _err(err: str) -> None:
            self.test_status_label.setText(f"✗ {err}")
            self.test_status_label.setStyleSheet("color: #f06e78;")

        def _done() -> None:
            self.test_btn.setEnabled(True)

        task.signals.result.connect(_ok)
        task.signals.error.connect(_err)
        task.signals.finished.connect(_done)

    def _on_save(self) -> None:
        updated = self._collect_values()
        try:
            save_settings(updated)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", f"无法保存设置：{exc}")
            return
        self.saved_settings = updated
        self.accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._task_manager.cancel_all_and_wait()
        super().closeEvent(event)

    def reject(self) -> None:
        self._task_manager.cancel_all_and_wait()
        super().reject()
