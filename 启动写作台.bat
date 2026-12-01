@echo off
chcp 65001 >nul
rem 文墨 · 公文写作台（Windows 双击启动）
cd /d "%~dp0"

where python >nul 2>nul
if %errorlevel%==0 (
    python run.py
    goto end
)

where py >nul 2>nul
if %errorlevel%==0 (
    py run.py
    goto end
)

echo 没找到 Python。先装一个：https://www.python.org/downloads/
echo 安装时记得勾选 "Add Python to PATH"。
pause

:end
if errorlevel 1 pause
