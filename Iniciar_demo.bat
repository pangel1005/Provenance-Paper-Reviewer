@echo off
setlocal EnableExtensions
title Provenance
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto run

echo.
echo  Primera vez: preparando Provenance. Tarda unos minutos, solo esta vez.
echo.
call :findpy
if not defined PY call :installpy
if not defined PY call :findpy
if not defined PY (
  echo.
  echo  No se pudo instalar Python automaticamente.
  echo  Instala Python 3.12 desde https://www.python.org/downloads/
  echo  marcando la casilla "Add python.exe to PATH", y vuelve a hacer doble clic aqui.
  pause
  exit /b 1
)
echo  Python: %PY%
echo  Instalando las librerias de Provenance...
%PY% -m venv .venv
if not exist ".venv\Scripts\python.exe" (
  echo  No se pudo crear el entorno de Python.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install --upgrade pip --disable-pip-version-check
".venv\Scripts\python.exe" -m pip install -r requirements.txt --disable-pip-version-check
if errorlevel 1 (
  echo.
  echo  La instalacion de librerias fallo. Revisa tu conexion a internet y vuelve a hacer doble clic aqui.
  rmdir /s /q .venv
  pause
  exit /b 1
)
echo.
echo  Listo. Provenance quedo instalado.

:run
echo.
echo  Abriendo Provenance en el navegador: http://127.0.0.1:8770
echo  Para detenerlo, cierra esta ventana.
echo.
".venv\Scripts\python.exe" demo.py %*
if errorlevel 1 pause
exit /b

:findpy
set "PY="
for %%v in (3.12 3.13 3.11 3.14) do if not defined PY (
  py -%%v -c "import sys" >nul 2>&1 && set "PY=py -%%v"
)
for %%v in (312 313 311 314) do if not defined PY (
  if exist "%LOCALAPPDATA%\Programs\Python\Python%%v\python.exe" set "PY="%LOCALAPPDATA%\Programs\Python\Python%%v\python.exe""
)
for %%v in (312 313 311 314) do if not defined PY (
  if exist "%ProgramFiles%\Python%%v\python.exe" set "PY="%ProgramFiles%\Python%%v\python.exe""
)
if not defined PY (
  python -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 14) else 1)" >nul 2>&1 && set "PY=python"
)
exit /b

:installpy
echo  Esta computadora no tiene Python 3.11 a 3.14.
echo  Instalando Python 3.12 automaticamente (una sola vez)...
echo.
where winget >nul 2>&1
if not errorlevel 1 (
  winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements --disable-interactivity
  call :findpy
  if defined PY exit /b
)
set "ARCH=amd64"
if /i "%PROCESSOR_ARCHITECTURE%"=="ARM64" set "ARCH=arm64"
set "PYURL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-%ARCH%.exe"
set "PYSETUP=%TEMP%\python-3.12.10-%ARCH%.exe"
echo  Descargando Python 3.12 desde python.org...
curl.exe -L --fail -o "%PYSETUP%" "%PYURL%"
if not exist "%PYSETUP%" powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -UseBasicParsing -Uri '%PYURL%' -OutFile '%PYSETUP%'"
if not exist "%PYSETUP%" exit /b
echo  Instalando Python 3.12...
"%PYSETUP%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_launcher=0
del "%PYSETUP%" >nul 2>&1
exit /b
