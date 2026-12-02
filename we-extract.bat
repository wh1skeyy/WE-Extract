@echo off
rem WE-Extract command line wrapper (see scripts\we_cli.py).
setlocal
python "%~dp0scripts\we_cli.py" %*
exit /b %errorlevel%
