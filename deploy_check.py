# -*- coding: utf-8 -*-
"""
MeetingSense 便携版一键部署自检与桌面快捷方式创建脚本。
适用于迁移到新设备（如 Intel Nova Lake 64GB 平台）时的首次初始化。
"""
import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _ok(msg: str) -> None:
    print(f"  [OK]   {msg}")


def _warn(msg: str) -> None:
    print(f"  [WARN] {msg}")


def _fail(msg: str) -> None:
    print(f"  [FAIL] {msg}")


def clean_ov_cache() -> None:
    print("\n[1/5] 清理旧机 OpenVINO NPU 编译缓存...")
    candidates = [
        ROOT / "meeting_copilot" / "models" / "ov_cache",
    ]
    try:
        from meeting_copilot.config import OV_CACHE_DIR
        if OV_CACHE_DIR not in candidates:
            candidates.append(OV_CACHE_DIR)
    except Exception:
        pass
    cleaned = 0
    for d in candidates:
        if d.exists():
            try:
                shutil.rmtree(d, ignore_errors=True)
                d.mkdir(parents=True, exist_ok=True)
                cleaned += 1
            except Exception as e:
                _warn(f"无法清理 {d}: {e}")
    _ok(f"已重置 {cleaned} 处 NPU 缓存目录（首次启动将按本机 NPU 架构自动编译）")


def check_python_and_deps() -> bool:
    print("\n[2/5] 检查 Python 运行时与核心依赖...")
    _ok(f"Python: {sys.version.split()[0]} ({sys.executable})")
    _ok(f"OS/CPU: {platform.platform()} | {platform.processor() or 'x86_64'}")
    required = [
        ("PySide6", "PySide6"),
        ("numpy", "numpy"),
        ("cv2", "opencv-python"),
        ("sherpa_onnx", "sherpa-onnx"),
        ("openvino", "openvino"),
        ("rapidocr_onnxruntime", "rapidocr-onnxruntime"),
        ("pyaudiowpatch", "pyaudiowpatch"),
        ("docx", "python-docx"),
    ]
    all_ok = True
    for mod, pkg in required:
        try:
            __import__(mod)
            _ok(f"import {mod}")
        except Exception as e:
            _fail(f"缺失依赖 {pkg} ({mod}): {e}")
            all_ok = False
    return all_ok


def check_accelerators() -> None:
    print("\n[3/5] 检查异构算力（NPU / Vulkan GPU / CPU）...")
    try:
        import openvino as ov
        devs = list(ov.Core().available_devices)
        if "NPU" in devs:
            _ok(f"OpenVINO 检测到 Intel AI Boost NPU（可用设备: {devs}）")
        else:
            _warn(f"OpenVINO 未检测到 NPU（可用设备: {devs}），视觉模型将自动静默降级至 CPU 运行")
    except Exception as e:
        _warn(f"OpenVINO 设备枚举异常（将自动降级 CPU）: {e}")

    try:
        from meeting_copilot.agent_bridge.antigravity_bridge import _find_llama_server_and_model
        exe, model = _find_llama_server_and_model()
        if exe and exe.exists():
            _ok(f"llama-server.exe 就绪: {exe.name}")
        else:
            _fail("未找到 llama-server.exe（请检查 meeting_copilot/models/llm/bin/）")
        if model and model.exists():
            size_gb = model.stat().st_size / (1024 ** 3)
            _ok(f"本地大模型就绪: {model.name} (首片 {size_gb:.2f} GB)")
        else:
            _warn("未在 meeting_copilot/models/llm/ 中检测到 .gguf 大模型文件（请拷入 Qwen4-35B 或其他 GGUF 模型）")
    except Exception as e:
        _warn(f"本地大模型检查异常: {e}")

    try:
        from meeting_copilot.agent_bridge.local_translator import find_translator_binary_and_model
        _, tr_model = find_translator_binary_and_model()
        if tr_model and tr_model.exists():
            tr_gb = tr_model.stat().st_size / (1024 ** 3)
            _ok(f"离线 CPU 实时翻译小模型就绪: {tr_model.name} ({tr_gb:.2f} GB，端口 18081)")
        else:
            _warn("未检测到 models/translator/*.gguf 翻译小模型（离线实时翻译将回退使用主大模型）")
    except Exception as e:
        _warn(f"翻译小模型检查异常: {e}")

    try:
        ailyn_dir = Path.home() / ".ailyn" / "agent"
        if ailyn_dir.exists():
            _ok("检测到本机已安装亿灵 (Ailyn)：如需语音/文字对接，可运行 integrations\\ailyn_skill\\install_to_ailyn.ps1")
        else:
            _ok("独立运行模式：未检测到亿灵，MeetingSense 将自动使用内置本地大模型与翻译引擎")
    except Exception:
        pass


