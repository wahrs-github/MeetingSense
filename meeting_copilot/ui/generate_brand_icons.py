# -*- coding: utf-8 -*-
"""重新生成全部图标资源： python -m meeting_copilot.ui.generate_brand_icons"""
import sys
from pathlib import Path

from PIL import Image
from PySide6.QtWidgets import QApplication

from meeting_copilot.ui.brand_icon import (
    render_master_orb_icon,
    render_master_squircle_icon,
    render_tray_icon,
)

OUT = Path(__file__).resolve().parent / "resources"


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    OUT.mkdir(parents=True, exist_ok=True)

    render_master_squircle_icon(256).save(str(OUT / "app_icon.png"))
    render_master_squircle_icon(512).save(str(OUT / "app_icon_512.png"))
    render_tray_icon(64).save(str(OUT / "tray_icon.png"))
    render_master_orb_icon(224, hover=False).save(str(OUT / "floating_orb_idle.png"))
    render_master_orb_icon(224, hover=True).save(str(OUT / "floating_orb_hover.png"))

    sizes = [16, 24, 32, 48, 64, 128, 256]
    big = OUT / "_ico_src.png"
    render_master_squircle_icon(256).save(str(big))
    with Image.open(big) as im:
        im.save(str(OUT / "app_icon.ico"), format="ICO", sizes=[(s, s) for s in sizes])
    big.unlink(missing_ok=True)
    print("Generated all icons successfully.")


if __name__ == "__main__":
    main()
