@echo off
rem User-level scheduled task wrapper for automatic signed sync with Wimblton.
setlocal
set "PYTHONW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not exist "%PYTHONW%" set "PYTHONW=pythonw.exe"
"%PYTHONW%" "%~dp0wimblton_sync.py" --once
exit /b %ERRORLEVEL%
