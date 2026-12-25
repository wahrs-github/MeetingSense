# MeetingSense v1.5.2 跨设备部署与迁移 SOP（双方案完整版）

> 适用于 **Intel Nova Lake 64GB**、Intel Core Ultra（Lunar Lake / Panther Lake / Arrow Lake）及任意 Windows 11 x64 PC。

---

## 1. 两种部署方案怎么选

| 对比维度 | 方案 1：绿色免安装便携包（`MeetingSense_Portable_v1.5.0`） | 方案 2：GitHub 源码 + `deploy_windows.bat`（轻量研发版） |
|---|---|---|
| **目标用户** | 业务/演示机、无网环境、非技术人员、快速换机 | 研发/内部同事、需要频繁 `git pull` 拉取最新更新 |
| **是否需要装 Python** | **不需要**（内置便携 Python 3.12 + 全套依赖） | 需要安装 Python 3.12（64-bit） |
| **是否需要联网** | **0 联网**（拷过去双击即用） | 首次安装依赖需联网（自动优先清华镜像源） |
| **安装包体积** | 含 35B 大模型约 **36 GB**（不含大模型约 3.2 GB） | 源码仅 **~2 MB**（需单独拷入 `models/` 与 `bin/ffmpeg/`） |
| **升级方式** | 覆盖 `meeting_copilot/` 源码目录 | 直接 `git pull` 即可，秒级同步最新版 |

---

## 2. 推荐硬件配置

| 项目 | 推荐配置（含 Intel Nova Lake 64GB 平台） | 最低可运行配置 |
|---|---|---|
| 操作系统 | Windows 11 64-bit | Windows 10/11 64-bit |
| 内存 | **64 GB**（可流畅运行 `Qwen4-35B-A3B` 16K 上下文） | 32 GB（建议将 `models/llm/` 换为 7B/14B Q4_K_M GGUF 模型） |
| GPU / 核显 | Intel Xe / Arc 核显（需装支持 **Vulkan** 的官方显卡驱动） | 支持 Vulkan 的核显/独显（或纯 CPU 降级） |
| NPU | Intel AI Boost NPU（装好官方 Intel NPU 驱动） | 无 NPU 时视觉三件套自动静默降级至 CPU，零报错 |
| 磁盘空间 | 预留 ≥ 50 GB | 预留 ≥ 20 GB（使用轻量模型时） |

---

## 3. 方案 1：免安装便携包部署（最省心、纯离线）

1. 将整个 **`MeetingSense_Portable_v1.5.0`** 文件夹拷到新机 SSD 任意目录（如 `D:\MeetingSense`，支持中文路径）。
   - 若需要分批拷贝，可先拷不含 `models\llm\*.gguf` 的主体（约 3.2 GB），再用移动硬盘把 `Qwen4-35B-A3B` 的两个 `.gguf` 分片拷进 `meeting_copilot\models\llm\`。
2. 双击根目录 **`一键部署_创建桌面快捷方式.bat`**：
   - 自动清空旧机 `ov_cache`（让 Nova Lake 按本机 NPU 架构重新编译）；
   - 用内置 `runtime\python\python.exe` 自动校验 PySide6 / OpenVINO / sherpa_onnx / RapidOCR / pyaudiowpatch / docx / ffmpeg / llama-server / 全部模型；
   - 自动在桌面生成带图标的 **`MeetingSense`** 快捷方式。
3. 直接双击桌面 **MeetingSense** 图标启动。

---

## 4. 方案 2：GitHub 源码轻量部署（最适合内部团队与持续更新）

### 第一步：安装 Python 3.12（64-bit）与 Git
- 下载安装 **Python 3.12.10 (64-bit)**（安装时务必勾选 **`Add python.exe to PATH`**）。
- 安装 Git for Windows。

### 第二步：拉取代码仓库
```powershell
git clone https://github.com/wahrs-github/MeetingSense.git
cd MeetingSense
```

### 第三步：拷贝离线模型与内置工具（仅首次需要）
Git 仓库不托管大体积二进制与模型文件，首次部署请从 U 盘 / 内网共享将以下两个目录拷入仓库对应的 `meeting_copilot/` 下：

1. **`meeting_copilot/bin/ffmpeg/ffmpeg.exe`**（内置音视频转码工具）
2. **`meeting_copilot/models/`**（当前仅保留在用模型，无冗余旧模型）：
   - `sensevoice/`（双语语音模型，约 228 MB）
   - `silero_vad.onnx`（端点检测，0.6 MB）
   - `campplus_zh.onnx`（3D-Speaker 声纹模型，27 MB）
   - `face_detection_yunet.onnx` + `face_recognition_sface.onnx`（人脸检测与识别，37 MB）
   - `faster-whisper-small/` + `faster-whisper-medium/`（可选，离线英文高精度精修）
   - `llm/bin/llama-server.exe`（含同目录 Vulkan DLL）
   - `llm/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf` 与 `00002-of-00002.gguf`（32.77 GB；32GB 内存机型可换为 7B/14B `.gguf`）

### 第四步：双击一键安装依赖并生成快捷方式
双击仓库根目录的 **`deploy_windows.bat`**，脚本会自动：
1. 定位 Python 3.12 解释器并校验版本；
2. 通过 `requirements.txt` 安装全部依赖（默认走清华镜像源，失败自动回退 PyPI 官方源）；
3. 运行 `deploy_check.py --clean-cache --create-shortcut` 完成 5 项环境/NPU/模型/WASAPI 自检并在桌面创建 **`MeetingSense`** 图标。

### 日常升级（方案 2 专属优势）
后续版本更新只需在仓库目录执行：
```powershell
git pull
```
如果 `requirements.txt` 有新增依赖，再双击一次 `deploy_windows.bat` 即可，**全程不触碰模型和历史会议数据**。

---

## 5. Intel Nova Lake 64GB 平台专属注意事项

1. **NPU 首次缓存编译**：首次开录开启摄像头时，OpenVINO 会按 Nova Lake NPU 架构自动编译并缓存到 `ov_cache`（仅首次多等 3~8 秒，之后 `< 1s`）。如果早期样机尚未安装 NPU 驱动，视觉模型会自动静默降级至 CPU，不影响正常使用。
2. **Vulkan 核显加速**：确认已安装官方 Intel Graphics 驱动以支持完整 Vulkan 共享显存；若生成纪要报错，检查 `%LOCALAPPDATA%\MeetingSense\data\llama_server.log`。
3. **用户数据隔离**：无论方案 1 还是方案 2，录音、历史纪要、声纹库与设置均统一保存在目标机的 `%LOCALAPPDATA%\MeetingSense\data\`，不会污染程序目录。

---

## 6. 首次验收清单（2 分钟）

1. 双击桌面 **MeetingSense** 图标，右侧出现蓝色悬浮球；
2. 点击悬浮球，确认麦克风电平随说话跳动、摄像头预览正常（单摄/双摄自动适配）；
3. 录 20 秒语音后点击停止：确认实时字幕正常、停录后自动弹出历史窗口并流式输出极速纪要；
4. 点击历史页右上角 **`AI 追问`**，发送一个问题验证本地大模型流式回答与记录保存正常。
