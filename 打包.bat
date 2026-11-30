@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   SynthKeep 打包脚本（源码目录）
echo   onedir 版：启动快（免解压），成品输出到上一层「SynthKeep」目录
echo   编译中间产物放在本目录 build（可随时删除）
echo ============================================
echo.
if exist dist_onedir rmdir /s /q dist_onedir
python -m PyInstaller --noconfirm --distpath dist_onedir --workpath build build_onedir.spec
if errorlevel 1 goto FAIL

echo.
echo [1/3] 准备输出目录...
if not exist "..\SynthKeep" mkdir "..\SynthKeep"
if exist "..\SynthKeep\SynthKeep.exe" (
  copy /y "..\SynthKeep\SynthKeep.exe" "..\SynthKeep\SynthKeep.exe.bak" >nul
  del /q "..\SynthKeep\SynthKeep.exe"
)
echo [2/3] 复制新 exe 与依赖目录（数据目录 SynthKeep_Data 绝不覆盖）...
copy /y "dist_onedir\SynthKeep\SynthKeep.exe" "..\SynthKeep\SynthKeep.exe" >nul
if exist "..\SynthKeep\_internal" rmdir /s /q "..\SynthKeep\_internal"
xcopy /e /i /q /y "dist_onedir\SynthKeep\_internal" "..\SynthKeep\_internal" >nul
echo [3/3] 清理临时产物...
rmdir /s /q dist_onedir

echo.
if exist "..\SynthKeep\SynthKeep.exe" (
  echo [OK] 打包完成：..\SynthKeep\SynthKeep.exe + _internal\
) else (
  goto FAIL
)
pause
exit /b 0

:FAIL
echo [FAIL] 打包失败，请检查上方日志
pause
exit /b 1
