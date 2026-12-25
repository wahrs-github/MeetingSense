# MeetingSense v1.5.0 便携版部署与跨设备迁移 SOP

> 适用场景：将 `MeetingSense_Portable_v1.5.0` 免安装便携文件夹迁移至 **Intel Nova Lake 64GB** 或任意 Windows 11 x64 PC 上直接运行（无需安装 Python、无需配置环境变量、纯离线可用）。

---

## 1. 目标设备推荐配置

| 项目 | 推荐配置（含 Intel Nova Lake 平台） | 最低可运行配置 |
|---|---|---|
| 操作系统 | Windows 11 64-bit | Windows 10/11 64-bit |
| 内存 | **64 GB**（可流畅运行内置 `Qwen4-35B-A3B` 16K） | 32 GB（建议替换 `models/llm/` 为 14B/7B Q4 GGUF 模型） |
| 核显 / GPU | Intel Arc / Nova Lake Xe 核显（需支持 **Vulkan**） | 任意支持 Vulkan 的核显/独显（或纯 CPU 降级） |
| NPU | Intel AI Boost NPU（需已装官方 Intel NPU 驱动） | 无 NPU 时自动静默降级至 CPU，零报错 |
| 磁盘空间 | 预留 ≥ 50 GB（便携包约 36 GB + 后续会议录音存储） | 预留 ≥ 20 GB（使用轻量模型时） |

---

## 2. 便携目录结构说明

```text
MeetingSense_Portable_v1.5.0/
├── 一键部署_创建桌面快捷方式.bat    <-- 新机首次运行双击此文件
├── 启动_MeetingSense.vbs            <-- 无黑框正式启动入口（桌面快捷方式指向它）
├── start_copilot.bat / .py          <-- 自动优先调用内置 runtime\python
├── deploy_check.py                  <-- 5 项环境/NPU/模型/外设自检脚本
├── 部署与迁移SOP.md                 <-- 本文档
├── runtime/python/                  <-- 内置免安装 Python 3.12 及全套依赖（无需装 Python）
└── meeting_copilot/
    ├── bin/ffmpeg/ffmpeg.exe        <-- 内置音视频编解码工具
    └── models/
        ├── sensevoice/              <-- 双语语音识别 (CPU)
        ├── silero_vad.onnx          <-- 端点检测 (CPU)
        ├── campplus_zh.onnx         <-- 3D-Speaker 声纹识别 (CPU)
        ├── face_detection_yunet.onnx / face_recognition_sface.onnx  <-- 人脸 (NPU/CPU)
        ├── faster-whisper-small / faster-whisper-medium             <-- 英文高精度精修 (CPU)
        └── llm/
            ├── bin/llama-server.exe <-- Vulkan 本地大模型推理服务
            └── Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf (+ 00002) <-- 32.77 GB 大模型
```

> **用户数据隔离**：所有录音、会议纪要、声纹库与设置均自动保存在目标机的 `%LOCALAPPDATA%\MeetingSense\data\`（不污染便携包目录，且无 Program Files 权限问题）。

---

## 3. 新机（含 Intel Nova Lake 64GB）三步部署流程

### 第一步：拷贝文件夹
将整个 `MeetingSense_Portable_v1.5.0` 文件夹拷贝到新机本地 SSD 任意目录（例如 `D:\MeetingSense` 或 `C:\Apps\MeetingSense`，支持中文路径）。

> 如需分批拷贝：可先拷贝不含 `models/llm/*.gguf` 的主体目录（约 3.5 GB），再用移动硬盘把 `Qwen4-35B-A3B` 的两个 `.gguf` 分片拷入 `meeting_copilot\models\llm\`。

### 第二步：双击一键部署与硬件自检
双击根目录下的 **`一键部署_创建桌面快捷方式.bat`**，脚本会自动完成：
1. **清空旧机 `ov_cache`**：确保 Nova Lake 新 NPU 首次运行时按本机架构重新编译最优缓存；
2. **校验内置 Python 3.12 与全部依赖**（PySide6、OpenVINO、sherpa_onnx、RapidOCR、pyaudiowpatch、python-docx）；
3. **检测本机算力**（确认 OpenVINO 是否识别到 `NPU`、校验 `llama-server.exe` 与 `.gguf` 模型）；
4. **检测音视频模型与 WASAPI 默认播放设备**；
5. **在桌面生成带图标的 `MeetingSense` 快捷方式**，并询问是否立即启动。

### 第三步：首次功能冒烟验收（建议 2 分钟）
1. 双击桌面 **MeetingSense** 图标，右侧出现蓝色悬浮球；
2. 点击悬浮球，检查「输入设备」麦克风电平条随说话跳动、「摄像头画面已就绪」预览正常（单摄设备自动适配）；
3. 录一段 20 秒语音后点击红色停止按钮：
   - 确认实时字幕正常滚动；
   - 停止后自动弹出历史窗口并流式输出极速纪要，随后后台生成完整版纪要；
   - 点击右上角 **`AI 追问`**，发送一个问题确认本地大模型流式回答正常。

---

## 4. Intel Nova Lake 平台专属注意事项

1. **NPU 驱动与首次编译**：
   - 请确保目标机已安装对应平台的 **Intel NPU Driver**；
   - 首次启动录制开启摄像头时，OpenVINO 会在后台为 Nova Lake NPU 编译并写入 `ov_cache`（仅首次多花 3~8 秒，后续冷启动 `< 1s`）；
   - 若早期工程机尚未安装 NPU 驱动，软件会自动静默降级至 CPU 运行视觉三件套，不影响正常录制与识别。
2. **Vulkan 核显推理（`llama-server.exe`）**：
   - 请安装最新 Intel Graphics 驱动以开启完整 Vulkan 共享显存支持；
   - 若首次生成纪要异常，可打开 `%LOCALAPPDATA%\MeetingSense\data\llama_server.log` 查看 Vulkan 初始化日志。
3. **32GB 内存机型适配**：
   - 若迁移到 32GB 内存笔记本，只需删掉 `models/llm/` 下的 35B 分片，换入任意 7B~14B Q4_K_M `.gguf` 模型即可自动识别运行，无需改代码。

---

## 5. 常见故障快速排查

| 现象 | 排查方式与解决办法 |
|---|---|
| 双击桌面图标无反应 | 运行 `一键部署_创建桌面快捷方式.bat` 查看具体 `[FAIL]` 项；或查看 `%LOCALAPPDATA%\MeetingSense\data\runtime.log` |
| 无法录制电脑系统声音 | 检查 Windows 声音设置是否有可用默认播放设备；确认未禁用音频设备独占权限 |
| 纪要一直提示本地模型未就绪 | 检查 `meeting_copilot\models\llm\` 下是否存在 `.gguf` 文件以及 `bin\llama-server.exe`；查看 `llama_server.log` |
| 摄像头被其他软件提示占用 | MeetingSense 待机时**不会**占用摄像头，仅在点击“开始录制”弹窗或录制中开启 |
| 后续升级代码 | 只需用新版 `meeting_copilot/` 代码文件覆盖便携包内对应目录即可，**无需重新拷贝 33GB 大模型或重装 Python** |
