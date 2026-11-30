; gnoc code setup for Windows 10 and 11: one file, double-click, done.
;
; gnoc code runs inside WSL (Windows' built-in Linux), where gnoc chat runs. This program does that part for
; the person: it unpacks the same files the zip installer carries and runs install-windows.ps1 -Unattended with
; no console window, showing its output in the progress pane. If WSL or a Linux distribution is missing it asks
; once, lets Windows install it (the one step that needs administrator permission), and after the restart that
; Windows may need, carries on by itself at the next sign-in.
;
; Built by build.py with makensis:  -DVERSION=..  -DPAYLOAD=<folder>  -DOUTFILE=<path>
; Per-user: nothing here needs administrator rights except Windows' own WSL install.

Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user
ManifestDPIAware true

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"

Name "gnoc code"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\gnoc-code"
BrandingText "gnoc code ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "gnoc code"
VIAddVersionKey "CompanyName" "GreyNOC"
VIAddVersionKey "FileDescription" "gnoc code setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "GreyNOC, MIT license"

!define MUI_ICON "${PAYLOAD}\gnoc-code.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "gnoc code ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "This sets up gnoc code, the desktop window for gnoc chat, for your Windows user only.$\r$\n$\r$\ngnoc code runs inside WSL, the Linux that is built into Windows. Setup uses the WSL you have, or asks before it lets Windows install it.$\r$\n$\r$\nNothing is installed until you press Install."
!define MUI_FINISHPAGE_TITLE "gnoc code is installed"
!define MUI_FINISHPAGE_TEXT "Open gnoc code from the Start menu at any time.$\r$\n$\r$\ngnoc chat needs a model. If it has none yet, type /claude api and your key in gnoc code (or /help for the other choices), or run gnoc setup in a terminal for a model on this computer."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Open gnoc code now"
!define MUI_FINISHPAGE_RUN_FUNCTION OpenGnocCode
!define MUI_FINISHPAGE_NOAUTOCLOSE
!define MUI_INSTFILESPAGE_FINISHHEADER_TEXT "Setup finished"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_LANGUAGE "English"

Var Code
Var Resumed

Function .onInit
  StrCpy $Resumed "0"
  ${GetParameters} $0
  ${GetOptions} $0 "/resume" $1
  ${IfNot} ${Errors}
    StrCpy $Resumed "1"
  ${EndIf}
FunctionEnd

Function OpenGnocCode
  Exec '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "$INSTDIR\gnoc-code.ps1"'
FunctionEnd

; install-windows.ps1 -Unattended, with no window of its own: its lines show in the progress pane.
!macro RunInstaller
  nsExec::ExecToLog '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\setup\install-windows.ps1" -Unattended'
  Pop $Code
!macroend

Section "gnoc code"
  SetOutPath "$INSTDIR\setup"
  File /r "${PAYLOAD}\*.*"
  ; a copy of this program, so setup can carry on after a restart wherever the download went
  CopyFiles /SILENT "$EXEPATH" "$INSTDIR\setup\gnoc-code-setup.exe"
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\RunOnce" "gnoc-code-setup"

  DetailPrint "Setting up gnoc code. This can take a few minutes the first time."
  !insertmacro RunInstaller

  ${If} $Code == "10"
    ; no WSL, or no Linux distribution in it
    ${IfNot} ${Silent}
      MessageBox MB_YESNO|MB_ICONQUESTION "gnoc code runs inside WSL, the Linux that is built into Windows, and it is not set up on this PC yet.$\r$\n$\r$\nLet Windows install it now (with Ubuntu)? Windows will ask for administrator permission, and may need a restart." IDYES +3
        DetailPrint "WSL is needed. Install it with:  wsl --install -d Ubuntu   then run this setup again."
        Abort "gnoc code was not installed: WSL is needed."
    ${EndIf}
    DetailPrint "Asking Windows to install WSL with Ubuntu..."
    ExecShellWait "runas" "$SYSDIR\wsl.exe" "--install -d Ubuntu --no-launch" SW_SHOWNORMAL
    !insertmacro RunInstaller
    ${If} $Code == "10"
    ${OrIf} $Code == "11"
      ; Windows has to restart before WSL can run: carry on by itself at the next sign-in
      WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\RunOnce" "gnoc-code-setup" '"$INSTDIR\setup\gnoc-code-setup.exe" /resume'
      DetailPrint "Windows needs a restart to finish installing WSL."
      DetailPrint "Setup carries on by itself the next time you sign in."
      SetRebootFlag true
      ${IfNot} ${Silent}
        MessageBox MB_OK|MB_ICONINFORMATION "Windows needs a restart to finish installing WSL.$\r$\n$\r$\nRestart when you are ready. gnoc code's setup carries on by itself the next time you sign in."
      ${EndIf}
      SetErrorLevel 3010
      Quit
    ${EndIf}
  ${EndIf}

  ${If} $Code == "11"
    DetailPrint "Your Linux distribution has not been started yet."
    DetailPrint "Open Ubuntu from the Start menu once, choose a user name and password, then run this setup again."
    SetErrorLevel 11
    Abort "gnoc code was not installed yet: open Ubuntu from the Start menu once, then run this setup again."
  ${EndIf}
  ${If} $Code != "0"
    DetailPrint "Setup stopped (code $Code). A record of this run: $INSTDIR\setup\install-log.txt"
    SetErrorLevel 1
    Abort "gnoc code was not installed. See $INSTDIR\setup\install-log.txt"
  ${EndIf}
  DetailPrint "gnoc code ${VERSION} is installed."
SectionEnd
