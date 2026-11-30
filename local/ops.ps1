# 知据 v0.6 论文证据工作台 · 本地预览运维脚本（PowerShell 7）。
# 只管理本项目副本，不触碰 v0.5 原实例、原数据或任何自启动项。
#requires -Version 7.0
[CmdletBinding()]
param(
  [ValidateSet('install', 'start', 'stop', 'status', 'backup', 'restore', 'demo', 'test', 'package')]
  [string]$Action = 'status',
  [int]$Port = 8769,
  [string]$Name = 'preview',
  [string]$BackupDir = '',
  [string]$TempRoot = 'D:\CodexWork\tmp\zhiju-v06-ops',
  [switch]$Restart,
  [switch]$Force
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv/Scripts/python.exe'
$DataDir = Join-Path $Root 'runtime/website'
$RunDir = Join-Path $PSScriptRoot 'run'
$LogDir = Join-Path $PSScriptRoot 'logs'
$StateFile = Join-Path $RunDir "$Name.json"
$StopFile = Join-Path $RunDir "$Name.stop"
New-Item -ItemType Directory -Force -Path $RunDir, $LogDir | Out-Null

function Get-State {
  if (Test-Path $StateFile) { Get-Content $StateFile -Raw | ConvertFrom-Json } else { $null }
}

function Test-Alive([int]$ProcessId) {
  try { $p = Get-Process -Id $ProcessId -ErrorAction Stop; return -not $p.HasExited } catch { return $false }
}

function Wait-Exit([int]$ProcessId, [int]$Seconds = 70) {
  $deadline = (Get-Date).AddSeconds($Seconds)
  while ((Get-Date) -lt $deadline) {
    if (-not (Test-Alive $ProcessId)) { return $true }
    Start-Sleep -Milliseconds 500
  }
  return -not (Test-Alive $ProcessId)
}

function Get-FreePort([int]$Preferred) {
  # 端口被占用时自动顺延，SITE_BASE_URL 与实际端口保持一致。
  foreach ($candidate in $Preferred..($Preferred + 20)) {
    $busy = Get-NetTCPConnection -LocalPort $candidate -State Listen -ErrorAction SilentlyContinue
    if (-not $busy) { return $candidate }
  }
  throw "端口 $Preferred..$($Preferred + 20) 均被占用，请用 -Port 指定其他起始端口。"
}

function Install-Environment {
  if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw '未找到 python，请先安装 Python 3.11 或更高版本。' }
  if (-not (Test-Path $Python)) {
    Write-Host "创建虚拟环境：$Python"
    python -m venv (Join-Path $Root '.venv')
  }
  Write-Host '安装网站运行依赖（requirements-website.txt）…'
  & $Python -m pip install --disable-pip-version-check -r (Join-Path $Root 'requirements-website.txt')
  Write-Host '安装测试依赖（requirements-test.txt，测试桩与 httpx）…'
  & $Python -m pip install --disable-pip-version-check -r (Join-Path $Root 'local/requirements-test.txt')
  & $Python -c "import sys; print('Python', sys.version.split()[0])"
}

function Stop-Instance {
  $state = Get-State
  if (-not $state) { Write-Host "没有 $Name 的运行记录。"; return $false }
  if (-not (Test-Alive $state.pid)) {
    Write-Host "$Name 进程已不在（PID $($state.pid)），清理记录。"
    Remove-Item $StateFile -ErrorAction SilentlyContinue
    return $false
  }
  Write-Host "向 $Name（PID $($state.pid)）发送停止信号文件…"
  New-Item -ItemType File -Force -Path $StopFile | Out-Null
  $exited = Wait-Exit $state.pid
  Remove-Item $StopFile -ErrorAction SilentlyContinue
  if (-not $exited) {
    if ($Force) {
      Write-Warning '优雅停止超时，按 -Force 强制结束进程。'
      Stop-Process -Id $state.pid -Force
      Wait-Exit $state.pid 10 | Out-Null
    } else {
      throw "优雅停止超时（70 秒）。确认可强制结束后重试：-Action stop -Force"
    }
  }
  Remove-Item $StateFile -ErrorAction SilentlyContinue
  Write-Host "$Name 已停止。"
  return $true
}

