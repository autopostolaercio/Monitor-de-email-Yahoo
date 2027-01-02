@echo off
setlocal EnableExtensions
cd /d "%~dp0"
choice /C SN /N /M "Parar o segundo plano e remover o inicio automatico deste monitor? [S/N] "
if errorlevel 2 exit /b 0
if not errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m core.background stop
if errorlevel 1 (
    echo Falha ao solicitar a parada.
    pause
    exit /b 1
)
echo Parada solicitada. Uma consulta ja iniciada pode terminar.
powershell.exe -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'MonitorEmailYahoo.lnk';" ^
  "if (Test-Path -LiteralPath $link) {" ^
  "$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link);" ^
  "if ($shortcut.TargetPath -eq (Join-Path (Get-Location).Path '.venv\Scripts\pythonw.exe') -and $shortcut.Arguments -eq '-m core.background run') {Remove-Item -LiteralPath $link} }"
if errorlevel 1 (
    echo Falha ao consultar o atalho de inicio do Windows.
    pause
    exit /b 1
)
echo Para pausar tambem o painel e tarefas antigas, desative a atualizacao nas Configuracoes.
pause
exit /b 0
