# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_submodules

# pystray 在 Windows 用 win32 后端，需收集其平台子模块
pystray_datas, pystray_binaries, pystray_hidden = collect_all('pystray')
win32_hidden = collect_submodules('win32gui') + collect_submodules('win32api') + collect_submodules('win32con')

datas = [
    ('web', 'web'),
    ('data', 'data'),          # v2.6.7 内置型号分数库 hw_models.json
    ('icon.ico', '.'),
] + pystray_datas

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[] + pystray_binaries,
    datas=datas,
    hiddenimports=['webview.platforms.edgechromium', 'bottle', 'PIL.Image', 'PIL.ImageDraw',
                   'gamepad_service', 'anime_mobile_catalog']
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
    a.binaries,
    a.datas,
    [],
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
    uac_admin=True,   # 清单声明 requireAdministrator：自身提权，启动游戏无需再弹 UAC
)
