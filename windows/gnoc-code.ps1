<#
  Opens gnoc code: starts its server inside WSL if it is not running, then opens the window.
  The Start menu entry runs this hidden, so every problem is shown in a message box, never just dropped, and each
  launch writes launcher-log.txt beside this script.
#>
Set-StrictMode -Version 3
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework

$log = Join-Path $PSScriptRoot 'launcher-log.txt'
try { Set-Content -LiteralPath $log -Value "gnoc code launcher, $(Get-Date -Format s)" -Encoding UTF8 } catch { $log = $null }
function Note($m) {
  if (-not $log) { return }
  try { Add-Content -LiteralPath $log -Value ("{0:HH:mm:ss} {1}" -f (Get-Date), $m) -Encoding UTF8 } catch { $null = $_ }
}
# The launch token rides in the URL; it never goes into the log.
function Redact($s) { return ([string]$s -replace '#t=[A-Za-z0-9_-]+', '#t=<token>') }
function Tell($m) {
  Note "told: $m"
  if ($log) { $m = "$m`n`nDetails: $log" }
  [void][System.Windows.MessageBox]::Show($m, 'gnoc code')
}

# The distribution the installer put gnoc code in (where gnoc chat is). Written by install-windows.ps1.
$distroFile = Join-Path $PSScriptRoot 'distro.txt'
$wslArgs = @()
if (Test-Path -LiteralPath $distroFile) {
  $d = (Get-Content -Raw -LiteralPath $distroFile).Trim()
  # A WSL distribution name is letters, digits, '.', '-' and '_'. Anything else is not one, and WslLine below
  # relies on it: the name goes on a raw command line unquoted.
  if ($d -match '^[A-Za-z0-9._-]+$') { $wslArgs = @('-d', $d) } elseif ($d) { Note "ignored distro.txt: '$d'" }
}
Note "distribution: $(if ($wslArgs.Count) { $wslArgs[1] } else { 'WSL default' })"

# Windows PowerShell 5.1 makes a redirected stderr line a terminating error under 'Stop', and `gnoc-code url` says
# "not set up yet" on stderr; so native calls run with 'Continue' and stderr dropped.
function Quiet([scriptblock]$Command) {
  $prev = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try { return @(& $Command 2>$null) } finally { $ErrorActionPreference = $prev }
}
function Url([switch]$Loud) {
  # The running server's link (with its launch token), or nothing. Exit 3 means "not set up yet".
  $out = Quiet { wsl.exe @wslArgs --exec bash -lc '$HOME/.local/bin/gnoc-code url --no-start' }
  $script:code = $LASTEXITCODE
  $hit = $out | Where-Object { $_ -match '^http://127\.0\.0\.1:\d+/#t=[A-Za-z0-9_-]+$' } | Select-Object -First 1
  if ($Loud -or $hit) { Note "url check: exit $script:code, $(if ($hit) { Redact $hit } else { 'no link' })" }
  return $hit
}
# A raw command line for Start-Process: the distribution, then the Linux command as one quoted argument. The
# distribution is NOT quoted: wsl.exe reads -d "Ubuntu" as a distribution named "Ubuntu" with the quotes, and fails
# with WSL_E_DISTRO_NOT_FOUND (exit -1). That is what stopped 0.1.1's launcher on a real PC.
function WslLine($linux) {
  $pre = ''
  if ($wslArgs.Count) { $pre = "-d $($wslArgs[1]) " }
  return "$pre--exec bash -lc `"$linux`""
}
function ServerLogTail {
  $t = Quiet { wsl.exe @wslArgs --exec bash -lc 'tail -n 12 $HOME/.local/share/gnoc-code/logs/server.log' }
  return (($t | ForEach-Object { Redact $_ }) -join "`n")
}

try {
  if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    Tell 'gnoc code needs WSL. Run "Install gnoc code.cmd" from the download again.'
    exit 1
  }

  $url = Url -Loud
  if ($script:code -eq 3) {
    # Not set up yet: run the first-run setup in a window the person can answer questions in.
    Note 'not set up: opening a setup window'
    Start-Process -FilePath 'wsl.exe' -Wait -ArgumentList (WslLine '$HOME/.local/bin/gnoc-code setup; echo; echo Press Enter to close.; read -r _')
    $url = Url -Loud
    if ($script:code -eq 3) { exit 1 }
  }
  if ($script:code -ne 0 -and $script:code -ne 1) {
    Tell "gnoc code is not installed inside WSL (check exit $script:code). Run `"Install gnoc code.cmd`" from the download again."
    exit 1
  }

  if (-not $url) {
    # The server runs under a wsl.exe of its own in a hidden console: WSL keeps a distribution running only while a
    # wsl.exe is attached, so this process is what keeps the server alive, and it must not share this script's
    # console. The server stops by itself 15 minutes after the window is closed. Its output goes to server.log.
    $line = WslLine ('mkdir -p $HOME/.local/share/gnoc-code/logs; exec $HOME/.local/bin/gnoc-code serve --no-open ' +
                     '--idle-exit 900 &>>$HOME/.local/share/gnoc-code/logs/server.log')
    Note "starting the server: wsl.exe $line"
    $proc = Start-Process -FilePath 'wsl.exe' -WindowStyle Hidden -PassThru -ArgumentList $line
    for ($i = 0; $i -lt 60 -and -not $url; $i++) {
      Start-Sleep -Milliseconds 500
      if ($proc.HasExited) {
        Note "the server's wsl.exe exited with code $($proc.ExitCode)"
        break
      }
      $url = Url
    }
    if (-not $url) {
      $null = Url -Loud
      $tail = ServerLogTail
      Note "server.log (end):`n$tail"
      $m = 'gnoc code did not start.'
      if ($tail) { $m += "`n`nThe end of its log:`n$tail" }
      Tell $m
      exit 1
    }
  }

  # Edge's app mode gives gnoc code a window of its own, with no tabs or address bar.
  $edge = $null
  foreach ($key in 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe',
                   'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe',
                   'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe') {
    try {
      $edge = (Get-ItemProperty -Path $key -ErrorAction Stop).'(default)'
      if ($edge -and (Test-Path -LiteralPath $edge)) { break }
    } catch { $edge = $null }
    $edge = $null
  }
  Note "opening the window with $(if ($edge) { $edge } else { 'the default browser' })"
  if ($edge) {
    Start-Process -FilePath $edge -ArgumentList "--app=$url", '--new-window'
  } else {
    Start-Process $url
  }
} catch {
  Tell "gnoc code could not start: $($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
  exit 1
}
