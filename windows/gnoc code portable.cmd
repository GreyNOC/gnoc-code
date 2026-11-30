@echo off
rem gnoc code, portable, for Windows 10 and 11. Double-click it in the EXTRACTED folder. Nothing is installed on
rem Windows: gnoc code runs from the "app" folder beside this file, inside WSL (Windows' built-in Linux), and
rem opens its window. gnoc-code.ps1 beside this file does the work: read it first if you like.
setlocal
if not exist "%~dp0gnoc-code.ps1" goto inzip
if not exist "%~dp0app\gnoc-code" goto inzip
start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0gnoc-code.ps1"
exit /b 0

:inzip
title gnoc code
echo.
echo   gnoc code was opened from inside the zip file, so the files it needs are not next to it.
echo   Windows copies only the one file you double-click out of a zip.
echo.
echo   Right-click gnoc-code-@VERSION@-windows-portable.zip, choose "Extract All...", open the folder
echo   it makes, and double-click "gnoc code.cmd" there.
echo.
pause
exit /b 1