function Start-Instance {
  if (-not (Test-Path $Python)) { throw "缺少虚拟环境：$Python（先执行：.\local\ops.ps1 -Action install）" }
  $state = Get-State
  if ($state -and (Test-Alive $state.pid)) { throw "$Name 已在运行（PID $($state.pid)，端口 $($state.port)）。先 stop 或换 -Name。" }
  $chosen = Get-FreePort $Port
  if ($chosen -ne $Port) { Write-Host "端口 $Port 被占用，自动改用 $chosen。" }
  Remove-Item $StopFile -ErrorAction SilentlyContinue
  $log = Join-Path $LogDir "$Name.log"
  $env:SITE_STOP_FILE = $StopFile
  $env:SITE_DATA_DIR = $DataDir
  $env:SITE_BASE_URL = "http://127.0.0.1:$chosen"
  $env:SITE_CROSSREF_SNAPSHOT_DIR = Join-Path $Root 'snapshots/crossref'
  $env:PYTHONDONTWRITEBYTECODE = '1'
  $env:PYTHONIOENCODING = 'utf-8'
  $env:TEMP = $TempRoot
  $env:TMP = $TempRoot
  New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null
  # 外部服务为可选项：未设置时全部功能仍可离线运行。
  if ($env:SITE_OPENALEX_API_KEY) { Write-Host '已启用 SITE_OPENALEX_API_KEY（OpenAlex 检索）' }
  if ($env:SITE_CROSSREF_MAILTO) { Write-Host '已启用 SITE_CROSSREF_MAILTO（Crossref 联系邮箱）' }
  $process = Start-Process -FilePath $Python -ArgumentList '-m', 'website.serve', '--host', '127.0.0.1', '--port', $chosen `
    -WorkingDirectory $Root -RedirectStandardOutput $log -RedirectStandardError (Join-Path $LogDir "$Name.err.log") `
    -WindowStyle Hidden -PassThru
  @{ pid = $process.Id; port = $chosen; url = $env:SITE_BASE_URL; name = $Name; startedAt = (Get-Date).ToString('o') } |
    ConvertTo-Json | Set-Content $StateFile -Encoding utf8
  $ok = $false
  foreach ($i in 1..40) {
    Start-Sleep -Milliseconds 500
    try {
      $health = Invoke-RestMethod "$($env:SITE_BASE_URL)/api/health" -TimeoutSec 2
      $ok = $true; break
    } catch { if (-not (Test-Alive $process.Id)) { break } }
  }
  if (-not $ok) { throw "启动后健康检查未通过，查看日志：$log" }
  Write-Host "$Name 已启动：$($env:SITE_BASE_URL) （PID $($process.Id)，版本 $($health.version)）"
}

function Show-Status {
  $state = Get-State
  if (-not $state) { Write-Host "$Name：无运行记录。"; return }
  $alive = Test-Alive $state.pid
  $health = $null
  if ($alive) { try { $health = Invoke-RestMethod "$($state.url)/api/health" -TimeoutSec 3 } catch {} }
  [pscustomobject]@{
    名称 = $Name; PID = $state.pid; 进程存活 = $alive; 端口 = $state.port; 地址 = $state.url
    健康检查 = if ($health) { $health.version } else { '未通过' }
    数据目录 = $DataDir; 启动时间 = $state.startedAt
  } | Format-List
}

