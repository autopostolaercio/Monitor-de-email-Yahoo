@echo off
setlocal EnableExtensions
 title Monitor de E-mails - Instalacao
cd /d "%~dp0"

set "PY_CMD="
set "LOG_FILE=%~dp0instalacao.log"
>"%LOG_FILE%" echo Instalacao do Monitor de E-mails - %DATE% %TIME%

echo.
echo ======================================================
echo   INSTALADOR - MONITOR DE E-MAILS DA CONTABILIDADE
echo ======================================================
echo.
echo [1/4] Procurando Python 3.11, 3.12 ou 3.13...

where py >nul 2>&1
if not errorlevel 1 (
    for %%V in (3.13 3.12 3.11) do (
        py -%%V --version >nul 2>&1
        if not errorlevel 1 if not defined PY_CMD set "PY_CMD=py -%%V"
    )
)

if not defined PY_CMD (
    for %%C in (python python3) do (
        where %%C >nul 2>&1
        if not errorlevel 1 (
            %%C -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] < (3,14) else 1)" >nul 2>&1
            if not errorlevel 1 if not defined PY_CMD set "PY_CMD=%%C"
        )
    )
)

if not defined PY_CMD goto erro_python

echo     Encontrado: %PY_CMD%
%PY_CMD% --version

echo.
echo [2/4] Preparando ambiente virtual...
if not exist ".venv\Scripts\python.exe" (
    if exist ".venv" (
        echo     Removendo ambiente incompleto anterior...
        rmdir /s /q ".venv"
    )
    %PY_CMD% -m venv ".venv" >> "%LOG_FILE%" 2>&1
    if errorlevel 1 goto erro_venv
) else (
    echo     Ambiente virtual existente sera reutilizado.
)

".venv\Scripts\python.exe" -m ensurepip --upgrade >> "%LOG_FILE%" 2>&1
if errorlevel 1 goto erro_pip

echo.
echo [3/4] Instalando bibliotecas do projeto...
echo     Esta etapa depende da internet e pode levar alguns minutos.
echo     A saida do pip sera exibida abaixo.
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --retries 2 --timeout 30 --log "%LOG_FILE%" -r "%~dp0requirements.txt"
if errorlevel 1 goto erro_dependencias

echo.
echo [4/4] Conferindo instalacao...
".venv\Scripts\python.exe" -c "import streamlit, pandas, keyring, pypdf, defusedxml; print('Bibliotecas principais importadas com sucesso.')"
if errorlevel 1 goto erro_verificacao

echo.
echo ======================================================
echo   INSTALACAO CONCLUIDA COM SUCESSO!
echo ======================================================
echo.
echo Agora execute o arquivo iniciar.bat para abrir o monitor.
echo Log de instalacao: %LOG_FILE%
echo.
pause
exit /b 0

:erro_python
echo.
echo [ERRO] Nao encontrei Python 3.11, 3.12 ou 3.13.
echo Verifique se o Python foi instalado e tente abrir um novo Prompt de Comando.
echo Se necessario, reinstale marcando a opcao para adicionar Python ao PATH.
goto erro_final

:erro_venv
echo.
echo [ERRO] Nao foi possivel criar o ambiente virtual do projeto.
goto erro_final

:erro_pip
echo.
echo [ERRO] O pip nao ficou disponivel dentro do ambiente virtual.
goto erro_final

:erro_dependencias
echo.
echo [ERRO] Nao foi possivel instalar uma ou mais bibliotecas.
echo Verifique a internet, proxy ou bloqueio do antivírus/firewall.
goto erro_final

:erro_verificacao
echo.
echo [ERRO] A instalacao terminou, mas a verificacao das bibliotecas falhou.
goto erro_final

:erro_final
echo.
echo Consulte o arquivo de log abaixo para identificar o problema:
echo %LOG_FILE%
echo.
if exist "%LOG_FILE%" type "%LOG_FILE%"
echo.
pause
exit /b 1
