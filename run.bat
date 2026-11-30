@echo off
chcp 65001 >nul
title Wallpaper Engine Video Extractor
cd /d "%~dp0"
echo Starting Wallpaper Engine Video Extractor...
python "%~dp0scripts\we_extract.py" %*
if errorlevel 1 (
    echo.
    echo Python was not found or the server failed to start.
    echo Install Python 3 from https://www.python.org/downloads/ (check "Add Python to PATH").
    pause
)
