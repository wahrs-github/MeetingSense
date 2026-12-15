# -*- coding: utf-8 -*-
"""
Verification script: renders screenshots of all updated components to verify Art Direction fixes.
"""
import sys
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
os.chdir(str(BASE_DIR))

# Use offscreen platform for headless rendering
# os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont

app = QApplication.instance() or QApplication(sys.argv)
app.setFont(QFont("Microsoft YaHei UI", 9))

output_dir = BASE_DIR.parent / "测试素材与截图归档"
output_dir.mkdir(parents=True, exist_ok=True)

# 1. Floating ball idle state
from meeting_copilot.ui.floating_ball import DesktopFloatingBall
fb = DesktopFloatingBall()
fb.set_state("idle")
fb.resize(56, 56)
fb.show()
pix_idle = fb.grab()
pix_idle.save(str(output_dir / "verif_floating_ball_idle.png"))
print("[1] Saved verif_floating_ball_idle.png")

# 2. Floating ball recording state (close-up)
fb.set_state("recording")
fb.elapsed_sec = 17
fb.current_volume = 0.45
fb.resize(226, 46)
fb.update()
pix_rec = fb.grab()
pix_rec.save(str(output_dir / "verif_floating_ball_rec.png"))
print("[2] Saved verif_floating_ball_rec.png")

# 3. Start Recording Dialog
from meeting_copilot.ui.start_dialog import StartRecordingDialog
sd = StartRecordingDialog(settings_only=False)
sd.show()
pix_sd = sd.grab()
pix_sd.save(str(output_dir / "verif_start_dialog.png"))
print("[3] Saved verif_start_dialog.png")

# 4. History Dialog with empty meeting selected
from meeting_copilot.ui.history_dialog import HistoryDialog
hd = HistoryDialog()
hd.show()
# Select first item (or empty meeting if present)
if hd.list_widget.count() > 0:
    for idx in range(hd.list_widget.count()):
        it = hd.list_widget.item(idx)
        if it and it.data(Qt.ItemDataRole.UserRole):
            hd.list_widget.setCurrentItem(it)
            break
hd.update()
pix_hd = hd.grab()
pix_hd.save(str(output_dir / "verif_history_dialog.png"))
print("[4] Saved verif_history_dialog.png")

# 5. Camera PiP Window (connecting state)
from meeting_copilot.ui.camera_pip import CameraPiPWindow
cam = CameraPiPWindow()
cam.show()
pix_cam = cam.grab()
pix_cam.save(str(output_dir / "verif_camera_pip.png"))
print("[5] Saved verif_camera_pip.png")

print("All verification shots generated!")
