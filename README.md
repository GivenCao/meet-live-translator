# Meet Live Translator

基于 **Gemini Live API** + **PipeWire / PulseAudio 虚拟音频设备** 的 Google Meet 实时双向语音同传与双语字幕工具（纯本地独立环境）。

## 核心架构（方案 2）

```
Google Meet (对方说话)
  └─ 扬声器设为 [Meet Translator - Speaker]
       └─ 音频采集 (16kHz PCM)
            ├─ 可调原声监听 (0~100%) ──────────┐
            └─ Gemini Live Translate (听译) ──┼─► 你的物理耳机 + Web 双语字幕

你的物理麦克风 (自己说话)
  └─ 音频采集 (16kHz PCM)
       ├─ [同传模式] Gemini Live Translate (说译) ─┐
       └─ [直通模式] 原声直通 ─────────────────────┼─► [Meet Translator - Mic]
                                                   └─► Google Meet 麦克风
```

## 功能特性

- **双向实时同传**：「听译（别人 → 我）」与「说译（我 → 别人）」独立通道、独立开关。
- **原声压低混音（Audio Ducking / Mix）**：听译时可分别调节「原声监听音量」与「AI 同传语音音量」，支持一键切换「仅字幕（原声100% + AI静音）」或「同传（原声20% + AI 100%）」。
- **说译三态切换**：一键在「静音待机 / AI 同传发言 / 原声直通」之间切换，无需频繁修改 Google Meet 麦克风设置。
- **自定义术语表与语境**：支持配置专有名词/产品名/行业术语映射，提升专业会议翻译准确率。
- **长会议稳定性**：内置上下文窗口压缩（Context Window Compression）、GoAway 预警重连与会话恢复（Session Resumption）。
- **双语记录与 AI 纪要**：实时展示双语滚动字幕，支持一键导出 Markdown/JSON 记录及生成会议总结。

## 快速开始

### 1. 配置 API Key

```bash
cp .env.example .env
# 编辑 .env，填入你的 GEMINI_API_KEY
```

### 2. 一键启动（自动创建虚拟声卡 + 启动控制台）

```bash
./scripts/start.sh
```

或者使用独立环境中的 CLI：

```bash
source .venv/bin/activate
meet-translator setup-audio     # 创建虚拟扬声器和虚拟麦克风
meet-translator serve           # 启动本地 Web 控制台 (http://127.0.0.1:8765)
```

### 3. 在 Google Meet 中选择虚拟设备

打开 Google Meet 的 **设置 → 音频**：
- **扬声器（Speakers）**：选择 **`Meet Translator - Speaker (Select in Meet)`**
- **麦克风（Microphone）**：选择 **`Meet Translator - Mic (Select in Meet)`**

> **重要提示**：使用双向语音同传时请**务必佩戴耳机**，避免扬声器外放被物理麦克风拾取产生回声循环。

### 4. 会议结束后清理虚拟设备

```bash
./scripts/teardown_virtual_audio.sh
# 或
meet-translator teardown-audio
```

## 项目目录

- `src/meet_live_translator/audio_devices.py` — PipeWire/PulseAudio 虚拟设备管理与物理设备枚举
- `src/meet_live_translator/audio_io.py` — 基于 `parecord`/`pacat` 的低延迟异步音频采集、播放、增益与电平监测
- `src/meet_live_translator/gemini_session.py` — Gemini Live Translate 流式会话与断线续连
- `src/meet_live_translator/orchestrator.py` — 听译/说译双通道编排、字幕日志与会议总结
- `src/meet_live_translator/server.py` — FastAPI + WebSocket 本地控制台后端
- `src/meet_live_translator/static/` — 本地 Web 实时双语同传界面
- `scripts/` — 虚拟音频一键安装/卸载与启动脚本
