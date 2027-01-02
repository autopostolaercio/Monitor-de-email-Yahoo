@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Monitor de E-mails - Segundo plano
if not exist ".venv\Scripts\pythonw.exe" (
    echo Execute instalar.bat primeiro.
    pause
    exit /b 1
)

echo O monitor vai consultar o Yahoo sem terminal e iniciar ao entrar no Windows.
echo Use a mesma conta do Windows que configurou o Yahoo.
choice /C SN /N /M "Ativar o segundo plano e o inicio automatico para este usuario? [S/N] "
if errorlevel 2 exit /b 0
if not errorlevel 1 exit /b 1

".venv\Scripts\python.exe" -m core.background start
if errorlevel 1 (
    echo Falha ao iniciar. Confira a instalacao.
    pause
    exit /b 1
)
echo Processo em segundo plano ativo. Pode fechar o terminal e o navegador.
powershell.exe -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$dir = (Get-Location).Path;" ^
  "$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'MonitorEmailYahoo.lnk';" ^
  "$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link);" ^
  "$exe = Join-Path $dir '.venv\Scripts\pythonw.exe';" ^
  "if ((Test-Path -LiteralPath $link) -and ($shortcut.TargetPath -ne $exe -or $shortcut.Arguments -ne '-m core.background run')) {throw 'Ja existe outro atalho MonitorEmailYahoo.'};" ^
  "$shortcut.TargetPath = $exe; $shortcut.Arguments = '-m core.background run';" ^
  "$shortcut.WorkingDirectory = $dir; $shortcut.Save()"
if errorlevel 1 (
    echo Ativo nesta sessao. Falha ao configurar o inicio no proximo login.
    pause
    exit /b 1
)
echo Inicio com o Windows configurado. Para parar, use desativar_segundo_plano.bat.
pause
exit /b 0
