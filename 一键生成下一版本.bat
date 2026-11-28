@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYEXE=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"

set "LATEST_DIR="
for /d %%D in (*【当前最新】) do set "LATEST_DIR=%%D"
if "%LATEST_DIR%"=="" (
    echo 未找到标记为【当前最新】的版本文件夹！
    pause
    exit /b 1
)

echo 当前最新版本目录: %LATEST_DIR%
set /p VTITLE="请输入新版本简短名称 (直接回车默认: 功能优化版): "
if "%VTITLE%"=="" set "VTITLE=功能优化版"
set /p VNOTE="请输入本次修改摘要 (直接回车默认: 常规体验优化与问题修复): "
if "%VNOTE%"=="" set "VNOTE=常规体验优化与问题修复"

"%PYEXE%" "%LATEST_DIR%\03_核心程序源码\scripts\build_release.py" --bump patch --title "%VTITLE%" --note "%VNOTE%" --also-copy-desktop
echo.
pause
