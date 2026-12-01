@echo off
rem PowerGuard - yonetici olarak baslatan baslatici.
rem GPU guc limitini degistirmek (nvidia-smi -pl) yonetici yetkisi ister.

setlocal
cd /d "%~dp0"

rem Zaten yonetici miyiz?
net session >nul 2>&1
if not %errorlevel%==0 (
    echo Yonetici yetkisi isteniyor...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

rem Python bul
set "PYEXE="
for %%P in (pythonw.exe) do if not defined PYEXE set "PYEXE=%%~$PATH:P"
if not defined PYEXE for %%P in (python.exe) do if not defined PYEXE set "PYEXE=%%~$PATH:P"
if not defined PYEXE (
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
)
if not defined PYEXE (
    echo Python bulunamadi. python.exe PATH'te olmali.
    pause
    exit /b 1
)

start "" "%PYEXE%" "%~dp0powerguard.py"
exit /b 0
