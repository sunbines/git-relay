# -*- mode: python ; coding: utf-8 -*-
import importlib.util
from pathlib import Path
from runpy import run_path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"

hiddenimports = ["git_relay_gui", "git_relay_gui_common",
                 "git_relay_gui_options", "git_relay_i18n", "git_relay_theme",
                 "git_relay", "relay_secret"]
metadata_data = run_path(str(ROOT / "packaging" / "build_metadata.py"))["metadata_data"]
datas = [metadata_data(ROOT, Path(workpath))]

# 图标：一份嵌进 exe 资源（资源管理器/任务栏），一份作为数据文件随包携带，
# 供 Tk 在运行时设置窗口标题栏图标。
ICON = ROOT / "packaging" / "git-relay.ico"
datas += [(str(ICON), ".")]

# paramiko 是运行时按需导入的，PyInstaller 静态分析发现不了，需要显式收集。
if importlib.util.find_spec("paramiko") is not None:
    hiddenimports += collect_submodules("paramiko")
    datas += collect_data_files("paramiko")

a = Analysis(
    [str(SRC / "git_relay_gui_launcher.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="git-relay",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    icon=str(ICON),
)
