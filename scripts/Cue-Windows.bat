@echo off
title Cue 2.0
if exist "%~dp0..\pyproject.toml" (
    cd /d "%~dp0.."
)
if exist "%~dp0install.ps1" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
) else if exist ".\scripts\install.ps1" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\install.ps1" %*
) else (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; irm https://cue.mukicheung.com/install.ps1 | iex"
)
if errorlevel 1 (
    echo.
    echo [Cue] Startup failed. Please check your network connection and retry.
    pause
)
