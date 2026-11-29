@echo off
rem gnoc code installer for Windows 10 and 11. Double-click it in the EXTRACTED folder; it installs for your
rem Windows user only. install-windows.ps1 beside this file does the work: read it first if you like.
setlocal
title gnoc code installer
if exist "%~dp0install-windows.ps1" goto install

rem Opened from inside the zip: Explorer copied only this one file out to a temp folder.
echo.
echo   This installer was opened from inside the zip file, so the files it needs are not next to it.
echo   Windows copies only the one file you double-click out of a zip.
echo.
echo   To install: right-click gnoc-code-@VERSION@-windows.zip, choose "Extract All...", open the folder
echo   it makes, and double-click "Install gnoc code.cmd" there.
echo.
rem The command below is that same advice done for you: it finds gnoc-code-@VERSION@-windows.zip in Downloads
rem or on the Desktop, asks, extracts it next to itself and starts install-windows.ps1. build.py writes it
rem from RESCUE in build.py, base64 because cmd cannot quote a script.
powershell.exe -NoProfile -ExecutionPolicy Bypass -EncodedCommand @RESCUE@
goto done

:install
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1" -FromCmd %*

:done
echo.
pause
