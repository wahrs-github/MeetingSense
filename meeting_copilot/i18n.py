# -*- coding: utf-8 -*-
"""
MeetingSense Copilot Internationalization (i18n) Module
Supports live Chinese ('zh') and English ('en') UI switching with settings persistence.
"""

import threading
from typing import Callable, Dict, List, Optional

from meeting_copilot.config import load_settings, save_settings

_LANG_LOCK = threading.RLock()
_CURRENT_LANG: Optional[str] = None
_LISTENERS: List[Callable[[str], None]] = []


def normalize_language(lang: Optional[str]) -> str:
    val = str(lang or "zh").strip().lower()
    if val.startswith("en"):
        return "en"
    return "zh"


def get_language() -> str:
    global _CURRENT_LANG
    with _LANG_LOCK:
        if _CURRENT_LANG is None:
            try:
                _CURRENT_LANG = normalize_language(load_settings().get("language", "zh"))
            except Exception:
                _CURRENT_LANG = "zh"
        return _CURRENT_LANG


def is_english(lang: Optional[str] = None) -> bool:
    return normalize_language(lang if lang is not None else get_language()) == "en"


def set_language(lang: str, persist: bool = True, notify: bool = True) -> str:
    global _CURRENT_LANG
    norm = normalize_language(lang)
    with _LANG_LOCK:
        _CURRENT_LANG = norm
        if persist:
            try:
                settings = load_settings()
                if settings.get("language") != norm:
                    settings["language"] = norm
                    save_settings(settings)
            except Exception as e:
                print(f"[i18n] Failed to persist language setting: {e}")
        listeners = list(_LISTENERS) if notify else []
    for cb in listeners:
        try:
            cb(norm)
        except Exception:
            pass
    return norm


def register_language_listener(cb: Callable[[str], None]) -> None:
    with _LANG_LOCK:
        if cb not in _LISTENERS:
            _LISTENERS.append(cb)


def unregister_language_listener(cb: Callable[[str], None]) -> None:
    with _LANG_LOCK:
        if cb in _LISTENERS:
            _LISTENERS.remove(cb)


