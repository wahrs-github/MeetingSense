---
name: meetingsense
description: "Control local MeetingSense recording, inspect live meeting transcripts/whiteboards, search past meeting history, and save refined AI minutes back to MeetingSense."
metadata:
  version: "1.0.0"
---

# MeetingSense Copilot

Use this skill whenever the user wants to control **MeetingSense** (start/stop a meeting recording), check what is being discussed right now in an ongoing meeting, search or read past meeting minutes/transcripts/slides, or write a newly refined Markdown summary back into MeetingSense.

## Usage guidelines

- All commands return structured UTF-8 JSON on stdout. Parse the JSON and present a clear, concise answer to the user without dumping raw file paths unless explicitly requested.
- When starting a meeting (`start`), `meetingsense_cli.py` automatically launches MeetingSense if it is not already running, then triggers recording (`--mode video` for mic+camera or `--mode audio` for audio-only).
- When the user asks about an ongoing meeting ("what did we just discuss?", "summarize the last 5 minutes"), call `context --last_minutes 5`.
- When the user asks about past meetings ("what did we decide yesterday?", "find the meeting about Agent Harness"), call `list --query <keyword>` first, then call `get --session_id <id>` (add `--include_transcript` if detailed quotes or timestamps are needed).
- When the user asks to rewrite, translate, or upgrade a meeting's summary and save it back into MeetingSense, call `save_minutes --session_id <id> --markdown_file <temp-md-path>` (or `--markdown "..."` for short summaries). MeetingSense will refresh automatically.
- If a command exits non-zero or returns `"error"`, report the error clearly to the user.

## Python runtime

`meetingsense_cli.py` uses **only the Python standard library** (zero third-party dependencies), so it runs cleanly with either the system `python` or Ailyn's bundled Python runtime.

On Windows, locate Ailyn's bundled runtime if `python` is unavailable on `PATH`:

```powershell
$ailynExe = Get-Process -Name ailyn -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Path
$bundledPython = if ($ailynExe) { Join-Path (Split-Path $ailynExe) 'resources\skill_runtime\python\python.exe' } else { "$env:LOCALAPPDATA\Programs\Ailyn\resources\skill_runtime\python\python.exe" }
```

## Commands

Replace `<SCRIPT>` with the installed script path:
`C:/Users/PTL326/.ailyn/agent/skills/meetingsense/scripts/meetingsense_cli.py`

### 1. Check status
```bash
python <SCRIPT> status
```

### 2. Start meeting recording (`video` = mic + camera, `audio` = audio only)
```bash
python <SCRIPT> start --mode video
python <SCRIPT> start --mode audio
```

### 3. Stop meeting recording & trigger summary
```bash
python <SCRIPT> stop
```

### 4. Get real-time context from an ongoing meeting
```bash
python <SCRIPT> context --last_minutes 5
```

### 5. List or search historical meetings
```bash
python <SCRIPT> list --limit 10
python <SCRIPT> list --limit 10 --query "Harness"
```

### 6. Read a meeting's summary, slide OCR, and optional full transcript
```bash
python <SCRIPT> get
python <SCRIPT> get --session_id meeting_20261225_162113 --include_transcript
```

### 7. Save refined Markdown minutes back into MeetingSense
```bash
python <SCRIPT> save_minutes --session_id meeting_20261225_162113 --markdown "# Meeting Title\n\n## Summary\n..."
python <SCRIPT> save_minutes --session_id meeting_20261225_162113 --markdown_file C:/path/to/summary.md
```
