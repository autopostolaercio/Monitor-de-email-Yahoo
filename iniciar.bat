@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Monitor de E-mails - Contabilidade

if not exist ".venv\Scripts\python.exe" (
    echo O ambiente ainda nao foi instalado.
    echo Execute instalar.bat primeiro.
    echo.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -c "from importlib.util import find_spec; raise SystemExit(find_spec('streamlit') is None)" >nul 2>&1
if errorlevel 1 (
    echo As bibliotecas nao estao instaladas corretamente.
    echo Execute instalar.bat novamente.
    echo.
    pause
    exit /b 1
)

echo Abrindo o painel local em http://127.0.0.1:8501 ...
".venv\Scripts\python.exe" -m core.background panel
if errorlevel 1 (
    echo Falha ao abrir o painel local. Confira a instalacao e a porta 8501.
    pause
    exit /b 1
)
exit /b 0
