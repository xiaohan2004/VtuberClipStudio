# Vtuber Clip Studio

一款轻量级本地 Windows 桌面工具，辅助完成 **Vtuber 英文直播切片** 的前期素材准备工作：输入 YouTube VOD 链接 → 本地 Whisper 完整转录 → AI 分段推荐片段 → 人工确认并批量下载切片 MP4 → 本地重新识别 + AI 校对翻译生成中英双语 SRT。

软件**不使用数据库、服务器、账号系统或云端存储**；除 AI API 外，所有下载、识别、视频处理与文件管理均在本地完成。

## 功能概览

1. **项目管理页面**
   - 粘贴 YouTube 直播回放链接，自动获取标题、频道、时长并创建独立项目文件夹
   - 查看已有项目的 4 阶段进度，支持打开、定位目录或删除项目
2. **项目工作台（4 个步骤）**
   - **完整转录**：使用 `yt-dlp` 下载音频，本地 `faster-whisper` 识别整场直播，输出 `full_transcript.json` 与 `full_transcript.srt`
   - **片段推荐**：按约 5 分钟重叠时间窗口分批调用 AI 分析，评估趣味性 / 故事完整性 / 独立理解性 / 可剪辑性，自动去重并展示原始字幕，支持确认、忽略及修改起止时间
   - **切片处理**：批量下载已确认片段并由 FFmpeg 规范化为 `clip_001.mp4`、`clip_002.mp4` 等文件，内置视频播放器预览，支持手动添加片段和重新下载
   - **字幕导出**：对每个切片重新使用本地 Whisper 识别，再由 AI 校对英文与翻译中文，强制执行双语字幕规范（第 1 行中文 / 第 2 行英文、英文脏话星号遮盖、中文不额外加脏话、句末无标点、长句拆分、不确定听写标记 `[?]` / `（不确定）`），支持在线微调、预览和批量导出

## 本地目录结构

```text
Vtuber Clip Studio/
├── projects/
│   └── Kuro_VOD_001/
│       ├── project.json
│       ├── source/
│       │   └── audio.m4a
│       ├── transcript/
│       │   ├── full_transcript.json
│       │   └── full_transcript.srt
│       ├── candidates/
│       │   └── candidates.json
│       ├── clips/
│       │   ├── clip_001.mp4
│       │   └── clip_002.mp4
│       └── subtitles/
│           ├── clip_001_raw.srt
│           ├── clip_001_bilingual.srt
│           └── clip_001_subtitles.json
└── config/
    └── settings.json
```

## 快速启动

### 环境要求

- Windows 10 / 11
- Python 3.10+（推荐 Python 3.11+）
- FFmpeg 与 ffprobe（已加入系统 `PATH`，或在软件「设置」中指定 `ffmpeg.exe`）
- 可选：NVIDIA GPU（`auto` 模式下优先使用 CUDA `int8_float16`，初始化失败时自动回退 CPU `int8`）
- `requirements.txt` 已通过 `yt-dlp[default,deno]` 自动内置 `yt-dlp-ejs` 与便携版 `deno`，无需用户额外安装 Node.js 或 Deno；软件「设置 → 工具与网络」也支持一键更新 `yt-dlp`（含可选 nightly 版）。

### 安装与运行

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.\run.bat
```

或直接运行：

```powershell
.venv\Scripts\python.exe main.py
```

## 运行测试

```powershell
.venv\Scripts\python.exe -m pytest -v
```
