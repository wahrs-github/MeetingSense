# MeetingSense × 亿灵 (Ailyn · Agent OS) 本地大模型 Hub 接入记录与回退手册

> **接入方案**：方案 B（复用亿灵本机 Model Hub 本地大模型服务，避免双份 35B 模型重复占显存/内存）
> **接入日期**：2026-12-28
> **接入前纯净基线版本**：Git Tag **`v1.5.2`**（commit `971d770`）
> **接入版本**：Git Tag **`v1.6.0`**

---

## 1. 设计原则（零风险、可开关、易回退）

1. **核心逻辑单文件隔离**：所有亿灵发现、探测、模型选择与缓存逻辑全部集中在独立文件 [`meeting_copilot/agent_bridge/ailyn_hub_adapter.py`](../meeting_copilot/agent_bridge/ailyn_hub_adapter.py)，不污染业务主逻辑。
2. **智能优先级与无感降级**：
   - 当亿灵正在运行且本机 Hub（`%APPDATA%\Ailyn\run\ports.json` -> `http://127.0.0.1:<hub_port>/v1/models`）存在可用对话模型（如 `qwen3.6-35b-a3b`）时：
     - `MeetingSense` **直接复用亿灵 Hub**（`POST /v1/chat/completions`，支持流式 SSE），**不再另起**自己的 32 GB `llama-server.exe`。
   - 当亿灵未运行、无可用对话模型、或单次请求异常时：
     - 立即失效缓存并**自动无缝回退**到 `MeetingSense` 内置的 `llama-server.exe`（`127.0.0.1:18080`），功能 100% 保持原样。
3. **不修改任何亿灵文件**：本方案仅**只读**亿灵标准运行配置（`ports.json`、`default_chat_model.json`），不写入也不侵入亿灵安装目录或配置目录。

---

## 2. 完整改动清单（方便审计与逐项清理）

| 文件 | 操作类型 | 改动内容说明 |
|---|---|---|
| `meeting_copilot/agent_bridge/ailyn_hub_adapter.py` | **新增** | 亿灵 Hub 独立适配器：`is_ailyn_hub_enabled()`、`discover_ailyn_hub_config()`、`get_active_ailyn_llm()`、`invalidate_ailyn_cache()` |
| `meeting_copilot/config.py` | **修改（+1 行）** | 在 `DEFAULT_SETTINGS` 新增开关 `"use_ailyn_llm_hub": True` |
| `meeting_copilot/agent_bridge/antigravity_bridge.py` | **修改** | 新增 `_resolve_active_llm_endpoint()` 与 `_build_chat_payload()`；在 `ensure_local_llama_server()`、`_call_local_llama_chat()`、`_stream_local_llama_chat()`、`ask_meeting_local_llm()`、`suggest_meeting_questions_local_llm()` 中优先复用亿灵 Hub，失败自动清缓存回退 |
| `meeting_copilot/core/asr_engine.py` | **修改** | 在 `translate_en_to_zh_hq()`、`translate_zh_to_en_hq()`、`batch_translate_segments()` 中优先复用亿灵 Hub，失败自动回退内置 `llama-server` |
| `docs/AILYN_INTEGRATION_CHANGELOG.md` | **新增** | 本文档（接入变更台账与回退操作指南） |

---

## 3. 配置开关与环境变量

- **配置文件开关**（便携版为 `meeting_copilot\data\settings.json`；安装于 `Program Files` 时为 `%LOCALAPPDATA%\MeetingSense\data\settings.json`）：
  ```json
  "use_ailyn_llm_hub": true
  ```
  设为 `false` 立即停用亿灵 Hub 复用，切回内置 `llama-server.exe`。
- **环境变量覆盖（临时调试 / 强制禁用）**：
  - `MEETINGSENSE_DISABLE_AILYN_HUB=1`：强制禁用亿灵 Hub，完全走内置 `llama-server.exe`；
  - `MEETINGSENSE_AILYN_HUB_URL=http://127.0.0.1:49010`：手动指定亿灵 Hub 地址；
  - `MEETINGSENSE_AILYN_MODEL=qwen3.6-35b-a3b`：手动指定优先使用的模型 ID。

---

