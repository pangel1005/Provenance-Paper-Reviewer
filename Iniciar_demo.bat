@echo off
rem Provenance en Windows: doble clic. La primera vez instala todo (unos minutos); despues abre la pagina.
rem Opciones extra se pasan al lanzador, por ejemplo:  Iniciar_demo.bat --key-file "C:\ruta\clave.txt"
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto run
echo.
echo  Primera vez: instalando Provenance. Tarda unos minutos, solo esta vez.
echo.
py -3.12 -m venv .venv 2>/dev/null || py -3 -m venv .venv 2>/dev/null || python -m venv .venv
if not exist ".venv\Scripts\python.exe" (
  echo  No se encontro Python. Instala Python 3.12 desde https://www.python.org/downloads/
  echo  y marca la casilla "Add python.exe to PATH". Luego vuelve a hacer doble clic aqui.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo  La instalacion fallo. Revisa el mensaje de arriba; Provenance necesita Python 3.11 a 3.14.
  rmdir /s /q .venv
  pause
  exit /b 1
)
:run
echo  Abriendo Provenance en el navegador: http://127.0.0.1:8770  (cierra esta ventana para detenerlo)
".venv\Scripts\python.exe" launcher.py %*
if errorlevel 1 pause
