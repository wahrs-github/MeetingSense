#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meeting Assistant & Full Conversation History Migration Packager.
Exports code, offline AI models, workspace, and complete Antigravity conversation memory.
"""

import io
import os
import shutil
import sys
from pathlib import Path

if sys.stdout and hasattr(sys.stdout, 'buffer'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

CONVERSATION_ID = "2abbc3b8-43b3-47c4-a8ee-ec5f0bcb77ed"
USER_PROFILE = Path(os.environ.get("USERPROFILE", Path.home()))
DESKTOP = USER_PROFILE / "Desktop"
PACK_DIR = DESKTOP / "MeetingAssistant_Migration_Pack"


def main():
    print("=" * 60)
    print("     正在一键打包项目代码、离线AI模型与完整对话记录...     ")
    print("=" * 60)

    if PACK_DIR.exists():
        print("正在清理历史打包文件...")
        shutil.rmtree(PACK_DIR, ignore_errors=True)

    PACK_DIR.mkdir(parents=True, exist_ok=True)

    dir_plugin = PACK_DIR / "1_插件代码_Plugin" / "meeting-assistant"
    dir_ws = PACK_DIR / "2_工作区与脚本_Workspace" / "T1"
    dir_conv_brain = PACK_DIR / "3_对话记录与记忆_Conversation" / "brain" / CONVERSATION_ID
    dir_conv_ann = PACK_DIR / "3_对话记录与记忆_Conversation" / "annotations"
    dir_conv_db = PACK_DIR / "3_对话记录与记忆_Conversation" / "conversations"
    dir_model = PACK_DIR / "4_离线AI模型_Models" / "Systran--faster-whisper-small"

    for d in [dir_plugin, dir_ws, dir_conv_brain, dir_conv_ann, dir_conv_db, dir_model]:
        d.mkdir(parents=True, exist_ok=True)

    # 1. 复制插件代码 (meeting-assistant)
    src_plugin = USER_PROFILE / ".gemini" / "config" / "plugins" / "meeting-assistant"
    if src_plugin.exists():
        print("[1/4] 复制插件核心代码与Web前端 (meeting-assistant)...")
        shutil.copytree(src_plugin, dir_plugin, dirs_exist_ok=True)

    # 2. 复制工作区 (T1)
    src_ws = DESKTOP / "T1"
    if src_ws.exists():
        print("[2/4] 复制工作区脚本与录音纪要库 (T1)...")
        for item in src_ws.iterdir():
            if item.name in ["MeetingAssistant_Migration_Pack", "MeetingAssistant_Migration_Pack.zip"]:
                continue
            dest_item = dir_ws / item.name
            if item.is_dir():
                shutil.copytree(item, dest_item, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dest_item)

    # 3. 复制对话记录 (Brain + Annotations + Conversations DB)
    print(f"[3/4] 复制本次完整对话记录与记忆 (ID: {CONVERSATION_ID})...")
    src_brain = USER_PROFILE / ".gemini" / "antigravity" / "brain" / CONVERSATION_ID
    if src_brain.exists():
        shutil.copytree(src_brain, dir_conv_brain, dirs_exist_ok=True)

    src_ann = USER_PROFILE / ".gemini" / "antigravity" / "annotations" / f"{CONVERSATION_ID}.pbtxt"
    if src_ann.exists():
        shutil.copy2(src_ann, dir_conv_ann / src_ann.name)

    src_conv_dir = USER_PROFILE / ".gemini" / "antigravity" / "conversations"
    if src_conv_dir.exists():
        for f in src_conv_dir.glob(f"{CONVERSATION_ID}.db*"):
            shutil.copy2(f, dir_conv_db / f.name)

    # 4. 复制离线 AI 模型 (faster-whisper-small)
    src_model = USER_PROFILE / ".cache" / "modelscope" / "models" / "Systran--faster-whisper-small"
    if src_model.exists():
        print("[4/4] 复制离线 Faster-Whisper-Small 语音模型 (~484MB)...")
        shutil.copytree(src_model, dir_model, dirs_exist_ok=True)

    # 5. 生成恢复脚本
    restore_py_content = f'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
在新电脑上一键恢复会议助手工程与全部对话记录
"""
import io
import os
import shutil
import sys
from pathlib import Path

