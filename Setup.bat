@echo off
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%SystemRoot%\System32\WindowsPowerShell\v1.0;%PATH%"
if not exist "%~dp0setup.ps1" (
  echo Please extract the whole archive first ^(right click the zip - Extract all^), then run this file again.
  pause
  exit /b 1
)
if not exist "%PS%" (
  echo Windows PowerShell was not found at %PS%
  echo It is a standard part of Windows 10/11. Please repair Windows or send this message to the person who shared the app.
  pause
  exit /b 1
)
start "" "%PS%" -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0setup.ps1"
