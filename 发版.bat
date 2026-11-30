@echo off
chcp 936 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=gbk
set PYTHONIOENCODING=gbk
echo ============================================================
echo   SynthKeep 发版脚本
echo   v5.0.0 起：发布包一律用 PyInstaller 编译（不编译成机器码）
echo   原因见 构建说明.md「禁止用 Nuitka 发版」一节
echo ============================================================
echo.

echo [1/4] 编译主程序（onedir）...
if exist dist_release rmdir /s /q dist_release
python -m PyInstaller --noconfirm --distpath dist_release --workpath build_rel build_onedir.spec
if errorlevel 1 goto FAIL

echo [2/4] 编译环境检测工具（单文件）...
if exist diag_pyi rmdir /s /q diag_pyi
python -m PyInstaller --noconfirm --onefile --console --name SynthKeepCheck --icon "%CD%\icon.ico" --distpath diag_pyi --workpath build_diag diag.py
if errorlevel 1 goto FAIL

echo [3/4] 指令集自检（仅提示，PyInstaller 产物本身安全）...
python check_isa.py "dist_release\SynthKeep\SynthKeep.exe"

echo [4/4] 组装发布目录并压缩...
python make_release.py
if errorlevel 1 goto FAIL

echo.
echo [OK] 发版完成：release_out\SynthKeep  +  上层目录的 zip
pause
exit /b 0

:FAIL
echo.
echo [FAIL] 发版失败，请检查上方日志
pause
exit /b 1