## 4. 三种一键回退 / 彻底删除方式

### 方式一：不改代码，1 秒停用（推荐临时切换）
在 `meeting_copilot\data\settings.json`（若安装于 `Program Files` 则在 `%LOCALAPPDATA%\MeetingSense\data\settings.json`）中把 `"use_ailyn_llm_hub"` 改为 `false`（或设置环境变量 `MEETINGSENSE_DISABLE_AILYN_HUB=1`），重启 MeetingSense 即可完全恢复为只用内置 `llama-server.exe`。

### 方式二：Git 一键无损回退到接入前基线 `v1.5.2`
```powershell
cd C:\Users\PTL326\Desktop\T1\MeetingSense
# 仅撤销 v1.6.0 这次亿灵接入提交（保留之后可能新增的其他提交）
& "C:\Program Files\Git\cmd\git.exe" revert v1.6.0
```
或直接切回接入前的纯净基线版本：
```powershell
& "C:\Program Files\Git\cmd\git.exe" checkout v1.5.2
```

### 方式三：手动彻底删除
1. 删除 `meeting_copilot/agent_bridge/ailyn_hub_adapter.py` 和 `docs/AILYN_INTEGRATION_CHANGELOG.md`；
2. 用 `git checkout v1.5.2 -- meeting_copilot/config.py meeting_copilot/agent_bridge/antigravity_bridge.py meeting_copilot/core/asr_engine.py` 还原 3 个修改文件即可。


---

## 5. 补充接入：方案 A — 亿灵 `meetingsense` 本地 Skill（`v1.6.1`）

### 新增与修改文件清单

| 位置 | 操作类型 | 说明 |
|---|---|---|
| `integrations/ailyn_skill/meetingsense/ailyn_description.json` | **新增（仓库）** | 亿灵技能商店/技能管理界面展示用中英双语元数据 |
| `integrations/ailyn_skill/meetingsense/SKILL.md` | **新增（仓库）** | 亿灵 Agent 技能调用说明书（7 个子命令与使用规范） |
| `integrations/ailyn_skill/meetingsense/config.json` | **新增（仓库）** | 指向 MeetingSense 根目录与数据目录 |
| `integrations/ailyn_skill/meetingsense/scripts/meetingsense_cli.py` | **新增（仓库）** | 纯标准库 CLI 桥接器（`status / start / stop / context / list / get / save_minutes`），兼容亿灵内置 `skill_runtime\python\python.exe` |
| `integrations/ailyn_skill/install_to_ailyn.ps1` | **新增（仓库）** | 一键安装脚本（自动备份 `~/.ailyn/agent/skills.json` 并运行冒烟测试） |
| `integrations/ailyn_skill/uninstall_from_ailyn.ps1` | **新增（仓库）** | 一键彻底卸载脚本（删除技能目录并移除 `skills.json` 注册项） |
| `C:\Users\PTL326\.ailyn\agent\skills\meetingsense\` | **安装到亿灵** | 由 `install_to_ailyn.ps1` 复制生成的运行副本 |
| `C:\Users\PTL326\.ailyn\agent\skills.json` | **注册修改** | 新增 `"meetingsense": {"enabled": true, "name": "meetingsense"}`（原文件已备份至 `skills.json.bak_before_meetingsense`） |

### 在亿灵里怎么用（重启亿灵后生效）
直接用自然语言对亿灵说：
- 「帮我打开 MeetingSense 开始录一场会」（或「纯音频模式开始录会」）
- 「刚才 5 分钟大家在讨论什么？有没有分歧？」
- 「查一下我最近几场会议，把关于 Agent 的那场纪要读出来」
- 「把刚才那场会改成高管汇报版纪要并回写进 MeetingSense」
- 「停止当前的会议录制」

### 一键卸载方案 A（彻底恢复亿灵配置）
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Users\PTL326\Desktop\T1\MeetingSense\integrations\ailyn_skill\uninstall_from_ailyn.ps1"
```
如需把代码仓库也一并回退到接入亿灵前的纯净基线（撤销 `v1.5.2` 之后的全部亿灵提交区间）：
```powershell
cd C:\Users\PTL326\Desktop\T1\MeetingSense
& "C:\Program Files\Git\cmd\git.exe" revert --no-commit v1.5.2..HEAD
# 或直接切回接入前纯净基线：
& "C:\Program Files\Git\cmd\git.exe" checkout v1.5.2
```

