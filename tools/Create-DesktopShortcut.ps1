# 在当前用户桌面创建/更新 Jarvis 工作台快捷方式。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$shell = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$link = Join-Path $desktop 'Jarvis 工作台.lnk'
$target = Join-Path $root 'Jarvis工作台.cmd'
$iconCandidate = Join-Path $root 'node_modules\electron\dist\electron.exe'
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $target
$shortcut.WorkingDirectory = $root
$shortcut.Description = 'Jarvis 直播切片工作台'
if (Test-Path $iconCandidate) { $shortcut.IconLocation = "$iconCandidate,0" }
$shortcut.WindowStyle = 7
$shortcut.Save()
Write-Host "已创建 $link -> $target"
