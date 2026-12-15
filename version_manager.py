# -*- coding: utf-8 -*-
"""
MeetingSense 轻量版本管理（无需 git）

用法（在项目根目录）:
    python version_manager.py snapshot v1.0-pre-redesign "改版前稳定版"   # 打快照
    python version_manager.py list                                      # 列出所有版本
    python version_manager.py diff v1.0-pre-redesign                    # 对比快照与当前源码
    python version_manager.py restore v1.0-pre-redesign                 # 回滚（回滚前自动先备份当前状态）

快照内容: start_copilot.py / requirements.txt / DESIGN.md / *.bat / meeting_copilot 下全部 .py
          （排除 models、data、recordings、__pycache__ —— 体积大且非源码）
快照位置: versions/<名称>.zip，清单写入 versions/MANIFEST.json 与 versions/CHANGELOG.md
"""

import hashlib
import json
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSIONS_DIR = ROOT / "versions"
MANIFEST = VERSIONS_DIR / "MANIFEST.json"
CHANGELOG = VERSIONS_DIR / "CHANGELOG.md"

TOP_LEVEL_FILES = ("start_copilot.py", "requirements.txt", "DESIGN.md", "version_manager.py")
EXCLUDE_DIRS = {"models", "data", "recordings", "__pycache__", "versions", ".git"}


def _iter_source_files():
    for name in TOP_LEVEL_FILES:
        p = ROOT / name
        if p.exists():
            yield p
    for p in ROOT.glob("*.bat"):
        yield p
    rules = ROOT / ".gemini" / "rules"
    if rules.exists():
        yield from (p for p in rules.rglob("*") if p.is_file())
    pkg = ROOT / "meeting_copilot"
    for p in pkg.rglob("*.py"):
        if EXCLUDE_DIRS.intersection(p.relative_to(ROOT).parts):
            continue
        yield p


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def _load_manifest():
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    return []


def _save_manifest(items):
    VERSIONS_DIR.mkdir(exist_ok=True)
    MANIFEST.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def snapshot(name: str, note: str = "") -> Path:
    VERSIONS_DIR.mkdir(exist_ok=True)
    zip_path = VERSIONS_DIR / f"{name}.zip"
    if zip_path.exists():
        raise SystemExit(f"版本 {name} 已存在，请换一个名字（快照不可覆盖）")
    files = sorted(set(_iter_source_files()))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            zf.write(p, p.relative_to(ROOT).as_posix())
    items = _load_manifest()
    items.append({
        "name": name,
        "note": note,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "files": len(files),
        "size_kb": round(zip_path.stat().st_size / 1024, 1),
    })
    _save_manifest(items)
    with CHANGELOG.open("a", encoding="utf-8") as fp:
        fp.write(f"- **{name}** ({time.strftime('%Y-%m-%d %H:%M')}): {note}（{len(files)} 个文件）\n")
    print(f"[OK] 快照 {name}: {len(files)} 个文件 -> {zip_path}")
    return zip_path


def list_versions():
    items = _load_manifest()
    if not items:
        print("暂无版本快照")
        return
    for it in items:
        print(f"{it['name']:<32} {it['time']}  {it['files']} 文件  {it['size_kb']}KB  {it['note']}")


def diff(name: str):
    zip_path = VERSIONS_DIR / f"{name}.zip"
    if not zip_path.exists():
        raise SystemExit(f"找不到版本 {name}")
    with zipfile.ZipFile(zip_path) as zf:
        snap = {i.filename: hashlib.sha256(zf.read(i.filename)).hexdigest()[:16] for i in zf.infolist()}
    cur = {p.relative_to(ROOT).as_posix(): _sha(p) for p in _iter_source_files()}
    changed = sorted(k for k in snap if k in cur and snap[k] != cur[k])
    added = sorted(k for k in cur if k not in snap)
    removed = sorted(k for k in snap if k not in cur)
    print(f"相对 {name}: 修改 {len(changed)} / 新增 {len(added)} / 删除 {len(removed)}")
    for tag, lst in (("M", changed), ("A", added), ("D", removed)):
        for k in lst:
            print(f"  {tag} {k}")


def restore(name: str):
    zip_path = VERSIONS_DIR / f"{name}.zip"
    if not zip_path.exists():
        raise SystemExit(f"找不到版本 {name}")
    backup_name = f"auto-before-restore-{time.strftime('%Y%m%d-%H%M%S')}"
    snapshot(backup_name, f"回滚到 {name} 之前的自动备份")
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            dest = ROOT / info.filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(info.filename))
    print(f"[OK] 已回滚到 {name}（原状态已备份为 {backup_name}）。"
          "注意：回滚后新增文件不会被删除，如需清理请参考 diff 输出。")


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return
    cmd = argv[1]
    if cmd == "snapshot" and len(argv) >= 3:
        snapshot(argv[2], argv[3] if len(argv) > 3 else "")
    elif cmd == "list":
        list_versions()
    elif cmd == "diff" and len(argv) >= 3:
        diff(argv[2])
    elif cmd == "restore" and len(argv) >= 3:
        restore(argv[2])
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