---

## 6. 并发解耦优化：独立 CPU 翻译小模型 + 亿灵单槽位礼让（`v1.6.2`）

### 背景与根因
亿灵本机 `qwen3.6-35b-a3b` 推理后端仅支持 **1 个并发推理槽位**（无排队，忙时直接返回 `HTTP 429: all inference slots are occupied`）。当 MeetingSense 开启纯离线实时翻译或会后批量翻译时，高频翻译请求会与亿灵对话抢占同一槽位。

### 解决方案与改动清单

| 文件 / 路径 | 操作类型 | 说明 |
|---|---|---|
| `meeting_copilot/models/translator/HY-MT1.5-1.8B-Q4_K_M.gguf` | **新增（本地模型，不入库）** | 腾讯开源专用中英翻译小模型（1.08 GB），支持口语与技术术语双向互译 |
| `meeting_copilot/agent_bridge/local_translator.py` | **新增** | 独立纯 CPU 翻译服务管理模块（复用内置 `llama-server.exe`，端口 `18081`，`-ngl 0 -np 2 -c 2048`），零 GPU/显存占用，与亿灵彻底物理隔离；支持闲置 300s 自动卸载、Windows Job Object 退出联动清理 |
| `meeting_copilot/config.py` | **修改（+1 行）** | 在 `DEFAULT_SETTINGS` 新增开关 `"use_local_translator": True` |
| `meeting_copilot/agent_bridge/ailyn_hub_adapter.py` | **修改** | 新增 `_AILYN_SLOT_LOCK` 单通道串行锁与 `urlopen_ailyn_polite()`：MeetingSense 发往亿灵的所有请求严格串行（绝不自相拥堵）；遇到 `HTTP 429`（用户正在亿灵聊天）立即释放锁并按 `1.8s -> 3.0s -> 4.5s -> 6.0s` 退让重试，且不错误失效亿灵健康缓存 |
| `meeting_copilot/agent_bridge/antigravity_bridge.py` | **修改** | 纪要生成（流式/非流式）、AI 追问、问题推荐在走亿灵 Hub 时全部接入 `urlopen_ailyn_polite()`；应用退出时联动关闭 18081 翻译服务 |
| `meeting_copilot/core/asr_engine.py` | **修改** | 实时字幕双向翻译（`translate_en_to_zh_hq` / `translate_zh_to_en_hq`）与会后批量翻译（`batch_translate_segments`）全部优先走 18081 独立 CPU 翻译小模型（零触碰亿灵）；录音开始时异步预热；转写校准（`polish_transcripts_with_ocr_and_llm`）接入亿灵端点并在亿灵模式下强制 `max_workers=1` + 429 礼让 |

### 独立开关与清理方式
- **停用独立小翻译模型**：在 `settings.json` 将 `"use_local_translator"` 设为 `false`，或设置环境变量 `MEETINGSENSE_DISABLE_LOCAL_TRANSLATOR=1`；如需回收 1.08 GB 硬盘空间，直接删除 `meeting_copilot/models/translator/` 目录即可，系统自动降级。
- **Git 回退**：`git revert v1.6.2`（或 `git checkout v1.5.2` 一键回到接入亿灵前纯净版）。

---

## 7. 免关键字默认会议强绑定 + 掉线熔断（`v1.6.3`）

### 解决的问题
1. 亿灵 `SKILL.md` 为懒加载机制，本地模型容易漏触发并绕路搜桌面/文档；
2. 用户希望无需说 “MeetingSense” 关键字，直接说「开始会议 / 帮我开始会议 / 结束会议 / 刚才讨论了什么 / 查会议记录」就能 1 步命中；
3. 当亿灵本机算力节点掉线（`/v1/models` 返回 `availability: "unavailable"`）时，MeetingSense 需自动跳过并 60 秒熔断回退到内置 `18080`。

