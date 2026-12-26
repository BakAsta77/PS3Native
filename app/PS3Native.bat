@echo off
cd /d %~dp0
where python >nul 2>nul && python ps3native_app.py %* || py ps3native_app.py %*
pause
