# Electron 不可用时的兜底：起后端 + 用 Edge 应用窗打开。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = $env:JARVIS_PYTHON
if (-not $python) { $python = 'C:\Users\Jarvis\AppData\Local\Programs\Python\Python312\python.exe' }
$port = if ($env:JARVIS_PORT) { [int]$env:JARVIS_PORT } else { 8790 }
$address = "http://127.0.0.1:$port/"

function Test-Health {
  try {
    $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 -Uri ($address + 'api/health')
    return ($r.StatusCode -eq 200)
  } catch { return $false }
}

if (-not (Test-Health)) {
  $log = Join-Path $root 'logs\backend.log'
  $err = Join-Path $root 'logs\backend.err.log'
  New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
  $env:PYTHONUTF8 = '1'
  Start-Process -FilePath $python -WindowStyle Hidden -WorkingDirectory $root `
    -ArgumentList @('-X', 'utf8', '-m', 'uvicorn', 'app.api:app', '--host', '127.0.0.1', '--port', "$port", '--no-access-log', '--log-level', 'warning') `
    -RedirectStandardOutput $log -RedirectStandardError $err
  for ($i = 0; $i -lt 90; $i++) {
    if (Test-Health) { break }
    Start-Sleep -Milliseconds 500
  }
  if (-not (Test-Health)) { throw "后端没有起来，看 $log" }
}

$edge = Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'
$profile = Join-Path $env:LOCALAPPDATA 'JarvisWorkbench\Edge'
if (-not (Test-Path $edge)) { throw '找不到 Edge，请安装 Microsoft Edge 或改用 Electron 外壳。' }
Start-Process -FilePath $edge -ArgumentList @("--app=$address", "--user-data-dir=$profile", '--no-first-run', '--no-default-browser-check')
Write-Host "已打开 $address"
