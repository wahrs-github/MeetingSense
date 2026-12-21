# MeetingSense Copilot

> **纯本地端侧多模态 AI 会议感知与智能纪要桌面助手（Windows 11 / AI PC 异构加速版）**

MeetingSense 是一款面向线下会议室与线上会议（腾讯会议 / Teams / Zoom 等）的桌面端智能会议副驾驶。全程支持**纯本地离线运行**，融合**双轨音频采集 + 端侧实时中英语音转写 + 声纹与人脸联合发言人识别 + 白板/PPT 智能抓拍 OCR + 本地大模型两阶段流式会议纪要**，让每场会议在结束瞬间即可沉淀为可回放、可编辑、可一键导出 Word/PDF 的结构化知识资产。

---

## 核心特性

### 1. 端侧异构算力协同（Intel Core Ultra AI PC 优化）
| 计算单元 | 承载模块 | 说明 |
| :--- | :--- | :--- |
| **NPU** (`Intel AI Boost`) | `YuNet` 人脸检测、`SFace` 人脸特征、`RapidOCR` (det/cls/rec) | 基于 OpenVINO 编译缓存，二次冷启动 `< 1s`，异常自动静默降级 CPU |
| **GPU** (`Intel Arc` / Vulkan) | `llama-server` 本地大模型（16K 统一上下文） | 支持长会议 Map-Reduce 分段提炼，防截断、不漏重点 |
| **CPU** | `SenseVoice` 语音转写、`Silero VAD`、`CAM++` 声纹识别、双轨采集与 PySide6 UI | 纯本地低延迟推理，断网环境下稳定可用 |

### 2. 双轨音视频采集与精准发言人识别
- **麦克风 + Windows WASAPI 系统音频双轨同步**：支持外放回声闪避（Echo Ducking）与纯系统音频静默录会；自动隔离本机麦与远端系统声源，防止远端发言人误贴本地摄像头头像。
- **声纹 + 人脸多模态联合分人**：实时字幕与会后精修全链路结合 CAM++ 声纹与摄像头人脸轨迹，支持**团队声纹库**（麦克风直录 / 音频照片导入）与单句纠错改人。
- **白板 / PPT / 电脑屏幕智能抓拍**：支持双摄像头同屏/单镜头切换、自动检测文本有效区域、透视矫正与 OCR 文字归档。

### 3. 两阶段流式纪要 & 7 套中英双语模板
- **先速览、后完整**：会后立即通过 SSE 流式吐出 200–300 字「极速速览版」，后台异步生成完整结构化纪要，支持「速览 / 完整」一键切换与编辑态防覆盖。
- **7 套预设场景模板**（均支持中英双语与持久化默认偏好）：
  - 通用标准纪要 (`general`)
  - 项目周会 (`weekly`)
  - 客户商务洽谈 (`client`)
  - 产研技术评审 (`tech_review`)
  - 高层极简决策 (`executive`)
  - 面试评估 (`interview`)
  - 讲座学习 (`lecture`)

### 4. 成品级桌面 UI 与全链路回放导出
- **Architectural Gallery Light 视觉体系**：经 8 视角盲审打磨的纯净冷灰浅色桌面界面，包含悬浮球待机/录制胶囊、可拖拽双语实时字幕条、画中画摄像头悬浮窗、开始录制配置弹窗与历史纪要中心。
- **音文双向联动回放**：点击逐字稿或纪要时间锚点 `▶ 00:32` 即刻跳转录音播放，支持 ±5 秒快进退、倍速、音量调节与录像回放。
- **多格式一键导出**：支持导出带中文字体与白板插图的 **Word (`.docx`)**、**Markdown (`.md`)**、**独立网页报告 (`.html`)**、**纯文本 (`.txt`)** 及 **板书合集 PDF (`.pdf`)**。

---

## 快速开始

