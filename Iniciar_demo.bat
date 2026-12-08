@echo off
rem Opens the demo launcher in the browser (Windows). Extra options are passed on, e.g.
rem   Iniciar_demo.bat --key-file "C:\path\to\key.txt"
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" launcher.py %*
) else (
  python launcher.py %*
)
if errorlevel 1 pause
