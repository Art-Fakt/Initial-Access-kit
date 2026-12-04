@echo off
REM One-time setup - installs Microsoft-Desktop-Provisioning.sku.xml into
REM the Windows ADK ICD folder. Requires Administrator.
setlocal EnableDelayedExpansion
set "DEST=C:\Program Files (x86)\Windows Kits\10\Assessment and Deployment Kit\Imaging and Configuration Designer\x86\Microsoft-Desktop-Provisioning.sku.xml"
set "SRC=%~dp0Microsoft-Desktop-Provisioning.sku.xml"

if not exist "!SRC!" (
    echo [!] Source file missing: !SRC!
    exit /b 1
)
if exist "!DEST!" (
    echo [i] sku.xml already installed
    exit /b 0
)
copy /Y "!SRC!" "!DEST!" >nul 2>&1
if errorlevel 1 (
    echo [!] Copy failed. Run this script as Administrator.
    exit /b 1
)
echo [+] Installed: !DEST!
