@echo off
chcp 936 >nul
cd /d "%~dp0"
echo ============================================================
echo   已切换到 MSVC 编译（build_msvc.bat）
echo ============================================================
echo.
echo   旧的 zig 路径会按本机 CPU 生成 AVX-512 指令，在不支持
echo   AVX-512 的 CPU 上会以 0xC000001D 崩溃，已停用。
echo.
call "%~dp0build_msvc.bat"
exit /b %ERRORLEVEL%
