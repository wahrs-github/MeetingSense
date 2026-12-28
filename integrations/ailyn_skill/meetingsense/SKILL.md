---
name: meetingsense
description: "打开/启动/控制本地 MeetingSense 会议软件（开始录会、纯音频录会、停止录会）、查看当前正在开的会议实时转写与板书、搜索和读取历史会议记录与会议纪要、以及将改写后的会议纪要回写保存进 MeetingSense。Control local MeetingSense app (launch, start/stop recording, live context, search/read past meeting history & minutes, save refined minutes)."
metadata:
  version: "1.1.0"
---

# MeetingSense Copilot

**CRITICAL FAST-PATH RULE**: Whenever the user mentions **MeetingSense**, **打开 MeetingSense**, **启动 MeetingSense**, **开始录会 / 录一场会**, **停止录会**, **刚才会议讨论了什么**, **查会议记录 / 会议纪要**, or **回写/保存纪要**:
- **NEVER** search Desktop, Documents, shortcuts (`.lnk`), or list repository directories!
- **IMMEDIATELY** run the single matching `meetingsense_cli.py` command below in **ONE step** and report the JSON result concisely to the user.

## Fast Commands (1-Step Direct Execution)

Use Ailyn's bundled Python or `python` on `PATH` to run:
`C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py`

1. **打开 MeetingSense 并开始录会（音视频模式，未运行会自动启动软件）**：
   ```bash
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" start --mode video
   ```
2. **纯音频模式开始录会（不开摄像头）**：
   ```bash
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" start --mode audio
   ```
3. **停止录制并触发生成会议纪要**：
   ```bash
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" stop
   ```
4. **查看当前运行/录制状态**：
   ```bash
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" status
   ```
5. **查看正在进行的会议最近 N 分钟讨论内容与板书**：
   ```bash
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" context --last_minutes 5
   ```
6. **列出或按关键词搜索历史会议记录**：
   ```bash
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" list --limit 10
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" list --limit 10 --query "关键词"
   ```
7. **读取某场会议的纪要、板书 OCR 及可选逐字稿**：
   ```bash
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" get
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" get --session_id meeting_20261225_162113 --include_transcript
   ```
8. **将重写/翻译后的 Markdown 纪要回写保存进 MeetingSense（界面自动刷新）**：
   ```bash
   python "C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py" save_minutes --session_id meeting_20261225_162113 --markdown_file C:/path/to/summary.md
   ```

## Usage guidelines

- All commands return structured UTF-8 JSON on stdout in <0.2s. Parse the JSON and reply clearly and concisely in the user's language without dumping raw file paths or running extra follow-up `ls` / `Get-ChildItem` commands.
- `start` automatically launches MeetingSense if it is not running and triggers recording immediately — **do not verify by listing directories or inspecting `.lnk` shortcuts afterward**.
- If `python` is unavailable on `PATH`, locate Ailyn's bundled Python runtime:
  `"$env:LOCALAPPDATA\Programs\Ailyn\resources\skill_runtime\python\python.exe"`
- If a command exits non-zero or returns `"ok": false`, report the `"error"` clearly to the user.
