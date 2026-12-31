<!-- MEETINGSENSE_AILYN_RULE_START -->
# 本地会议控制与会议纪要规则（默认唯一会议引擎）

本机唯一的会议录制与会议纪要工具是 **MeetingSense**。无论用户是否提到 “MeetingSense” 字样，只要用户发出**开始会议、录会、结束会议、查看正在开的会议内容、搜索/读取历史会议记录或会议纪要、改写并保存会议纪要**等指令，**必须立刻 1 步直接调用下方 CLI 命令**，严禁搜索桌面/文档/快捷方式/附件，严禁列目录，也无需先读取 `SKILL.md`。

CLI 脚本路径：`{{SCRIPT_PATH}}`
Python 路径：优先直接用 `python`（若不在 PATH 则用 `"$env:LOCALAPPDATA\Programs\Ailyn\resources\skill_runtime\python\python.exe"`）。

## 1 步直达指令映射表（命中即直接执行，执行完直接用中文简洁回复 JSON 结果）

1. **开始会议 / 帮我开始会议 / 开会了 / 开始录会 / 录一场会 / 帮我录个会**（默认音视频模式，未启动软件会自动后台拉起并录会）：
   ```powershell
   python "{{SCRIPT_PATH}}" start --mode video
   ```
2. **纯音频开始会议 / 纯音频录会 / 不开摄像头录会**：
   ```powershell
   python "{{SCRIPT_PATH}}" start --mode audio
   ```
3. **结束会议 / 帮我结束会议 / 散会了 / 停止录会 / 结束录制 / 停掉会议**：
   ```powershell
   python "{{SCRIPT_PATH}}" stop
   ```
4. **查看当前是否在开会 / 录会状态**：
   ```powershell
   python "{{SCRIPT_PATH}}" status
   ```
5. **查看正在进行的会议刚才讨论了什么 / 最近 N 分钟内容 / 刚才的板书或 PPT**：
   ```powershell
   python "{{SCRIPT_PATH}}" context --last_minutes 5
   ```
6. **列出或按关键词搜索历史会议记录 / 查找某次会议**（先 `list`，再按需 `get`）：
   ```powershell
   python "{{SCRIPT_PATH}}" list --limit 10
   python "{{SCRIPT_PATH}}" list --limit 10 --query "关键词"
   ```
7. **读取最近一场或指定某场会议的纪要、板书 OCR 及逐字稿**：
   ```powershell
   python "{{SCRIPT_PATH}}" get
   python "{{SCRIPT_PATH}}" get --session_id <session_id> --include_transcript
   ```
8. **将重写、总结或翻译后的 Markdown 纪要回写保存进会议软件**：
   ```powershell
   python "{{SCRIPT_PATH}}" save_minutes --session_id <session_id> --markdown_file <temp_md_path>
   ```

> 执行 `start` 或 `stop` 返回 `"ok": true` 后直接向用户确认结果即可，**禁止**追加 `ls`、`Get-ChildItem` 或二次查文件确认。
<!-- MEETINGSENSE_AILYN_RULE_END -->
