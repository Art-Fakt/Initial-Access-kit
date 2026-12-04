@echo off
REM Launcher - hands off to build.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build.ps1"
