# MeetingSense v1.6.5 跨设备部署与迁移 SOP（完整纯离线版）

> 适用于 **Intel Nova Lake 64GB**、Intel Core Ultra（Lunar Lake / Panther Lake / Arrow Lake）及任意 Windows 11 x64 PC。
> **完全独立运行，不依赖亿灵（Ailyn），无需联网，无需预装 Python。**

---

## 1. 两种部署方案怎么选

| 对比维度 | 方案 1：绿色免安装便携包（`MeetingSense_Portable_v1.6.5`） | 方案 2：GitHub 源码 + `deploy_windows.bat`（轻量研发版） |
|---|---|---|
| **目标用户** | 业务/演示机、无网环境、非技术人员、快速换机 | 研发/内部同事、需要频繁 `git pull` 拉取最新更新 |
| **是否需要装 Python** | **不需要**（已内置完整便携 Python 3.12 + 全套依赖） | 需要安装 Python 3.12（64-bit） |
| **是否需要联网** | **0 联网**（整包拷过去双击即用） | 首次安装依赖需联网（自动优先清华镜像源） |
| **是否包含亿灵** | **不含亿灵**（100% 独立使用；另附可选对接脚本，若新机以后装了亿灵可一键绑定） | 同左 |
| **安装包体积** | 含 35B 大模型 + 1.8B 翻译小模型约 **38 GB**（不含 35B 大模型约 **5.2 GB**） | 源码仅 **~2 MB**（需单独拷入 `models/` 与 `bin/ffmpeg/`） |
| **隐私安全** | **零个人残留**（不含录音、历史纪要、声纹库、日志与旧机 NPU 缓存） | 同左 |

---

## 2. 推荐硬件配置

| 项目 | 推荐配置（含 Intel Nova Lake / Core Ultra 64GB） | 最低可运行配置 |
|---|---|---|
| 操作系统 | Windows 11 64-bit | Windows 10/11 64-bit |
| 内存 | **64 GB**（流畅运行 `Qwen4-35B-A3B` 16K + `HY-MT1.5-1.8B` CPU 翻译） | 32 GB（建议将 `models/llm/` 换为 7B/14B Q4_K_M GGUF 模型） |
| GPU / 核显 | Intel Xe / Arc 核显（需装支持 **Vulkan** 的官方显卡驱动） | 支持 Vulkan 的核显/独显（或纯 CPU 降级） |
| NPU | Intel AI Boost NPU（装好官方 Intel NPU 驱动） | 无 NPU 时视觉模型自动静默降级至 CPU，零报错 |
| 磁盘空间 | 预留 **≥ 55 GB**（建议 SSD） | 预留 ≥ 20 GB（使用轻量模型时） |

---

## 3. 便携包里都包含什么（`MeetingSense_Portable_v1.6.5`）

