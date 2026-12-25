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

".venv\Scripts\python.exe" -c "import streamlit" >nul 2>&1
if errorlevel 1 (
    echo As bibliotecas nao estao instaladas corretamente.
    echo Execute instalar.bat novamente.
    echo.
    pause
    exit /b 1
)

echo Iniciando o Monitor de E-mails...
echo O painel sera aberto no navegador em http://127.0.0.1:8501
echo Para encerrar, feche esta janela.
echo.
".venv\Scripts\python.exe" -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --browser.gatherUsageStats false

if errorlevel 1 (
    echo.
    echo O monitor foi encerrado com um erro. Anote a mensagem exibida acima.
    pause
)