### 环境要求
- **操作系统**：Windows 10 / Windows 11（64 位）
- **Python 版本**：**Python 3.12（64 位）**
- **硬件建议**：支持 Intel NPU / 核显或独显的笔记本或台式机，建议内存 ≥ 32GB（如需运行 35B 本地量化大模型建议 64GB）

### 1. 安装依赖
```powershell
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 2. 准备本地模型与推理引擎
本仓库通过 `.gitignore` 排除了体积较大的模型权重与本地隐私录音文件。部署前请将以下目录放置在 `meeting_copilot/` 下（详见 [跨设备迁移与部署运行SOP.md](docs/跨设备迁移与部署运行SOP.md)）：
- `meeting_copilot/models/`：放置 `sensevoice`、`silero_vad.onnx`、`campplus_zh.onnx`、`face_detection_yunet.onnx`、`face_recognition_sface.onnx` 及本地 GGUF 大模型。
- `meeting_copilot/bin/`：放置 `llama-server.exe` 及 `ffmpeg.exe`。

### 3. 启动软件
- **推荐（无黑框直接启动桌面悬浮球）**：双击根目录 `启动_MeetingSense.vbs`
- **命令行调试启动**：
  ```powershell
  python start_copilot.py
  ```

---

## 项目结构

```text
MeetingSense/
├── start_copilot.py                 # 桌面主程序启动入口
├── 启动_MeetingSense.vbs             # Windows 无控制台静默启动脚本
├── requirements.txt                 # Python 3.12 核心依赖清单
├── meeting_copilot/
│   ├── main.py                      # 应用主控制器与会话生命周期管理
│   ├── config.py                    # 全局配置与历史元数据原子持久化
│   ├── i18n.py                      # 中英双语国际化词条与热切换
│   ├── core/
│   │   ├── recorder.py              # 双轨音频（麦 + WASAPI Loopback）与视频采集
│   │   ├── vad_segmenter.py         # Silero VAD 语音活动切分
│   │   ├── asr_engine.py            # SenseVoice / Whisper 实时与离线精修引擎
│   │   ├── speaker_matcher.py       # CAM++ 声纹识别与多模态发言人聚类
│   │   ├── visual_extractor.py      # 人脸追踪、白板/PPT 有效区检测与 OCR
│   │   ├── ov_accelerator.py        # OpenVINO NPU 视觉加速单例与降级封装
│   │   ├── docx_generator.py        # 图文 Word (.docx) 导出器
│   │   └── pdf_generator.py         # 板书 PDF 导出器
│   ├── agent_bridge/
│   │   ├── antigravity_bridge.py    # 本地 llama-server 托管、Map-Reduce 与两阶段流式纪要
│   │   └── mcp_server.py            # MCP 协议集成服务
│   └── ui/
│       ├── design_tokens.py         # Architectural Gallery Light 全局设计令牌
│       ├── floating_ball.py         # 桌面悬浮球与原位展开录制胶囊
│       ├── live_subtitles.py        # 实时双语悬浮字幕条
│       ├── camera_pip.py            # 双摄/单摄画中画悬浮窗
│       ├── start_dialog.py          # 开始录制与设备自检配置弹窗
│       ├── history_dialog.py        # 历史纪要、逐字稿、板书、声纹库与音频回放中心
│       └── oem_dialogs.py           # 麦克风直录声纹与成品化辅助弹窗
├── docs/                            # 设计规范、PRD 与部署迁移 SOP
└── tools/                           # 跨设备打包迁移与环境修复脚本
```

---

## 版本记录

- **`v1.0.0`**（当前稳定里程碑）：
  - 完成 Architectural Gallery Light 成品级桌面 UI 重塑（8 视角视觉盲审 0 P0 / 0 P1 通过）。
  - 落地 7 套中英双语纪要模板与「先速览、后完整」两阶段 SSE 流式生成。
  - 修复双轨声源误分、离线本地代理冲突、画中画热区与多语言实时切换体验问题。
