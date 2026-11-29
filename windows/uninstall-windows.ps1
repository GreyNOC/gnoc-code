<#
  Removes gnoc code for this Windows user: the Start menu entry, the Settings > Apps entry, its files here, and
  gnoc code inside WSL. Your sessions are kept unless you say otherwise. WSL, your Linux distribution and gnoc
  chat are left alone: remove them separately if you want them gone too.
#>
Set-StrictMode -Version 3
$ErrorActionPreference = 'Continue'
$dest = Join-Path $env:LOCALAPPDATA 'Programs\gnoc-code'
$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'gnoc code.lnk'
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\gnoc-code'

$wslArgs = @()
$distroFile = Join-Path $dest 'distro.txt'
if (Test-Path -LiteralPath $distroFile) {
  $d = (Get-Content -Raw -LiteralPath $distroFile).Trim()
  if ($d) { $wslArgs = @('-d', $d) }
}

$purge = (Read-Host 'Also delete your gnoc code sessions? [y/N]') -match '^(y|yes)$'
$flag = ''
if ($purge) { $flag = ' --purge' }
if (Get-Command wsl.exe -ErrorAction SilentlyContinue) {
  # no double quote inside the argument: Windows PowerShell 5.1 would drop it
  & wsl.exe @wslArgs --exec bash -lc ('f=$HOME/.local/share/gnoc-code-app/current/uninstall.sh; test -f $f && bash $f' + $flag)
}
Remove-Item -Force -ErrorAction SilentlyContinue -LiteralPath $startMenu
Remove-Item -Force -Recurse -ErrorAction SilentlyContinue -Path $uninstallKey
# This script runs from $dest, so the folder goes after it exits.
Start-Process -WindowStyle Hidden -FilePath 'cmd.exe' -ArgumentList "/c timeout /t 2 >nul & rmdir /s /q `"$dest`""
Write-Host 'gnoc code was removed.'
Start-Sleep -Seconds 2
