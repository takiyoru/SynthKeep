@echo off
rem ---------------------------------------------------------------
rem  Build SynthKeep with Nuitka + MSVC (baseline SSE2, no AVX-512).
rem  Produces nuitka_dist\main.dist\SynthKeep.exe
rem  Requires: msvc_env.bat next to this file, VS Build Tools installed.
rem ---------------------------------------------------------------
cd /d "%~dp0"
if exist nuitka_dist rmdir /s /q nuitka_dist

call "%~dp0msvc_env.bat" python -m nuitka main.py --mode=standalone --output-dir=nuitka_dist --output-filename=SynthKeep.exe --include-data-dir=web=web --include-data-dir=data=data --include-data-file=icon.ico=icon.ico --include-module=splash --windows-icon-from-ico=icon.ico --windows-console-mode=disable --windows-uac-admin --nofollow-import-to=numpy,PyQt5,PyQt6,PySide2,PySide6,matplotlib,pandas,scipy,tkinter --file-version=5.1.0.0 --product-version=5.1.0.0 "--file-description=SynthKeep local game library" --product-name=SynthKeep --company-name=Asahi "--copyright=Copyright 2026" --assume-yes-for-downloads

if errorlevel 1 (
  echo [FAIL] build failed
  exit /b 1
)

echo.
echo [OK] nuitka_dist\main.dist\SynthKeep.exe
echo.
echo --- 指令集自检（必须 zmm=0）---
python check_isa.py nuitka_dist\main.dist\SynthKeep.exe