_STRINGS: Dict[str, Dict[str, str]] = {
    "zh": {
        # General / Language
        "lang_label": "界面与转录语言:",
        "lang_zh": "中文 (简体)",
        "lang_en": "English",
        "lang_toggle_btn": "EN",
        "lang_toggle_tip": "切换为英文界面与英文转录模式",
        "menu_switch_lang": "🌐 切换为 English 模式",
        "cancel": "取消",
        "save": "保存",
        "close": "关闭",
        "minimize": "最小化",
        "maximize": "最大化 / 还原",
        "confirm_delete": "确认删除",
        "delete_from_disk_btn": "彻底删除磁盘文件",
        "translating_live": "正在实时翻译...",

        # Tray & Floating Ball
        "tray_tooltip": "MeetingSense · 静默会议副驾驶",
        "tray_start": "🎙️  开始录制会议",
        "tray_stop": "⏹️  停止并生成纪要",
        "tray_history": "📄  历史会议与纪要",
        "tray_settings": "⚙️  采集设置",
        "tray_quit": "退出 MeetingSense",
        "ball_tip_idle": "点击开始会议感知\n右键打开快捷菜单",
        "ball_tip_rec": "正在录制会议\n点击图标控制暂停、字幕、停止",
        "ball_btn_subtitles": "显示 / 隐藏实时字幕",
        "ball_btn_pause": "暂停录制",
        "ball_btn_resume": "恢复录制",
        "ball_btn_stop": "停止并生成纪要",
        "ball_btn_history": "历史会议与纪要",
        "ball_menu_start": "开始录制会议",
        "ball_menu_history": "历史会议与纪要",
        "ball_menu_settings": "采集与设备设置",
        "ball_menu_quit": "退出程序",
        "notify_title": "MeetingSense",
        "notify_rec_started": "已开始录制会议，正在实时转写与感知画面。",
        "notify_rec_done": "会议纪要已生成：{title}",
        "notify_lang_switched": "已切换为中文界面与中文转录模式",

        # Start / Settings Dialog
        "start_title": "开始会议感知",
        "settings_title": "采集与语言设置",
        "card_audio_title": "麦克风与系统音频",
        "card_audio_sub": "SenseVoice 中英双语实时识别，自动区分多人声纹",
        "card_cam_title": "高清双摄像头视觉感知",
        "card_cam_sub": "支持双摄像头同屏或单镜头切换，自动锁定人像与白板",
        "lbl_input_dev": "输入设备:",
        "lbl_mic_level": "麦克风电平:",
        "lbl_cam_view": "镜头画面:",
        "btn_refresh_tip": "重新扫描新插入的麦克风与摄像头设备",
        "mic_auto": "自动选择最佳麦克风",
        "cam_both": "双摄像头同屏显示 (摄像头 1 + 摄像头 2)",
        "cam_1": "仅显示 摄像头 1 (左/主视角)",
        "cam_2": "仅显示 摄像头 2 (右/白板视角)",
        "cam_preview_placeholder": "镜头预览",
        "cam_status_connecting": "● 正在连接摄像头...",
        "cam_detail_init": "正在初始化视频设备...",
        "cam_status_ready": "● 摄像头画面已就绪",
        "cam_status_off": "● 视觉感知已关闭",
        "cam_detail_off": "仅录制音频与语音转写，不开启摄像头",
        "cam_status_unavail": "● 未检测到可用摄像头",
        "cam_detail_unavail": "请检查摄像头连接，系统每 3 秒自动重连",
        "cam_status_occupied": "● 摄像头正被 {apps} 占用",
        "cam_detail_occupied": "关闭占用程序后将自动重连，也可直接纯音频录制",
        "cam_recording_occupied": "摄像头正被 {apps} 占用，已保持音频录制并后台自动重连。",
        "cam_recording_unavail": "无法开启摄像头（可能被其他程序占用），已保持音频录制并后台自动重连。",
        "cam_status_in_use": "● 摄像头正在录制中",
        "cam_detail_in_use": "录制期间画面由主采集引擎接管",
        "cam_detail_dual": "{w}×{h} 双摄同屏 · 实时预览",
        "cam_detail_single": "{w}×{h} 摄像头 {idx} · 实时预览",
        "cam_detail_live": "{w}×{h} 实时预览",
        "chk_sys_audio": "录制系统声音",
        "chk_screen_capture": "捕捉电脑屏幕",
        "chk_auto_ocr": "白板/PPT 自动抓拍",
        "chk_remember": "记住当前选择，下次点击悬浮球直接开始",
        "btn_start_rec": "开始录制",
        "btn_save_settings": "保存设置",

        # Live Subtitles
        "sub_ready": "实时字幕就绪",
        "sub_listening": "正在聆听会议发言...",
        "sub_copy": "复制",
        "sub_copied": "已复制",
        "sub_close_tip": "隐藏字幕条",
        "sub_copy_tip": "复制当前字幕",
        "sub_translating": "正在实时翻译...",
        "speaker_default": "发言人 1",

        # Camera PiP
        "pip_dual": "双摄像头",
        "pip_cam1": "摄像头 1",
        "pip_cam2": "摄像头 2",
        "pip_snap": "拍板书",
        "pip_switch": "切镜头",
        "pip_connecting": "正在连接高清摄像头...",
        "pip_tip_snap": "拍板书（立即抓拍当前画面并 OCR）",
        "pip_tip_cam": "切换镜头视角（双摄 / 镜头1 / 镜头2）",
        "pip_tip_mirror": "镜像翻转（水平翻转画面）",
        "pip_tip_fs_enter": "全屏显示摄像头",
        "pip_tip_fs_exit": "退出全屏（ESC）",
        "pip_tip_close": "关闭摄像头浮窗",

        # History Dialog
        "hist_win_title": "MeetingSense 会议纪要",
        "hist_btn_record": "+ 开始录制",
        "hist_btn_import": "导入音视频",
        "hist_nav_meetings": "会议记录",
        "hist_nav_speakers": "团队声纹库",
        "hist_search_ph": "搜索会议标题或发言内容...",
        "hist_count": "共 {n} 场会议",
        "hist_clear_all": "清空全部",
        "hist_export": "导出 ⌄",
        "hist_copy_min": "复制纪要",
        "hist_copied": "已复制 ✓",
        "hist_tab_min": "纪要",
        "hist_tab_trans": "逐字稿",
        "hist_tab_trans_n": "逐字稿 {n}",
        "hist_tab_trans_match": "逐字稿 ({n} 处匹配)",
        "hist_tab_slides": "板书",
        "hist_tab_slides_n": "板书 {n}",
        "hist_empty_title": "还没有会议记录",
        "hist_empty_sub": "点击桌面右侧悬浮球即可开始录制，结束后智能纪要与原声回放会出现在这里。",
        "hist_ai_badge": "✦ 本地大模型提炼 · 结构化纪要",
        "hist_auto_badge": "✦ 智能感知纪要",
        "hist_regen": "↻ 重新生成",
        "hist_deepen": "✦ 生成 AI 深度提炼",
        "hist_player_hint": "点击逐字稿定位回放",
        "hist_speakers_title": "团队声纹库",
        "hist_speakers_sub": "基于 CAM++ 声纹模型与人脸视觉特征，在会议中自动识别发言人身份",
        "hist_speakers_add": "+ 手动录入发言人",
        "hist_speakers_count": "已录入成员 ({n})",
        "hist_speakers_empty_title": "暂未录入团队成员声纹",
        "hist_speakers_empty_desc": "录入声纹与照片后，系统将在会议中自动匹配发言人姓名与头像，\n生成更精准的逐字稿与结构化纪要。",
        "hist_speakers_empty_btn": "+ 录入第一位团队成员",
        "hist_menu_folder": "在文件夹中显示",
        "hist_menu_delete": "删除此记录",
        "hist_del_title": "删除这条会议记录？",
        "hist_del_msg": "仅从列表中移除，录音、录像等原始文件仍安全保留在磁盘上。",
        "hist_clear_title": "清空全部会议记录？",
        "hist_clear_msg": "仅清空列表，录音、录像与纪要文件仍安全保留在磁盘上。",
        "hist_export_md": "导出 Markdown 纪要 (.md)",
        "hist_export_docx": "导出 Word 图文纪要 (.docx)",
        "hist_export_docx_dialog": "导出 Word 图文纪要",
        "hist_export_docx_ok": "✓ 已导出 Word 图文纪要",
        "hist_export_docx_fail": "导出 Word 失败",
        "hist_tpl_label": "模板",
        "hist_tpl_busy": "该场会议正在生成纪要，请稍候...",
        "hist_export_html": "导出独立 HTML 报告 (.html)",
        "hist_export_txt": "导出纯文本逐字稿 (.txt)",
        "hist_export_pdf": "另存板书与白板 PDF (.pdf)",
        "hist_export_copy": "复制 Markdown 全文",
        "hist_export_dir": "在资源管理器中打开会话目录",
        "hist_metric_dur": "时长",
        "hist_metric_spk": "发言人",
        "hist_metric_chars": "字数",
        "hist_metric_slides": "板书",
        "hist_no_trans": "暂无语音逐字稿记录",
        "hist_no_slides": "本场会议未抓拍到板书或 PPT 画面",
        "hist_today": "今天",
        "hist_yesterday": "昨天",
        "hist_last7": "过去 7 天",
        "hist_earlier": "更早",
    },
    "en": {
        # General / Language
        "lang_label": "UI & ASR Language:",
        "lang_zh": "中文 (简体)",
        "lang_en": "English",
        "lang_toggle_btn": "中文",
        "lang_toggle_tip": "Switch to Chinese UI & Chinese ASR mode",
        "menu_switch_lang": "🌐 切换为中文模式 (Chinese)",
        "cancel": "Cancel",
        "save": "Save",
        "close": "Close",
        "minimize": "Minimize",
        "maximize": "Maximize / Restore",
        "confirm_delete": "Delete",
        "delete_from_disk_btn": "Delete Disk Files",
        "translating_live": "Translating live...",

        # Tray & Floating Ball
        "tray_tooltip": "MeetingSense · AI Meeting Copilot",
        "tray_start": "🎙️  Start Recording",
        "tray_stop": "⏹️  Stop & Generate Summary",
        "tray_history": "📄  Meetings & Summaries",
        "tray_settings": "⚙️  Capture Settings",
        "tray_quit": "Quit MeetingSense",
        "ball_tip_idle": "Click to start meeting capture\nRight-click for quick menu",
        "ball_tip_rec": "Recording in progress\nClick icons to pause, toggle captions, or stop",
        "ball_btn_subtitles": "Show / Hide Live Captions",
        "ball_btn_pause": "Pause Recording",
        "ball_btn_resume": "Resume Recording",
        "ball_btn_stop": "Stop & Summarize",
        "ball_btn_history": "Meetings & Summaries",
        "ball_menu_start": "Start Recording",
        "ball_menu_history": "Meetings & Summaries",
        "ball_menu_settings": "Capture & Language Settings",
        "ball_menu_quit": "Quit",
        "notify_title": "MeetingSense",
        "notify_rec_started": "Recording started. Live English transcription & translation active.",
        "notify_rec_done": "Meeting summary ready: {title}",
        "notify_lang_switched": "Switched to English UI & English ASR mode (Chinese auto-translates to English)",

        # Start / Settings Dialog
        "start_title": "Start Meeting Capture",
        "settings_title": "Capture & Language Settings",
        "card_audio_title": "Microphone & System Audio",
        "card_audio_sub": "Real-time English ASR by default; Chinese speech auto-translates to English",
        "card_cam_title": "HD Dual-Camera Vision",
        "card_cam_sub": "Dual-lens split or single-lens view with face & whiteboard capture",
        "lbl_input_dev": "Input Device:",
        "lbl_mic_level": "Mic Level:",
        "lbl_cam_view": "Camera View:",
        "btn_refresh_tip": "Rescan newly plugged microphones and cameras",
        "mic_auto": "Auto-select best microphone",
        "cam_both": "Dual-Camera Split View (Cam 1 + Cam 2)",
        "cam_1": "Camera 1 Only (Left / Primary)",
        "cam_2": "Camera 2 Only (Right / Whiteboard)",
        "cam_preview_placeholder": "Preview",
        "cam_status_connecting": "● Connecting camera...",
        "cam_detail_init": "Initializing video device...",
        "cam_status_ready": "● Camera ready",
        "cam_status_off": "● Camera vision disabled",
        "cam_detail_off": "Audio recording & transcription only",
        "cam_status_unavail": "● No camera detected",
        "cam_detail_unavail": "Check connection — auto-reconnecting every 3s",
        "cam_status_occupied": "● Camera in use by {apps}",
        "cam_detail_occupied": "Auto-reconnects once released, or record audio-only",
        "cam_recording_occupied": "Camera is occupied by {apps}. Audio recording continues; auto-reconnecting in background.",
        "cam_recording_unavail": "Camera unavailable (may be in use). Audio recording continues; auto-reconnecting in background.",
        "cam_status_in_use": "● Camera recording in progress",
        "cam_detail_in_use": "Camera feed is active in main recorder",
        "cam_detail_dual": "{w}×{h} Dual-Lens · Live Preview",
        "cam_detail_single": "{w}×{h} Camera {idx} · Live Preview",
        "cam_detail_live": "{w}×{h} Live Preview",
        "chk_sys_audio": "Record system audio",
        "chk_screen_capture": "Capture screen",
        "chk_auto_ocr": "Auto-capture slides/whiteboard",
        "chk_remember": "Remember settings and start directly next time",
        "btn_start_rec": "Start Recording",
        "btn_save_settings": "Save Settings",

        # Live Subtitles
        "sub_ready": "Live Captions Ready",
        "sub_listening": "Listening for speech...",
        "sub_copy": "Copy",
        "sub_copied": "Copied",
        "sub_close_tip": "Hide caption bar",
        "sub_copy_tip": "Copy current caption",
        "sub_translating": "Translating to English...",
        "speaker_default": "Speaker 1",

        # Camera PiP
        "pip_dual": "Dual Cam",
        "pip_cam1": "Cam 1",
        "pip_cam2": "Cam 2",
        "pip_snap": "Snap",
        "pip_switch": "Switch",
        "pip_connecting": "Connecting HD camera...",
        "pip_tip_snap": "Snap whiteboard / slide with OCR",
        "pip_tip_cam": "Switch camera view (Dual / Cam 1 / Cam 2)",
        "pip_tip_mirror": "Flip horizontally (Mirror)",
        "pip_tip_fs_enter": "Fullscreen camera view",
        "pip_tip_fs_exit": "Exit fullscreen (ESC)",
        "pip_tip_close": "Hide camera preview",

        # History Dialog
        "hist_win_title": "MeetingSense · Summaries",
        "hist_btn_record": "+ Record",
        "hist_btn_import": "Import",
        "hist_nav_meetings": "Meetings",
        "hist_nav_speakers": "Voiceprints",
        "hist_search_ph": "Search meetings or transcripts...",
        "hist_count": "{n} meetings",
        "hist_clear_all": "Clear All",
        "hist_export": "Export ⌄",
        "hist_copy_min": "Copy Summary",
        "hist_copied": "Copied ✓",
        "hist_tab_min": "Summary",
        "hist_tab_trans": "Transcript",
        "hist_tab_trans_n": "Transcript {n}",
        "hist_tab_trans_match": "Transcript ({n} hits)",
        "hist_tab_slides": "Slides",
        "hist_tab_slides_n": "Slides {n}",
        "hist_empty_title": "No meetings yet",
        "hist_empty_sub": "Click the floating orb on the right edge to start recording. Summaries and audio playback will appear here.",
        "hist_ai_badge": "✦ Local LLM · Structured Summary",
        "hist_auto_badge": "✦ Smart Summary",
        "hist_regen": "↻ Regenerate",
        "hist_deepen": "✦ Generate AI Summary",
        "hist_player_hint": "Click transcript to seek audio",
        "hist_speakers_title": "Team Voiceprint Library",
        "hist_speakers_sub": "Powered by CAM++ voiceprints and facial features to identify speakers automatically",
        "hist_speakers_add": "+ Enroll Speaker",
        "hist_speakers_count": "Enrolled Members ({n})",
        "hist_speakers_empty_title": "No enrolled speakers yet",
        "hist_speakers_empty_desc": "Enroll voice samples and photos so MeetingSense can automatically identify speakers\nand attribute transcripts and summaries accurately.",
        "hist_speakers_empty_btn": "+ Enroll First Member",
        "hist_menu_folder": "Show in Explorer",
        "hist_menu_delete": "Delete Record",
        "hist_del_title": "Delete this meeting record?",
        "hist_del_msg": "Removes from list only; audio, video, and summary files remain safely on disk.",
        "hist_clear_title": "Clear all meeting records?",
        "hist_clear_msg": "Clears list only; audio, video, and summary files remain safely on disk.",
        "hist_export_md": "Export Markdown Summary (.md)",
        "hist_export_docx": "Export Word Document (.docx)",
        "hist_export_docx_dialog": "Export Word Summary",
        "hist_export_docx_ok": "✓ Exported Word document",
        "hist_export_docx_fail": "Failed to export Word",
        "hist_tpl_label": "Template",
        "hist_tpl_busy": "Summary generation is already in progress for this meeting...",
        "hist_export_html": "Export Standalone HTML Report (.html)",
        "hist_export_txt": "Export Plain Text Transcript (.txt)",
        "hist_export_pdf": "Save Slides & Whiteboard PDF (.pdf)",
        "hist_export_copy": "Copy Full Markdown",
        "hist_export_dir": "Open Session Folder",
        "hist_metric_dur": "Duration",
        "hist_metric_spk": "Speakers",
        "hist_metric_chars": "Words/Chars",
        "hist_metric_slides": "Slides",
        "hist_no_trans": "No transcript segments recorded",
        "hist_no_slides": "No slides or whiteboard snapshots captured",
        "hist_today": "Today",
        "hist_yesterday": "Yesterday",
        "hist_last7": "Last 7 Days",
        "hist_earlier": "Earlier",
    },
}