function Backup-Instance {
  if (-not $BackupDir) { throw '备份需要 -BackupDir <目标目录>。' }
  if (-not (Test-Path $DataDir)) { throw "没有可备份的数据目录：$DataDir（先 -Action start 产生数据）" }
  $wasRunning = $false
  $state = Get-State
  if ($state -and (Test-Alive $state.pid)) {
    Write-Host '备份前先优雅停止实例，保证 SQLite 文件一致。'
    Stop-Instance | Out-Null
    $wasRunning = $true
  }
  $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
  $target = Join-Path $BackupDir "$Name-$stamp"
  New-Item -ItemType Directory -Force -Path $target | Out-Null
  Copy-Item -Path (Join-Path $DataDir '*') -Destination $target -Recurse
  Write-Host "备份完成：$target"
  if ($wasRunning -and $Restart) { Start-Instance }
  elseif ($wasRunning) { Write-Host '实例处于停止状态；如需继续预览：-Action start' }
}

function Restore-Instance {
  if (-not $BackupDir) { throw '恢复需要 -BackupDir <已有备份目录>。' }
  if (-not (Test-Path (Join-Path $BackupDir 'accounts.sqlite3'))) { throw "备份目录缺少 accounts.sqlite3：$BackupDir" }
  $state = Get-State
  if ($state -and (Test-Alive $state.pid)) { Stop-Instance | Out-Null }
  $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
  $aside = "$DataDir.pre-restore-$stamp"
  if (Test-Path $DataDir) {
    Move-Item -Path $DataDir -Destination $aside
    Write-Host "现有数据已移到一旁（可回退）：$aside"
  }
  New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
  Copy-Item -Path (Join-Path $BackupDir '*') -Destination $DataDir -Recurse
  Write-Host "已从 $BackupDir 恢复数据。"
  if ($Restart) { Start-Instance } else { Write-Host '如需继续预览：-Action start' }
}

function Invoke-Demo {
  # 离线演示：不联网、不调用模型，只用合成材料跑通证据→论点→关系→固定报告。
  if (-not (Test-Path $Python)) { throw "缺少虚拟环境：$Python（先执行：.\local\ops.ps1 -Action install）" }
  New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null
  $env:TEMP = $TempRoot; $env:TMP = $TempRoot
  & $Python (Join-Path $PSScriptRoot 'offline_demo.py') --out (Join-Path $Root 'artifacts/offline-demo')
  Write-Host '离线演示完成，产物见 artifacts/offline-demo。'
}

function Invoke-Tests {
  if (-not (Test-Path $Python)) { throw "缺少虚拟环境：$Python（先执行：.\local\ops.ps1 -Action install）" }
  $env:PYTHONDONTWRITEBYTECODE = '1'; $env:PYTHONIOENCODING = 'utf-8'
  $env:TEMP = $TempRoot; $env:TMP = $TempRoot
  & $Python -m unittest tests.test_research tests.test_research_capacity tests.test_research_external `
    tests.test_research_imports tests.test_research_openalex tests.test_research_retention `
    tests.test_research_ris tests.test_research_search tests.test_order_research
  if ($LASTEXITCODE -ne 0) { throw "测试未通过（退出码 $LASTEXITCODE）。" }
}

function Invoke-Package {
  if (-not (Test-Path $Python)) { throw "缺少虚拟环境：$Python（先执行：.\local\ops.ps1 -Action install）" }
  $out = Join-Path $Root 'dist/zhiju-website-v06.zip'
  & $Python (Join-Path $Root 'scripts/package_website.py') --output $out
  if ($LASTEXITCODE -ne 0) { throw "打包失败（退出码 $LASTEXITCODE）。" }
  Write-Host "源码包：$out"
}

switch ($Action) {
  'install' { Install-Environment }
  'start' { Start-Instance }
  'stop' { Stop-Instance | Out-Null }
  'status' { Show-Status }
  'backup' { Backup-Instance }
  'restore' { Restore-Instance }
  'demo' { Invoke-Demo }
  'test' { Invoke-Tests }
  'package' { Invoke-Package }
}