- **`runtime\python\`**：完整免安装 Python 3.12 运行时及全部依赖（PySide6、OpenVINO、sherpa-onnx、faster-whisper、RapidOCR、OpenCV、pyaudiowpatch 等）；
- **`meeting_copilot\bin\ffmpeg\ffmpeg.exe`**：内置音视频转码工具；
- **`meeting_copilot\models\`**：
  - `llm\bin\llama-server.exe`（含 Vulkan + CPU 推理后端 DLL）
  - `llm\Qwen4-35B-A3B-UD-Q4_K_M-00001/00002.gguf`（32.77 GB，用于纪要生成与 AI 追问）
  - `translator\HY-MT1.5-1.8B-Q4_K_M.gguf`（1.08 GB，纯离线 CPU 独立实时双语翻译，端口 `18081`）
  - `sensevoice\` + `silero_vad.onnx` + `campplus_zh.onnx`（实时双语 ASR + 声纹分离）
  - `face_detection_yunet.onnx` + `face_recognition_sface.onnx`（人脸检测与最佳头像抓拍）
  - `faster-whisper-small\` + `faster-whisper-medium\`（离线高精度英文精修）
- **`integrations\ailyn_skill\`**（可选）：纯脚本（不含亿灵软件本体），若新机日后装了亿灵，可一键注册对接。

---

## 4. 迁移到其他机器的操作步骤（3 步，约 2 分钟）

### 第一步：拷贝文件夹到新机器
将整个 **`MeetingSense_Portable_v1.6.5`** 文件夹通过移动固态硬盘 / U 盘 / 内网共享，复制到新机 **非 `C:\Program Files`** 的 SSD 目录（推荐 **`D:\MeetingSense`** 或 **`C:\MeetingSense`**，支持中文路径）。

> **提示（大文件分批拷贝）**：
> 本机目录中 35B 模型使用了 NTFS 硬链接（在本机不占双份空间）；**拷贝到 U 盘或另一台电脑时会自动变为真实完整文件（约 38 GB）**。若移动介质采用 FAT32 格式（单文件上限 4 GB），请先格式化为 **exFAT** 或 **NTFS** 再拷贝。

### 第二步：双击一键自检与创建桌面快捷方式
进入新机上的 `MeetingSense_Portable_v1.6.5` 目录，双击运行：
**`一键部署_创建桌面快捷方式.bat`**

脚本会自动完成：
1. 清空旧机 `ov_cache`（确保新机 NPU 按自身架构重新编译）；
2. 调用内置 `runtime\python\python.exe` 自动校验全部依赖、NPU/Vulkan 算力、`ffmpeg.exe`、`llama-server.exe`、`Qwen4-35B`、`HY-MT1.5-1.8B`、语音/视觉模型与 WASAPI 系统内录设备；
3. 在桌面自动创建带图标的 **`MeetingSense`** 快捷方式，并提示直接启动。

### 第三步：双击桌面图标开始使用
双击桌面 **`MeetingSense`** 图标即可使用全部功能（**无需亿灵、无需联网**）：
- 实时双语转写 + 离线 `HY-MT1.5-1.8B` 实时同传字幕；
- 多人声纹分离 + 智能筛选最佳参会人头像 + 白板/PPT 原图抓拍与 OCR；
- 会后两阶段纪要（先流式输出极速速览，后台补齐 7 套场景完整纪要）+ 右侧流式多轮 AI 追问；
- Win11 摄像头被占自动切共享后端 `MSMF` + 掉线热重连不中断录音。

---

## 5. （可选）如果新机器以后也装了亿灵，怎么对接？

MeetingSense 默认就能独立跑，**完全不依赖亿灵**；如果目标机器上安装了亿灵，并且想在亿灵里直接用文字控制开会/查纪要，只需做 2 步：
1. 右键用 PowerShell 运行新机目录里的：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File "D:\MeetingSense\integrations\ailyn_skill\install_to_ailyn.ps1"
   ```
2. 重启亿灵后，给亿灵发一次下面这段话让它记进长期记忆（把路径替换成新机用户名下的实际路径）：
   > 请永久记住：本机唯一的会议工具是 MeetingSense。以后我说「开始会议/帮我开始会议」，直接运行 `python "<你的用户目录>/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" start --mode video`（纯音频用 `--mode audio`）；说「结束会议」运行 `stop`；说「刚才讨论了什么」运行 `context --last_minutes 5`；说「查会议记录」运行 `list` 和 `get`。不要口头扮演或 echo。
3. **代理避坑**：若目标机开了系统代理（如 `127.0.0.1:10808`），建议在 Windows 用户环境变量添加 `NO_PROXY=127.0.0.1,localhost`，防止亿灵内部心跳掉线。

---

## 6. 方案 2：GitHub 源码部署（适合研发同事持续 `git pull`）

```powershell
git clone https://github.com/wahrs-github/MeetingSense.git
cd MeetingSense
```
将 `meeting_copilot\bin\ffmpeg\` 与 `meeting_copilot\models\` 拷入仓库对应路径后，双击根目录 **`deploy_windows.bat`** 即可自动安装 Python 3.12 依赖并创建桌面快捷方式。

---

## 7. 数据存放位置与首次验收清单

- **数据存放位置**：放在普通目录（如 `D:\MeetingSense`）时，所有录音、纪要、声纹库与设置默认存在程序目录下的 **`meeting_copilot\data\`**（绿色便携，换机时直接拷走或删掉即可）；若放进只读的 `C:\Program Files`，则自动回退到 `%LOCALAPPDATA%\MeetingSense\data\`。
- **首次验收（2 分钟）**：
  1. 双击桌面 **MeetingSense** 图标，右侧出现悬浮球；
  2. 点悬浮球确认麦克风电平跳动、摄像头预览正常（单/双摄自动适配）；
  3. 录 20 秒语音后点停止：确认实时字幕（含外语离线同传）正常、停录后自动弹出历史页流式出极速纪要；
  4. 点击右上角 **`AI 追问`** 验证本地大模型流式回答与历史保存正常。