def tr(key: str, lang: Optional[str] = None, **kwargs) -> str:
    code = normalize_language(lang if lang is not None else get_language())
    table = _STRINGS.get(code, _STRINGS["zh"])
    text = table.get(key, _STRINGS["zh"].get(key, key))
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


def display_speaker_name(name: Optional[str], lang: Optional[str] = None) -> str:
    """Translates default anonymous speaker labels ('发言人 1' -> 'Speaker 1') in EN mode."""
    import re
    raw = str(name or "").strip()
    if not raw:
        return "Speaker 1" if is_english(lang) else "发言人 1"
    if is_english(lang):
        m = re.fullmatch(r"发言人\s*(\d+)", raw)
        if m:
            return f"Speaker {m.group(1)}"
    else:
        m = re.fullmatch(r"Speaker\s*(\d+)", raw, flags=re.IGNORECASE)
        if m:
            return f"发言人 {m.group(1)}"
    return raw


def fmt_duration_i18n(dur_str: Optional[str], lang: Optional[str] = None) -> str:
    """Formats Chinese duration strings like '1分56秒' / '28秒' into '1m 56s' / '28s' in EN mode."""
    import re
    s = str(dur_str or "").strip()
    if not s or not is_english(lang):
        return s
    m = re.fullmatch(r"(\d+)\s*小时\s*(\d+)\s*分(?:\s*(\d+)\s*秒)?", s)
    if m:
        return f"{m.group(1)}h {m.group(2)}m" + (f" {m.group(3)}s" if m.group(3) else "")
    m = re.fullmatch(r"(\d+)\s*分\s*(\d+)\s*秒", s)
    if m:
        return f"{m.group(1)}m {m.group(2)}s"
    m = re.fullmatch(r"(\d+)\s*分", s)
    if m:
        return f"{m.group(1)}m"
    m = re.fullmatch(r"(\d+)\s*秒", s)
    if m:
        return f"{m.group(1)}s"
    return s
