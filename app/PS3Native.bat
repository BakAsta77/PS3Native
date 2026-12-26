@echo off
cd /d %~dp0
where pythonw >nul 2>nul && start "" pythonw ps3native_app.py %* && exit
where pyw >nul 2>nul && start "" pyw ps3native_app.py %* && exit
start "" python ps3native_app.py %*
