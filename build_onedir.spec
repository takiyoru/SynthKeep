# -*- mode: python ; coding: utf-8 -*-
"""SynthKeep onedir 构建配置（v5.0.0 重建）。

onefile 每次启动都要把 20MB+ 解压到临时目录，启动慢、白屏久；
onedir 让 exe 直接加载同目录的 _internal，免解压。
"""
from PyInstaller.utils.hooks import collect_all, collect_submodules

# pystray 在 Windows 用 win32 后端，需收集其平台子模块
pystray_datas, pystray_binaries, pystray_hidden = collect_all('pystray')
win32_hidden = (collect_submodules('win32gui') + collect_submodules('win32api')
                + collect_submodules('win32con'))

datas = [
    ('web', 'web'),
    ('data', 'data'),          # 内置型号分数库 hw_models.json
    ('icon.ico', '.'),
] + pystray_datas

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[] + pystray_binaries,
    datas=datas,
    hiddenimports=['webview.platforms.edgechromium', 'bottle',
                   'PIL.Image', 'PIL.ImageDraw', 'splash',
                   'gamepad_service', 'anime_mobile_catalog',
                   'dlsite', 'greenlet']
                  + pystray_hidden + win32_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'numpy', 'pandas', 'PyQt5', 'PySide2'],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='SynthKeep',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='icon.ico',
    version='version_info.txt',   # 版本资源（5.0.0.0），发布包需要显示版本
    uac_admin=True,   # 清单声明 requireAdministrator：自身提权，启动游戏无需再弹 UAC
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='SynthKeep',
)
