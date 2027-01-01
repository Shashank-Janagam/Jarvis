@echo off
cd /d "%~dp0"
setlocal
set "JARVIS_PYTHON=%LOCALAPPDATA%\Python\bin\pythonw.exe"
"%LOCALAPPDATA%\Python\bin\python.exe" -c "import PIL" >nul 2>&1
if errorlevel 1 for %%I in (pythonw.exe) do if not "%%~$PATH:I"=="" set "JARVIS_PYTHON=%%~$PATH:I"
start "" "%JARVIS_PYTHON%" "%~dp0Jarvis.pyw"
