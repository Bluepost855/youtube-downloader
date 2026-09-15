@echo off
set "APP_DIR=%~dp0"
set "PYTHON_EXE=%APP_DIR%.venv\python.exe"

if not exist "%PYTHON_EXE%" (
    set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
)

if not exist "%PYTHON_EXE%" (
    echo No se encontro el entorno de Python de StreamGrab.
    echo Abre el proyecto preparado en VS Code o reinstala sus dependencias.
    pause
    exit /b 1
)

"%PYTHON_EXE%" "%APP_DIR%streamgrab.py" %*
if errorlevel 1 pause
