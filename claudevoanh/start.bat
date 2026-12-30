@echo off
setlocal
cd /d "%~dp0"
title ClaudeVoanh - interface locale

echo ============================================================
echo   ClaudeVoanh - demarrage des services locaux
echo ============================================================
echo.

if not exist "web\server.py" (
    echo ERREUR : web\server.py est introuvable.
    echo Verifie que tous les fichiers du projet sont presents.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Installation de l'environnement Python et des dependances...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -NoPause
)

if not exist "vendor\agnes-hub-go\agnes-hub-go.exe" (
    echo Installation ou verification d'agnes-hub-go...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -NoPause
)

if not exist ".venv\Scripts\python.exe" (
    echo ERREUR : l'environnement .venv est introuvable.
    echo Lance install.ps1 dans PowerShell et corrige les erreurs affichees.
    pause
    exit /b 1
)

if not exist "vendor\agnes-hub-go\agnes-hub-go.exe" (
    echo ERREUR : agnes-hub-go.exe est introuvable.
    echo Place-le dans vendor\agnes-hub-go\ ou installe Go puis relance install.ps1.
    pause
    exit /b 1
)

set "AGH_HOME=%CD%\.agh-home"
set "AGNES_PROFILE=local-dev"
set "AGNES_LOCALE=zh-CN"
set "AGH_TELEMETRY_DISABLED=1"
if not exist "%AGH_HOME%" mkdir "%AGH_HOME%"

set "MACHINE_PATH="
set "USER_PATH="
for /f "tokens=2,*" %%A in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul') do set "MACHINE_PATH=%%B"
for /f "tokens=2,*" %%A in ('reg query "HKCU\Environment" /v Path 2^>nul') do set "USER_PATH=%%B"
set "PATH=%MACHINE_PATH%;%USER_PATH%;%PATH%"

netstat -ano | findstr ":4142" | findstr "LISTENING" >nul
if errorlevel 1 (
    echo Demarrage d'agnes-hub-go sur 127.0.0.1:4142...
    start "Agnes Hub" /D "%CD%" "vendor\agnes-hub-go\agnes-hub-go.exe" -host 127.0.0.1 -port 4142 -data "vendor\agnes-hub-go\data"
) else (
    echo Port 4142 deja utilise : aucune seconde instance du hub ne sera lancee.
)

timeout /t 2 /nobreak >nul

if exist "vendor\agnes-harness\packages\cli\dist\local\agnes.mjs" (
    netstat -ano | findstr ":4180" | findstr "LISTENING" >nul
    if errorlevel 1 (
        where mise >nul 2>nul
        if errorlevel 1 (
            echo AGH necessite mise. Relance install.ps1 pour l'installer.
        ) else (
            echo Demarrage d'Agnes Harness sur 127.0.0.1:4180...
            start "Agnes Harness" /D "%CD%\vendor\agnes-harness" "mise" "exec" "--" "node" "agnes.mjs" "serve" "--home" "%AGH_HOME%" "--profile" "local-dev" "--cwd" "%CD%\workspace" "--data-dir" "%AGH_HOME%\data" "--port" "4180"
        )
    ) else (
        echo Port 4180 deja utilise : aucune seconde instance AGH ne sera lancee.
    )
) else (
    echo AGH n'est pas compile. Le workflow restera indisponible jusqu'a la fin d'install.ps1.
)

start /b "" powershell -NoProfile -Command "Start-Sleep -Seconds 5; Start-Process 'http://127.0.0.1:5000'"

echo.
echo Demarrage de l'interface web sur http://127.0.0.1:5000
echo Les journaux restent affiches dans cette console. Ferme la console pour arreter le serveur web.
echo.

".venv\Scripts\python.exe" "web\server.py"
if errorlevel 1 (
    echo.
    echo ERREUR : le serveur web s'est arrete de facon inattendue.
    echo Verifie que le port 5000 est libre et consulte les messages ci-dessus.
    pause
    exit /b 1
)

pause
