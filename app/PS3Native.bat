@echo off
rem Quote %~dp0 everywhere: install paths with spaces must work.
rem %* forwards arguments as given (batch cannot re-quote them).
cd /d "%~dp0" || exit /b 1
where pythonw >nul 2>nul && start "" pythonw "%~dp0ps3native_app.py" %* && exit /b 0
where pyw >nul 2>nul && start "" pyw "%~dp0ps3native_app.py" %* && exit /b 0
where python >nul 2>nul && start "" python "%~dp0ps3native_app.py" %* && exit /b 0
echo PS3Native needs Python 3.10+ from python.org - tick "Add python.exe to PATH", then retry.
pause
exit /b 1
