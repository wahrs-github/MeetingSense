# -*- coding: utf-8 -*-
"""
Model Context Protocol (MCP) Server for MeetingSense Copilot.
Enables Antigravity, Cursor, WorkBuddy, and other MCP-compliant agents
to control recording, query live meeting context, and retrieve structured minutes.
"""

import json
import sys
from pathlib import Path
from typing import Any, Dict
from meeting_copilot.config import DATA_DIR, RECORDINGS_DIR, _atomic_write_text, load_history


def _is_contained_path(path_value: Any, allowed_roots=(DATA_DIR, RECORDINGS_DIR)) -> bool:
    """Reject path traversal outside MeetingSense data/recordings directories."""
    if not path_value:
        return False
    try:
        resolved = Path(str(path_value)).resolve()
    except Exception:
        return False
    for root in allowed_roots:
        try:
            if resolved.is_relative_to(Path(root).resolve()):
                return True
        except Exception:
            continue
    return False


def handle_tool_call(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch MCP tool calls."""
    arguments = arguments or {}

    if tool_name == "start_meeting":
        mode = str(arguments.get("mode", "video"))
        if mode not in ("audio", "video"):
            return {"error": f"Invalid mode: {mode}. Expected 'audio' or 'video'."}
        req_file = DATA_DIR / "agent_start_request.json"
        _atomic_write_text(req_file, json.dumps({"mode": mode}, ensure_ascii=False))
        return {"status": "started", "message": f"已触发开始 {mode} 模式会议录制。"}

    elif tool_name == "stop_meeting":
        req_file = DATA_DIR / "agent_stop_request.json"
        _atomic_write_text(req_file, json.dumps({"stop": True}, ensure_ascii=False))
        return {"status": "stopping", "message": "已发送会议停止信号，后台正在整理纪要与PDF。"}

    elif tool_name == "get_meeting_context":
        try:
            last_minutes = float(arguments.get("last_minutes", 3.0) or 3.0)
        except (TypeError, ValueError):
            last_minutes = 3.0
        live_file = DATA_DIR / "live_context.json"
        if not live_file.exists():
            return {"status": "idle", "message": "当前未在录制会议或无实时上下文。"}
        try:
            ctx = json.loads(live_file.read_text(encoding="utf-8"))
            if isinstance(ctx, dict) and isinstance(ctx.get("recent_transcripts"), list) and last_minutes > 0:
                recent = ctx["recent_transcripts"]
                if recent:
                    max_end = max(float(s.get("end", 0) or 0) for s in recent)
                    cutoff = max(0.0, max_end - last_minutes * 60.0)
                    ctx["recent_transcripts"] = [s for s in recent if float(s.get("end", 0) or 0) >= cutoff]
            return ctx
        except Exception as e:
            return {"error": str(e)}

    elif tool_name == "generate_minutes":
        history = load_history()
        if not history:
            return {"error": "暂无已完成的会议记录。"}
        latest = history[0]
        md_path = latest.get("minutes_md_path")
        pdf_path = latest.get("slides_pdf_path")
        md_content = ""
        if md_path and _is_contained_path(md_path) and Path(str(md_path)).exists():
            md_content = Path(str(md_path)).read_text(encoding="utf-8")
        safe_pdf = str(pdf_path) if _is_contained_path(pdf_path) else ""
        return {
            "title": latest.get("title"),
            "date": latest.get("date"),
            "duration": latest.get("duration"),
            "minutes_markdown": md_content,
            "slides_pdf_path": safe_pdf,
        }

    elif tool_name == "save_minutes":
        from meeting_copilot.agent_bridge.antigravity_bridge import save_ai_minutes
        from meeting_copilot.config import RECORDINGS_DIR
        sid = str(arguments.get("session_id", "") or "").strip()
        if not sid:
            history = load_history()
            if not history:
                return {"error": "暂无已完成的会议记录。"}
            sid = str(history[0].get("session_id") or "").strip()
        if not sid or any(tok in sid for tok in ("/", "\\", "..")) or not _is_contained_path(RECORDINGS_DIR / sid):
            return {"error": "无效的会议 ID 或路径越界。"}
        path = save_ai_minutes(sid, str(arguments.get("markdown", "")))
        if not path or not _is_contained_path(path):
            return {"error": "未找到对应会议记录。"}
        return {"status": "saved", "path": path, "message": "智能纪要已保存，MeetingSense 窗口将自动显示。"}

    else:
        return {"error": f"Unknown tool: {tool_name}"}


def _write_jsonrpc(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    """Stdio-based JSON-RPC MCP server loop."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg_id = None
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                continue
            method = req.get("method")
            msg_id = req.get("id")

            # JSON-RPC / MCP notifications carry no id and must NOT receive a response
            if msg_id is None or (isinstance(method, str) and method.startswith("notifications/")):
                continue

            if method == "initialize":
                params = req.get("params") or {}
                client_proto = str(params.get("protocolVersion") or "2024-11-05")
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": client_proto,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "meetingsense-copilot", "version": "1.0.0"},
                    },
                }
            elif method == "ping":
                resp = {"jsonrpc": "2.0", "id": msg_id, "result": {}}
            elif method == "tools/list":
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "tools": [
                            {
                                "name": "start_meeting",
                                "description": "启动会议视听感知与实时转录",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {
                                        "mode": {"type": "string", "enum": ["audio", "video"], "default": "video"}
                                    }
                                }
                            },
                            {
                                "name": "stop_meeting",
                                "description": "停止会议录制并生成会议纪要与板书PDF",
                                "inputSchema": {"type": "object", "properties": {}}
                            },
                            {
                                "name": "get_meeting_context",
                                "description": "会中静默提问：获取最近几分钟的实时字幕与屏幕/板书快照",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {
                                        "last_minutes": {"type": "number", "default": 3.0}
                                    }
                                }
                            },
                            {
                                "name": "generate_minutes",
                                "description": "获取最新一场会议的完整纪要与PDF材料",
                                "inputSchema": {"type": "object", "properties": {}}
                            },
                            {
                                "name": "save_minutes",
                                "description": "将 Agent 生成的智能会议纪要（Markdown）保存回 MeetingSense，纪要窗口会自动显示",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {
                                        "session_id": {"type": "string", "description": "会议 session_id，留空表示最新一场"},
                                        "markdown": {"type": "string"}
                                    },
                                    "required": ["markdown"]
                                }
                            }
                        ]
                    }
                }
            elif method == "tools/call":
                params = req.get("params") or {}
                t_name = str(params.get("name") or "")
                t_args = params.get("arguments") or {}
                res = handle_tool_call(t_name, t_args)
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]},
                }
            else:
                resp = {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

            _write_jsonrpc(resp)
        except json.JSONDecodeError as e:
            _write_jsonrpc({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {e}"}})
        except Exception as e:
            if msg_id is not None:
                _write_jsonrpc({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32603, "message": f"Internal error: {e}"}})
            sys.stderr.write(f"MCP error: {e}\n")
            sys.stderr.flush()


if __name__ == "__main__":
    main()
