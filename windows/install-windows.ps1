<#
  gnoc code installer for Windows 10 (2004 or newer) and Windows 11.

  gnoc code runs inside WSL (Windows Subsystem for Linux), where gnoc chat runs, and shows its window in
  Microsoft Edge's app mode on Windows. This script:
    1. checks for WSL and a Linux distribution, and offers to install them (Windows asks for administrator
       permission, and a restart is needed after);
    2. picks the distribution gnoc chat is already in (else Ubuntu, else the first one) and installs gnoc code
       there, for your Linux user only;
    3. runs gnoc code's first-run setup there, which installs gnoc chat if it is missing (it asks first);
    4. adds a "gnoc code" Start menu entry and an entry in Settings > Apps, for your Windows user only.
  Nothing is installed for other users, and nothing here needs administrator rights except installing WSL.
  Each run writes install-log.txt next to this script, so a problem can be read afterwards.
#>
[CmdletBinding()]
param([switch]$Yes, [switch]$FromCmd, [switch]$Unattended)
# -Unattended is how gnoc-code-setup.exe runs this: nothing is asked and nothing waits for a key. Its exit code
# tells the setup program what happened: 0 installed, 10 WSL or a Linux distribution is missing (the setup
# program installs it and runs this again), 11 the distribution is there but has never been started, 1 anything
# else (install-log.txt beside this script says what).
Set-StrictMode -Version 3
$ErrorActionPreference = 'Stop'

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dest = Join-Path $env:LOCALAPPDATA 'Programs\gnoc-code'
$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'gnoc code.lnk'
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\gnoc-code'
$log = Join-Path $here 'install-log.txt'
try { Start-Transcript -Path $log -Force | Out-Null } catch { $log = $null }

function Say($m) { Write-Host $m }
function Ask($q) {
  if ($Yes -or $Unattended) { Say "$q yes"; return $true }
  $a = Read-Host "$q [Y/n]"
  return ($a -eq '' -or $a -match '^(y|yes)$')
}
function Finish([int]$code) {
  try { Stop-Transcript | Out-Null } catch { $null = $_ }
  # Started from "Install gnoc code.cmd", which pauses itself; started any other way, keep the window open here.
  if (-not $FromCmd -and -not $Unattended) { Read-Host 'Press Enter to close' | Out-Null }
  exit $code
}
function Fail($m) {
  Say ''
  Say "gnoc code was not installed: $m"
  if ($log) { Say "A record of this run is in $log" }
  Finish 1
}
# Run a native command and drop what it writes to stderr. Windows PowerShell 5.1 turns a redirected stderr line
# into a terminating error while $ErrorActionPreference is Stop, which ended the first release of this installer
# without a word. $LASTEXITCODE still holds the command's exit code afterwards.
function Quiet([scriptblock]$Command) {
  $prev = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try { return @(& $Command 2>$null) } finally { $ErrorActionPreference = $prev }
}