### 改动清单
| 文件 / 路径 | 操作类型 | 说明 |
|---|---|---|
| `integrations/ailyn_skill/AGENTS_MEETINGSENSE_BLOCK.md` | **新增** | 免关键字默认会议引擎强规则模板（带 `MEETINGSENSE_AILYN_RULE_START/END` 独立标记） |
| `integrations/ailyn_skill/meetingsense/SKILL.md` | **修改** | 同步改为中英双语免关键字高命中触发说明（`v1.2.0`） |
| `integrations/ailyn_skill/meetingsense/scripts/meetingsense_cli.py` | **修改** | 改用 Windows 命名管道（`\\.\pipe\MeetingSenseCopilot_SingleInstance`）检测运行状态并去掉阻塞等待，CLI 耗时从 ~4.3s 降至 ~70ms |
| `integrations/ailyn_skill/install_to_ailyn.ps1` | **修改** | 自动备份并注入规则块到 `C:\Users\PTL326\.ailyn\agent\AGENTS.md`（原文件备份至 `AGENTS.md.bak_before_meetingsense`） |
| `integrations/ailyn_skill/uninstall_from_ailyn.ps1` | **修改** | 卸载时自动无痕移除 `AGENTS.md` 中的标记规则块，保留用户自定义内容 |
| `meeting_copilot/agent_bridge/ailyn_hub_adapter.py` | **修改** | 过滤 `availability=unavailable` 模型 + 非 429 异常 60 秒熔断冷却，自动无缝回退内置 `18080` |

---

## 8. 摄像头占用自愈与全局代码审计修复（`v1.6.4`–`v1.6.5`）

### `v1.6.4`：摄像头占用兼容与自动重连
- `meeting_copilot/core/recorder.py`：`_open_camera_fast()` 校验真实出帧并在 `CAP_DSHOW` 被占用时自动切到 Win11 FrameServer 共享后端 `CAP_MSMF`；预览失败后每 3.5 秒静默自动重连；录音中掉线/被抢占自动热重连且不中断音频录制。
- `meeting_copilot/ui/start_dialog.py` / `i18n.py` / `main.py`：识别占用相机的程序名并双语提示，托盘线程安全告警。

### `v1.6.5`：`/boost` 全面深度审计 P0/P1/P2 一次性修复
- **P0 修复**：
  1. 拆分 `asr_engine.py`（`translate_en_to_zh_hq` / `translate_zh_to_en_hq`）外层与重试层 `_open_tr_req`，彻底消除亿灵模式下不可重入 `_AILYN_SLOT_LOCK` 嵌套死锁；
  2. 补齐 `recorder.py` 顶部 `import sys`，修复 `detect_camera_holders()` 恒抛 `NameError` 问题；
  3. 修正 `main.py` `tray_message_requested.emit()` 为 2 参数并走 `i18n.tr()`。
- **P1 修复**：
  4. `local_translator.py` 补声明 `global _TRANSLATOR_LAST_ACTIVITY`，避免活跃翻译满 5 分钟被看门狗误卸载；
  5. `asr_engine.py` `batch_translate_segments()` 本地 18081 部分完成后过滤 `pending`，绝不重翻/覆盖已成功段落；
  6. `antigravity_bridge.py` / `asr_engine.py` / `ailyn_hub_adapter.py` 实现亿灵单次请求失败（含 HTTP 200 流式中断）当场无缝切回内置 `18080` 重试并 60s 熔断；
  7. `ailyn_hub_adapter.py` 严格执行 `offline_only_mode` 下仅选 `location == "local"` 及 `availability` 就绪白名单；
  8. 统一 `meetingsense_cli.py` 与 `config.py` 的 `DATA_DIR` 优先级；
  9. `meetingsense_cli.py` `cmd_stop()` 在未运行/未录制时不再遗留 `agent_stop_request.json`，`cmd_start()` 与 `main.py` 同步清理互斥残留。
- **P2 硬化**：可取消 `_AILYN_SLOT_LOCK` 等待、`force_refresh=True` 清除冷却、64 位 Job Object `argtypes/restype`、手动释放内存联动 `18081`、`pending_prewarm.join(4.2s)`、录像热重连自适应 `resize` 防丢帧、预览自动重试防闪烁、`WinDLL(use_last_error=True)`、`install_to_ailyn.ps1` `$` 路径安全替换与文档修正。