def check_models_and_devices() -> None:
    print("\n[4/5] 检查语音/视觉模型与音视频外设...")
    from meeting_copilot.core.recorder import get_ffmpeg_path
    ff = get_ffmpeg_path()
    if ff and Path(ff).exists():
        _ok(f"ffmpeg.exe 就绪: {ff}")
    else:
        _warn("未找到内置 ffmpeg.exe")

    models_dir = ROOT / "meeting_copilot" / "models"
    for rel, label in [
        ("sensevoice/model.int8.onnx", "SenseVoice 双语语音模型"),
        ("silero_vad.onnx", "Silero VAD 端点检测"),
        ("campplus_zh.onnx", "3D-Speaker CAM++ 声纹模型"),
        ("face_detection_yunet.onnx", "YuNet 人脸检测"),
        ("face_recognition_sface.onnx", "SFace 人脸识别"),
    ]:
        p = models_dir / rel
        if p.exists():
            _ok(f"{label}: {rel}")
        else:
            _fail(f"缺失模型文件: {rel}")

    for wdir in ("faster-whisper-medium", "faster-whisper-small"):
        if (models_dir / wdir / "model.bin").exists():
            _ok(f"离线英文精修模型就绪: {wdir}")

    try:
        import pyaudiowpatch as pyaudio
        pa = pyaudio.PyAudio()
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_spk = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
            _ok(f"WASAPI 默认播放设备: {default_spk.get('name')} ({int(default_spk.get('defaultSampleRate', 0))} Hz)")
        finally:
            pa.terminate()
    except Exception as e:
        _warn(f"WASAPI 系统内录设备检测提示: {e}")


def create_desktop_shortcut() -> None:
    print("\n[5/5] 生成桌面快捷方式...")
    target_vbs = ROOT / "启动_MeetingSense.vbs"
    ico_path = ROOT / "meeting_copilot" / "ui" / "MeetingSense.ico"
    if not ico_path.exists():
        try:
            from PySide6.QtGui import QGuiApplication
            from meeting_copilot.ui.brand_icon import make_app_icon
            _app = QGuiApplication.instance() or QGuiApplication([])
            pm = make_app_icon(256)
            ico_path.parent.mkdir(parents=True, exist_ok=True)
            pm.save(str(ico_path), "ICO")
        except Exception:
            pass

    ps_cmd = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$desk = [Environment]::GetFolderPath('Desktop'); "
        "$lnk = $ws.CreateShortcut((Join-Path $desk 'MeetingSense.lnk')); "
        f"$lnk.TargetPath = '{str(target_vbs)}'; "
        f"$lnk.WorkingDirectory = '{str(ROOT)}'; "
        "$lnk.Description = 'MeetingSense Local AI Meeting Copilot'; "
    )
    if ico_path.exists():
        ps_cmd += f"$lnk.IconLocation = '{str(ico_path)},0'; "
    ps_cmd += "$lnk.Save()"
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        _ok("桌面快捷方式 MeetingSense.lnk 已创建")
    else:
        _warn(f"创建桌面快捷方式失败: {res.stderr.strip()}")


def main() -> int:
    parser = argparse.ArgumentParser(description="MeetingSense Portable Preflight & Deploy")
    parser.add_argument("--clean-cache", action="store_true", help="Clear stale OpenVINO ov_cache before launch")
    parser.add_argument("--create-shortcut", action="store_true", help="Create Desktop shortcut MeetingSense.lnk")
    args = parser.parse_args()

    print("=" * 56)
    print("  MeetingSense v1.6.5 Portable 环境自检与一键部署")
    print("=" * 56)
    if args.clean_cache:
        clean_ov_cache()
    deps_ok = check_python_and_deps()
    check_accelerators()
    check_models_and_devices()
    if args.create_shortcut:
        create_desktop_shortcut()

    print("\n" + "=" * 56)
    if deps_ok:
        print("  自检完成！现在可以直接双击桌面 MeetingSense 图标启动。")
        return 0
    print("  存在缺失依赖，请参考《部署与迁移SOP.md》补齐后重试。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
