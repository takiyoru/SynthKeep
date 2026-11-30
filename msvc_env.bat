@echo off
rem ---------------------------------------------------------------
rem  Manually build MSVC + Windows SDK environment.
rem  Needed because reg.exe is blocked in this sandbox, which makes
rem  vcvars64.bat leave WindowsSDKVersion / INCLUDE incomplete.
rem  Usage: msvc_env.bat <command ...>
rem ---------------------------------------------------------------
setlocal
set "VSDIR=C:\Program Files\Microsoft Visual Studio\2022\BuildTools"
set "MSVCVER=14.44.35207"
set "SDKVER=10.0.26100.0"
set "SDKDIR=C:\Program Files (x86)\Windows Kits\10"
set "VCTOOLS=%VSDIR%\VC\Tools\MSVC\%MSVCVER%"

set "PATH=%VCTOOLS%\bin\Hostx64\x64;%SDKDIR%\bin\%SDKVER%\x64;%PATH%"
set "INCLUDE=%VCTOOLS%\include;%VCTOOLS%\atlmfc\include;%SDKDIR%\Include\%SDKVER%\ucrt;%SDKDIR%\Include\%SDKVER%\shared;%SDKDIR%\Include\%SDKVER%\um;%SDKDIR%\Include\%SDKVER%\winrt"
set "LIB=%VCTOOLS%\lib\x64;%SDKDIR%\Lib\%SDKVER%\ucrt\x64;%SDKDIR%\Lib\%SDKVER%\um\x64"

set "WindowsSDKVersion=%SDKVER%\"
set "WindowsSdkDir=%SDKDIR%\"
set "WindowsSDKLibVersion=%SDKVER%\"
set "UniversalCRTSdkDir=%SDKDIR%\"
set "UCRTVersion=%SDKVER%"
set "VCToolsInstallDir=%VCTOOLS%\"
set "VCINSTALLDIR=%VSDIR%\VC\"
set "VSINSTALLDIR=%VSDIR%\"
set "VSCMD_ARG_HOST_ARCH=x64"
set "VSCMD_ARG_TGT_ARCH=x64"
set "Platform=x64"
set "VisualStudioVersion=17.14.37309.6"
set "VSCMD_VER=17.14.0"

%*
endlocal