try {
  $version = (Get-Content -Raw (Join-Path $here 'VERSION')).Trim()
  Say "gnoc code installer (version $version)"

  $build = [Environment]::OSVersion.Version.Build
  if ($build -lt 19041) { Fail "Windows 10 version 2004 (build 19041) or newer is needed for WSL 2. This is build $build." }

  # ---------------------------------------------------------------- WSL and a distribution
  $distros = @()
  if (Get-Command wsl.exe -ErrorAction SilentlyContinue) {
    # wsl.exe -l writes UTF-16; read as the console's code page, every other byte is a NUL to drop.
    # With no distribution installed, wsl.exe prints a sentence saying so instead of a list (and exits non-zero):
    # only lines that can be a distribution name count, so that sentence is never taken for one.
    $listed = @(Quiet { wsl.exe --list --quiet })
    if ($LASTEXITCODE -eq 0) {
      $distros = @($listed | ForEach-Object { ([string]$_ -replace "`0", '').Trim() } |
                   Where-Object { $_ -and $_ -notmatch '^docker-desktop' -and $_ -match '^[A-Za-z0-9._-]+$' })
    }
  }

  if ($distros.Count -eq 0) {
    Say ''
    Say 'gnoc code runs inside WSL, the Linux that is built into Windows, and it is not set up on this PC.'
    if ($Unattended) { Finish 10 }
    if (-not (Ask 'Install WSL with Ubuntu now? Windows will ask for administrator permission.')) {
      Fail 'WSL is needed. Install it with:  wsl --install -d Ubuntu   then run this installer again.'
    }
    $p = Start-Process -FilePath 'wsl.exe' -ArgumentList '--install', '-d', 'Ubuntu' -Verb RunAs -Wait -PassThru
    Say ''
    if ($p.ExitCode -ne 0) { Fail "the WSL installer stopped (exit $($p.ExitCode))." }
    Say 'WSL is installed. Three more steps:'
    Say '  1. Restart Windows.'
    Say '  2. Open "Ubuntu" from the Start menu once and choose a Linux user name and password.'
    Say '  3. Run "Install gnoc code.cmd" again.'
    Finish 0
  }

  # The distribution gnoc chat is already in, so the two share it; else Ubuntu; else the first one listed.
  $distro = $null
  foreach ($d in $distros) {
    $null = Quiet { wsl.exe -d $d --exec sh -c 'test -e $HOME/.local/bin/gnoc' }
    if ($LASTEXITCODE -eq 0) { $distro = $d; break }
  }
  if (-not $distro) { if ($distros -contains 'Ubuntu') { $distro = 'Ubuntu' } else { $distro = $distros[0] } }
  # The launcher puts this name on a raw command line unquoted (wsl.exe keeps quotes as part of the name).
  if ($distro -notmatch '^[A-Za-z0-9._-]+$') { Fail "WSL listed a distribution name this installer cannot use: '$distro'." }
  $null = Quiet { wsl.exe -d $distro --exec true }
  if ($LASTEXITCODE -ne 0) {
    if ($Unattended) {
      Say "The '$distro' Linux distribution has not been started yet."
      Finish 11
    }
    Fail "the '$distro' Linux distribution does not start. Open it from the Start menu once to finish its setup, then run this again."
  }
  Say "  WSL: using the '$distro' distribution"

  # ---------------------------------------------------------------- gnoc code inside WSL
  $tar = Get-ChildItem -LiteralPath $here -Filter "gnoc-code-$version-linux.tar.gz" | Select-Object -First 1
  if (-not $tar) { Fail "gnoc-code-$version-linux.tar.gz is missing from this folder. Download the Windows package again." }
  # No argument below carries a double quote: Windows PowerShell 5.1 drops them on the way to a program. Each path
  # travels as an argument of its own, and the shell work is in install-in-wsl.sh.
  $wslTar = ((Quiet { wsl.exe -d $distro --exec wslpath -a -u $tar.FullName }) -join '').Trim()
  $wslHelper = ((Quiet { wsl.exe -d $distro --exec wslpath -a -u (Join-Path $here 'install-in-wsl.sh') }) -join '').Trim()
  if (-not $wslTar -or -not $wslHelper) {
    Fail 'WSL could not read this folder. Move the extracted folder somewhere under C:\Users and try again.'
  }

  if ($Unattended) {
    # What gnoc code's first run would need a Linux password for (Python's venv module, git), installed as root
    # here instead: wsl.exe -u root asks for none. Nothing else in this script runs as root.
    $wslPrepare = ((Quiet { wsl.exe -d $distro --exec wslpath -a -u (Join-Path $here 'prepare-wsl.sh') }) -join '').Trim()
    if ($wslPrepare) { & wsl.exe -d $distro -u root --exec sh $wslPrepare }
  }

  Say ''
  Say "Installing gnoc code inside $distro..."
  & wsl.exe -d $distro --exec bash $wslHelper $wslTar
  if ($LASTEXITCODE -ne 0) { Fail 'the Linux installer stopped; its output above says why.' }

  Say ''
  Say 'First-run setup inside WSL. It asks before it installs anything, and sudo may ask for your Linux password:'
  if ($Unattended) {
    Say 'Setting up gnoc code inside WSL (this downloads gnoc chat if it is not there yet)...'
    & wsl.exe -d $distro --exec bash -lc 'exec $HOME/.local/bin/gnoc-code setup --yes'
  } else {
    & wsl.exe -d $distro --exec bash -lc 'exec $HOME/.local/bin/gnoc-code setup'
  }
  if ($LASTEXITCODE -ne 0) { Say 'Setup did not finish. gnoc code offers it again the first time you open it.' }

  # ---------------------------------------------------------------- the Windows side
  New-Item -ItemType Directory -Force -Path $dest | Out-Null
  foreach ($f in 'gnoc-code.ps1', 'uninstall-windows.ps1', 'gnoc-code.ico', 'VERSION', 'LICENSE.txt', 'README-Windows.txt') {
    $src = Join-Path $here $f
    if (Test-Path -LiteralPath $src) { Copy-Item -Force -LiteralPath $src -Destination $dest }
  }
  Set-Content -LiteralPath (Join-Path $dest 'distro.txt') -Value $distro -Encoding ASCII
  $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
  $shell = New-Object -ComObject WScript.Shell
  $lnk = $shell.CreateShortcut($startMenu)
  $lnk.TargetPath = $ps
  $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$dest\gnoc-code.ps1`""
  $lnk.IconLocation = "$dest\gnoc-code.ico,0"
  $lnk.Description = 'gnoc code'
  $lnk.WorkingDirectory = $env:USERPROFILE
  $lnk.WindowStyle = 7
  $lnk.Save()

  New-Item -Force -Path $uninstallKey | Out-Null
  $size = [int]((Get-ChildItem -LiteralPath $dest -Recurse | Measure-Object Length -Sum).Sum / 1KB)
  $props = @{
    DisplayName = 'gnoc code'; DisplayVersion = $version; Publisher = 'GreyNOC'
    DisplayIcon = "$dest\gnoc-code.ico"; InstallLocation = $dest; URLInfoAbout = 'https://chat.grey-noc.com/gnoc-chat'
    UninstallString = "`"$ps`" -NoProfile -ExecutionPolicy Bypass -File `"$dest\uninstall-windows.ps1`""
  }
  foreach ($k in $props.Keys) { Set-ItemProperty -Path $uninstallKey -Name $k -Value $props[$k] }
  foreach ($k in 'NoModify', 'NoRepair') { New-ItemProperty -Force -Path $uninstallKey -Name $k -Value 1 -PropertyType DWord | Out-Null }
  New-ItemProperty -Force -Path $uninstallKey -Name 'EstimatedSize' -Value $size -PropertyType DWord | Out-Null

  Say ''
  Say 'Installed. Open "gnoc code" from the Start menu.'
  if ($Unattended) { Finish 0 }
  if (Ask 'Open it now?') {
    Start-Process -FilePath $ps -ArgumentList "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$dest\gnoc-code.ps1`""
  }
  Finish 0
} catch {
  Fail "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
}
