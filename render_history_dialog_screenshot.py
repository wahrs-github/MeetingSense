import sys, os
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from PySide6.QtGui import QPixmap

os.environ["QT_QPA_PLATFORM"] = "windows"
app = QApplication.instance() or QApplication(sys.argv)

from meeting_copilot.ui.history_dialog import HistoryDialog

dlg = HistoryDialog(focus_session_id="meeting_20261119_103925")
dlg.resize(1140, 750)
dlg.show()

def step1_capture_1140():
    pm = dlg.grab()
    out1 = r'C:\Users\PTL326\.gemini\antigravity\brain\25ebcef5-6fdf-4803-93fd-1c5f5e963b76\history_dialog_inspect_1140.png'
    pm.save(out1, 'PNG')
    print('Saved screenshot 1 (1140):', out1)
    
    # Step 2: Resize to compact 960x700
    dlg.resize(960, 700)
    QTimer.singleShot(400, step2_capture_960)

def step2_capture_960():
    pm = dlg.grab()
    out2 = r'C:\Users\PTL326\.gemini\antigravity\brain\25ebcef5-6fdf-4803-93fd-1c5f5e963b76\history_dialog_inspect_960.png'
    pm.save(out2, 'PNG')
    print('Saved screenshot 2 (960):', out2)
    
    # Step 3: Trigger floating toast
    dlg._show_toast("已从列表中移除")
    QTimer.singleShot(300, step3_capture_toast)

def step3_capture_toast():
    pm = dlg.grab()
    out3 = r'C:\Users\PTL326\.gemini\antigravity\brain\25ebcef5-6fdf-4803-93fd-1c5f5e963b76\history_dialog_inspect_toast.png'
    pm.save(out3, 'PNG')
    print('Saved screenshot 3 (toast):', out3)
    dlg.close()
    app.quit()

QTimer.singleShot(800, step1_capture_1140)
app.exec()
print("All capture steps completed successfully!")