if sys.stdout and hasattr(sys.stdout, 'buffer'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

CONVERSATION_ID = "{CONVERSATION_ID}"
USER_PROFILE = Path(os.environ.get("USERPROFILE", Path.home()))
BASE_DIR = Path(__file__).resolve().parent

def main():
    print("=" * 60)
    print("     正在将会议助手项目与完整对话记录恢复到本电脑...     ")
    print("=" * 60)

    # 1. 恢复插件代码
    target_plugin = USER_PROFILE / ".gemini" / "config" / "plugins" / "meeting-assistant"
    src_plugin = BASE_DIR / "1_插件代码_Plugin" / "meeting-assistant"
    if src_plugin.exists():
        print(f"[1/4] 安装插件代码到: {{target_plugin}} ...")
        target_plugin.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_plugin, target_plugin, dirs_exist_ok=True)

    # 2. 恢复工作区
    target_ws = USER_PROFILE / "Desktop" / "T1"
    src_ws = BASE_DIR / "2_工作区与脚本_Workspace" / "T1"
    if src_ws.exists():
        print(f"[2/4] 恢复工作区到: {{target_ws}} ...")
        target_ws.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_ws, target_ws, dirs_exist_ok=True)

    # 3. 恢复对话记忆
    print(f"[3/4] 恢复 Antigravity 对话记忆与历史记录 (ID: {{CONVERSATION_ID}}) ...")
    target_brain = USER_PROFILE / ".gemini" / "antigravity" / "brain" / CONVERSATION_ID
    src_brain = BASE_DIR / "3_对话记录与记忆_Conversation" / "brain" / CONVERSATION_ID
    if src_brain.exists():
        target_brain.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_brain, target_brain, dirs_exist_ok=True)

    target_ann = USER_PROFILE / ".gemini" / "antigravity" / "annotations"
    src_ann = BASE_DIR / "3_对话记录与记忆_Conversation" / "annotations"
    if src_ann.exists():
        target_ann.mkdir(parents=True, exist_ok=True)
        for f in src_ann.iterdir():
            shutil.copy2(f, target_ann / f.name)

    target_conv = USER_PROFILE / ".gemini" / "antigravity" / "conversations"
    src_conv = BASE_DIR / "3_对话记录与记忆_Conversation" / "conversations"
    if src_conv.exists():
        target_conv.mkdir(parents=True, exist_ok=True)
        for f in src_conv.iterdir():
            shutil.copy2(f, target_conv / f.name)

    # 4. 恢复离线 AI 模型
    target_model = USER_PROFILE / ".cache" / "modelscope" / "models" / "Systran--faster-whisper-small"
    src_model = BASE_DIR / "4_离线AI模型_Models" / "Systran--faster-whisper-small"
    if src_model.exists():
        print(f"[4/4] 恢复离线 Faster-Whisper 模型到本地缓存: {{target_model}} ...")
        target_model.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_model, target_model, dirs_exist_ok=True)

    print("\\n" + "=" * 60)
    print("【成功】全部代码、模型、工作区与对话历史已完整恢复！")
    print("=" * 60)
    print("请确保新电脑已配置好 Python 环境并安装了依赖：")
    print("pip install faster-whisper modelscope fastapi uvicorn pydantic python-multipart numpy scipy sounddevice opencv-python")
    print("并确保安装了 ffmpeg 且已加入环境变量。\\n")

if __name__ == "__main__":
    main()
'''
    (PACK_DIR / "restore_migration.py").write_text(restore_py_content, encoding="utf-8")

    restore_bat_content = "@echo off\r\nchcp 65001 >nul\r\npython \"%~dp0restore_migration.py\"\r\npause\r\n"
    (PACK_DIR / "在新电脑上一键恢复.bat").write_text(restore_bat_content, encoding="utf-8")

    readme_content = f"""====================================================
Antigravity 智能会议助手与对话记忆 - 完整迁移包
====================================================

【包内包含内容】：
1. 1_插件代码_Plugin\\meeting-assistant:
   完整的会议助手插件源码、FastAPI 后端、Web 控制台、离线 face-api 深度人脸识别与唇动检测模型。
2. 2_工作区与脚本_Workspace\\T1:
   日常工作目录，包含启动/停止批处理脚本、已录制的音视频文件和生成的 Markdown 智能会议纪要。
3. 3_对话记录与记忆_Conversation:
   本次与 Antigravity AI 助手的全部对话历史（会话 ID: {CONVERSATION_ID}）、
   执行思考过程、交互日志与本地记忆数据库。
4. 4_离线AI模型_Models:
   已缓存的 Systran/faster-whisper-small 高精度离线中文语音大模型 (~484MB)。

【在新电脑上的使用步骤】：
步骤 1：将本文件夹（MeetingAssistant_Migration_Pack）拷贝到新电脑上；
步骤 2：鼠标双击运行包内的：
        👉 [在新电脑上一键恢复.bat]
        脚本会自动将插件、模型、工作区、对话记忆一键拷贝到新电脑当前用户的对应目录中。
步骤 3：在新电脑上确保已安装 Python（推荐 3.10 ~ 3.12）并运行：
        pip install faster-whisper modelscope fastapi uvicorn pydantic python-multipart numpy scipy sounddevice opencv-python
步骤 4：确保新电脑安装了 ffmpeg 并加入系统环境变量 PATH；
步骤 5：打开新电脑桌面的 T1 目录，双击 [启动会议助手.bat]，即可直接在浏览器畅享会议录制与实时转写！
        打开新电脑上的 Antigravity，即可看到我们的全部对话历史与记忆！
"""
    (PACK_DIR / "README_迁移说明.txt").write_text(readme_content, encoding="utf-8")

    print("\n" + "=" * 60)
    print("【打包成功】已生成完整迁移包：")
    print(f"👉 {PACK_DIR}")
    print("您可以直接将该文件夹拷贝到 U 盘或通过局域网发送到新电脑！")
    print("=" * 60)


if __name__ == "__main__":
    main()
