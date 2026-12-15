#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
新电脑环境与路径一键修复工具
用于解决跨机器迁移后 Antigravity 报 'Missing Folder: T1 does not exist' 以及 Python 依赖缺失的问题
"""
import io
import json
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path

if sys.stdout and hasattr(sys.stdout, 'buffer'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

USER_PROFILE = Path(os.environ.get("USERPROFILE", Path.home())).resolve()
CURRENT_USER = os.environ.get("USERNAME", USER_PROFILE.name)
T1_DESKTOP = USER_PROFILE / "Desktop" / "T1"

def print_header(title):
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)

def fix_antigravity_projects():
    print_header("[1/4] 修复 Antigravity 项目工作区路径")
    projects_dir = USER_PROFILE / ".gemini" / "config" / "projects"
    if not projects_dir.exists():
        print(f"[-] 未找到项目配置目录: {projects_dir}")
        return

    # 构造当前用户桌面 T1 的 URI
    drive = USER_PROFILE.drive.replace(":", "")
    parts = list(T1_DESKTOP.parts)
    # 转换为形如 file:///c%3A/Users/xxx/Desktop/T1
    encoded_drive = urllib.parse.quote(USER_PROFILE.drive, safe='')
    rel_parts = "/".join(parts[1:])
    target_uri = f"file:///{encoded_drive}/{rel_parts}".replace("\\", "/")

    fixed_count = 0
    for p_file in projects_dir.glob("*.json"):
        try:
            with open(p_file, "r", encoding="utf-8") as f:
                content = f.read()

            if "Users/123/Desktop/T1" in content or "Users\\123\\Desktop\\T1" in content or "123" in content:
                data = json.loads(content)
                if "projectResources" in data and "resources" in data["projectResources"]:
                    for res in data["projectResources"]["resources"]:
                        if "123" in res.get("folderUri", ""):
                            print(f"[+] 更新项目配置: {p_file.name}")
                            print(f"    原路径: {res['folderUri']}")
                            res["folderUri"] = target_uri
                            print(f"    新路径: {target_uri}")
                            fixed_count += 1
                with open(p_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[-] 处理 {p_file.name} 异常: {e}")

    print(f"[OK] 已修复 {fixed_count} 处 Antigravity 项目工作区指向！")

def fix_antigravity_config():
    print_header("[2/4] 修复全局配置文件路径")
    config_file = USER_PROFILE / ".gemini" / "config" / "config.json"
    if not config_file.exists():
        return
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            content = f.read()
        if "Users\\123" in content or "Users/123" in content:
            new_content = content.replace("Users\\123", f"Users\\{CURRENT_USER}").replace("Users/123", f"Users/{CURRENT_USER}")
            with open(config_file, "w", encoding="utf-8") as f:
                f.write(new_content)
            print("[OK] 全局配置已更新为当前用户名。")
    except Exception as e:
        print(f"[-] 更新全局配置失败: {e}")

def create_compatibility_junction():
    print_header("[3/4] 创建系统级路径兼容软链接 (C:\\Users\\123)")
    target_123 = Path("C:/Users/123")
    if target_123.exists():
        print(f"[OK] 兼容目录已存在: {target_123}")
        return

    cmd = f'mklink /J "C:\\Users\\123" "{USER_PROFILE}"'
    print(f"[*] 正在尝试创建目录联接: {cmd}")
    res = subprocess.run(["cmd", "/c", cmd], capture_output=True, text=True)
    if res.returncode == 0:
        print("[OK] 兼容联接创建成功！老路径 C:\\Users\\123 已无缝映射到当前用户目录。")
    else:
        print("[-] 普通权限创建联接失败（可能需要管理员权限），正在请求管理员授权...")
        ps_cmd = f'Start-Process cmd -ArgumentList \'/c mklink /J "C:\\Users\\123" "{USER_PROFILE}"\' -Verb RunAs -Wait'
        elevate_res = subprocess.run(["powershell", "-Command", ps_cmd], capture_output=True, text=True)
        if target_123.exists():
            print("[OK] 管理员授权成功，C:\\Users\\123 联接已建立！")
        else:
            print("[提示] 若弹窗被拦截，请手动右键'以管理员身份运行CMD'并执行:")
            print(f'      mklink /J "C:\\Users\\123" "{USER_PROFILE}"')

def check_python_dependencies():
    print_header("[4/4] 检查 Python 环境与依赖库")
    print(f"当前 Python 版本: {sys.version.split()[0]} ({sys.executable})")

    req_packages = [
        "fastapi",
        "uvicorn",
        "faster_whisper",
        "modelscope",
        "pydantic",
        "numpy",
        "scipy",
        "cv2"  # opencv-python
    ]

    missing = []
    for pkg in req_packages:
        try:
            __import__(pkg)
            print(f"  [√] 已安装: {pkg}")
        except ImportError:
            missing.append(pkg)
            print(f"  [X] 缺失: {pkg}")

    if missing:
        print("\n[!] 检测到新电脑缺失以下核心依赖，正在为您自动安装...")
        install_pkgs = ["faster-whisper", "modelscope", "fastapi", "uvicorn", "pydantic", "python-multipart", "numpy", "scipy", "sounddevice", "opencv-python"]
        try:
            cmd = [sys.executable, "-m", "pip", "install"] + install_pkgs + ["-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]
            print("执行:", " ".join(cmd))
            subprocess.run(cmd, check=True)
            print("[OK] 所有依赖安装完成！")
        except Exception as e:
            print(f"[-] 自动安装失败，请手动在终端运行: pip install {' '.join(install_pkgs)}")
    else:
        print("\n[OK] 所有 Python 依赖库均已就绪！")

    # 检查离线模型
    model_cache = USER_PROFILE / ".cache" / "modelscope" / "models" / "Systran--faster-whisper-small"
    if model_cache.exists():
        print(f"[OK] Faster-Whisper Small 离线模型已存在: {model_cache}")
    else:
        print(f"[提示] 未检测到离线模型缓存: {model_cache}")
        print("      建议将老电脑的 C:\\Users\\123\\.cache 拷贝到新电脑的对应目录，或首次启动时自动联网下载。")

def main():
    print("=" * 60)
    print("       Antigravity 会议助手新电脑一键诊断与修复工具       ")
    print("=" * 60)
    print(f"当前系统用户名: {CURRENT_USER}")
    print(f"用户主目录: {USER_PROFILE}")
    print(f"桌面T1路径: {T1_DESKTOP}")

    fix_antigravity_projects()
    fix_antigravity_config()
    create_compatibility_junction()
    check_python_dependencies()

    print("\n" + "=" * 60)
    print("【修复完成】")
    print("1. 请彻底关闭并重新启动 Antigravity 客户端；")
    print("2. 重新打开对话，点击对话框下方的 [Retry] 或发送任意文字，报错将彻底消失！")
    print("3. 双击桌面 T1\\启动会议助手.bat 即可正常使用会议录制与转写。")
    print("=" * 60)

if __name__ == "__main__":
    main()
