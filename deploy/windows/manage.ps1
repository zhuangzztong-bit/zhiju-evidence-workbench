[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Configure', 'Install', 'Start', 'Stop', 'Check', 'Backup', 'Restore', 'Operator')]
    [string]$Action,
    [string]$InstanceRoot = 'C:\ProgramData\Zhiju',
    [string]$BaseUrl,
    [string]$CaddyPath,
    [string]$PythonPath = 'python',
    [string]$BackupDirectory = 'C:\ProgramData\Zhiju-backups',
    [string]$Snapshot,
    [string]$RestoreDirectory,
    [string]$Username,
    [switch]$Public
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$InstanceRoot = [IO.Path]::GetFullPath($InstanceRoot)
$ConfigPath = Join-Path $InstanceRoot 'instance.json'
$Operations = Join-Path $PSScriptRoot 'operations.py'
$VenvPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$TaskNames = @('Zhiju-Website', 'Zhiju-Caddy')

function Assert-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this operation in an elevated Windows PowerShell window.'
    }
}

function Assert-NoReparse([string]$Path) {
    $cursor = [IO.Path]::GetFullPath($Path)
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            if ((Get-Item -LiteralPath $cursor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Reparse points and junctions are not permitted: $cursor"
            }
        }
        $parent = [IO.Directory]::GetParent($cursor)
        if ($null -eq $parent) { break }
        $cursor = $parent.FullName
    }
}

function Assert-DedicatedDeploymentDirectory([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    if ($full -eq [IO.Path]::GetPathRoot($full).TrimEnd('\')) { throw 'A drive root is not a dedicated deployment directory.' }
    $protectedPaths = @($env:SystemRoot, $env:WINDIR, $env:USERPROFILE, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramData, $env:PUBLIC)
    foreach ($protected in $protectedPaths) {
        if (-not $protected) { continue }
        $other = [IO.Path]::GetFullPath($protected).TrimEnd('\')
        if ($full -eq $other -or $other.StartsWith($full + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw "Protected OS/profile root cannot be used as a deployment directory: $full"
        }
    }
    $windowsRoot = [IO.Path]::GetFullPath($env:SystemRoot).TrimEnd('\')
    if ($full.StartsWith($windowsRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Deployment directories must not be inside Windows.'
    }
}

function Set-PrivateDirectoryAcl([string]$Path, [bool]$ReadOnly = $false) {
    Assert-DedicatedDeploymentDirectory $Path
    Assert-NoReparse $Path
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $propagate = [Security.AccessControl.PropagationFlags]::None
    $allow = [Security.AccessControl.AccessControlType]::Allow
    foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
        $identity = New-Object Security.Principal.SecurityIdentifier($sid)
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($identity, 'FullControl', $inherit, $propagate, $allow)
        $acl.AddAccessRule($rule)
    }
    $localService = New-Object Security.Principal.SecurityIdentifier('S-1-5-19')
    $rights = if ($ReadOnly) { 'ReadAndExecute' } else { 'Modify' }
    $rule = New-Object Security.AccessControl.FileSystemAccessRule($localService, $rights, $inherit, $propagate, $allow)
    $acl.AddAccessRule($rule)
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Invoke-Python([string]$Executable, [string[]]$Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Python operation failed with exit code $LASTEXITCODE." }
}

function New-PrivateArchiveRoot([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    Assert-NoReparse $full
    foreach ($protected in @($ProjectRoot, $InstanceRoot, $env:SystemRoot, $env:USERPROFILE, $env:ProgramFiles)) {
        if (-not $protected) { continue }
        $other = [IO.Path]::GetFullPath($protected).TrimEnd('\')
        if ($full -eq $other -or $full.StartsWith($other + '\', [StringComparison]::OrdinalIgnoreCase) -or
                $other.StartsWith($full + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Archive storage must be separate from code, live data, Windows and user profile directories.'
        }
    }
    if ($full -eq $env:ProgramData -or $full -eq [IO.Path]::GetPathRoot($full).TrimEnd('\')) {
        throw 'Use a dedicated archive subdirectory.'
    }
    $marker = Join-Path $full '.zhiju-archive-root'
    if (Test-Path -LiteralPath $full) {
        if (-not (Test-Path -LiteralPath $marker -PathType Leaf) -and
                @(Get-ChildItem -LiteralPath $full -Force).Count -ne 0) {
            throw 'Archive directory contains unrelated files; select an empty dedicated directory.'
        }
    } else { [IO.Directory]::CreateDirectory($full) | Out-Null }
    Set-PrivateDirectoryAcl $full
    if (-not (Test-Path -LiteralPath $marker)) { [IO.File]::WriteAllText($marker, 'Zhiju private archive directory') }
}

function Start-OwnedTask([string]$Name) {
    # A supervisor can release its data lock just before Task Scheduler records its exit.
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    while ((Get-ScheduledTask -TaskName $Name).State -eq 'Running') {
        if ([DateTime]::UtcNow -ge $deadline) { throw "Task $Name is still stopping; run Start again after inspecting logs." }
        Start-Sleep -Milliseconds 250
    }
    Start-ScheduledTask -TaskName $Name
}

function Assert-OwnedTasks {
    foreach ($name in $TaskNames) {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            $expected = '--config "' + $ConfigPath + '"'
            if (@($task.Actions).Count -ne 1 -or $task.Actions[0].Arguments.IndexOf($expected, [StringComparison]::OrdinalIgnoreCase) -lt 0 -or
                    $task.Actions[0].Execute -ne $VenvPython) {
                throw "Scheduled task $name belongs to a different deployment; it was preserved."
            }
        }
    }
}

Assert-NoReparse $ProjectRoot
Assert-NoReparse $InstanceRoot
Assert-DedicatedDeploymentDirectory $ProjectRoot
Assert-DedicatedDeploymentDirectory $InstanceRoot
if ($Action -eq 'Configure') {
    Assert-Administrator
    if (-not $BaseUrl) { throw 'Configure requires -BaseUrl https://your.real.domain' }
    if (-not $CaddyPath) { $CaddyPath = Join-Path $PSScriptRoot 'bin\caddy.exe' }
    if (Test-Path -LiteralPath $InstanceRoot) {
        if (@(Get-ChildItem -LiteralPath $InstanceRoot -Force).Count -ne 0) { throw 'Use an empty instance directory. Existing data is preserved.' }
    } else { [IO.Directory]::CreateDirectory($InstanceRoot) | Out-Null }
    Set-PrivateDirectoryAcl $InstanceRoot
    Invoke-Python $PythonPath @('-X', 'utf8', $Operations, 'configure', '--config', $ConfigPath,
        '--project', $ProjectRoot, '--caddy', ([IO.Path]::GetFullPath($CaddyPath)), '--base-url', $BaseUrl)
    exit 0
}

if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) { throw 'Run Configure first.' }
$Config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($Config.project_root -ne $ProjectRoot) { throw 'Run the script from the project recorded in instance.json.' }

if ($Action -eq 'Install') {
    Assert-Administrator
    Invoke-Python $PythonPath @('-c', 'import sys; assert sys.version_info[:2] == (3,12), "Python 3.12 is required"')
    Invoke-Python $PythonPath @('-X', 'utf8', $Operations, 'validate', '--config', $ConfigPath)
    $running = & $PythonPath -X utf8 $Operations status --config $ConfigPath | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or $running.website -or $running.caddy) { throw 'Stop this deployment before installing or updating dependencies.' }
    if (-not (Test-Path -LiteralPath $Config.caddy_path -PathType Leaf)) { throw 'Place the official native Caddy executable at the configured caddy_path first.' }
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        Invoke-Python $PythonPath @('-m', 'venv', (Join-Path $ProjectRoot '.venv'))
    }
    Invoke-Python $VenvPython @('-c', 'import sys; assert sys.version_info[:2] == (3,12), "Existing virtual environment must use Python 3.12"')
    Invoke-Python $VenvPython @('-m', 'pip', 'install', '-r', (Join-Path $ProjectRoot 'requirements-website.txt'))
    # This is a dedicated server checkout. The service can read code; only admins may update it.
    Set-PrivateDirectoryAcl $ProjectRoot $true
    Set-PrivateDirectoryAcl $InstanceRoot
    $env:SITE_BASE_URL = $Config.environment.SITE_BASE_URL
    $env:CADDY_DATA_DIR = Join-Path $InstanceRoot 'caddy-data'
    & $Config.caddy_path validate --config (Join-Path $InstanceRoot 'Caddyfile') --adapter caddyfile
    if ($LASTEXITCODE -ne 0) { throw 'Caddy configuration validation failed.' }
    Assert-OwnedTasks
    $roles = @('website', 'caddy')
    for ($index = 0; $index -lt $roles.Count; $index++) {
        $arguments = '-X utf8 "' + (Join-Path $PSScriptRoot 'supervisor.py') + '" --config "' + $ConfigPath + '" --role ' + $roles[$index]
        $taskAction = New-ScheduledTaskAction -Execute $VenvPython -Argument $arguments -WorkingDirectory $ProjectRoot
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -RestartCount 20 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName $TaskNames[$index] -Action $taskAction -Trigger $trigger -Principal $principal `
            -Settings $settings -Description 'Zhiju native Windows deployment; LOCAL SERVICE; controlled by deploy/windows/manage.ps1' -Force | Out-Null
    }
    Write-Output 'Dependencies installed and startup tasks registered. Run Start, then Check. No firewall rules were changed.'
    exit 0
}

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) { throw 'Run Install first.' }
Invoke-Python $VenvPython @('-X', 'utf8', $Operations, 'validate', '--config', $ConfigPath)

switch ($Action) {
    'Start' {
        Assert-Administrator
        Assert-OwnedTasks
        Invoke-Python $VenvPython @('-X', 'utf8', $Operations, 'prepare-start', '--config', $ConfigPath)
        foreach ($name in $TaskNames) { Start-OwnedTask $name }
        Write-Output 'Start requested. Use Check to verify both the process and website response.'
    }
    'Stop' {
        Assert-Administrator
        Invoke-Python $VenvPython @('-X', 'utf8', $Operations, 'stop', '--config', $ConfigPath)
    }
    'Check' {
        Assert-OwnedTasks
        foreach ($name in $TaskNames) {
            Get-ScheduledTask -TaskName $name | Select-Object TaskName, State
            Get-ScheduledTaskInfo -TaskName $name | Select-Object LastRunTime, LastTaskResult
        }
        Invoke-Python $VenvPython @('-X', 'utf8', $Operations, 'status', '--config', $ConfigPath)
        $running = & $VenvPython -X utf8 $Operations status --config $ConfigPath | ConvertFrom-Json
        if ($LASTEXITCODE -ne 0 -or -not $running.website -or -not $running.caddy) { throw 'Both website and Caddy supervisors must be running.' }
        $arguments = @('-X', 'utf8', $Operations, 'health', '--config', $ConfigPath)
        Invoke-Python $VenvPython $arguments
        if ($Public) { Invoke-Python $VenvPython ($arguments + '--public') }
    }
    'Backup' {
        Assert-Administrator
        Assert-OwnedTasks
        New-PrivateArchiveRoot $BackupDirectory
        $status = & $VenvPython -X utf8 $Operations status --config $ConfigPath | ConvertFrom-Json
        if ($LASTEXITCODE -ne 0) { throw 'Could not inspect process state.' }
        try {
            Invoke-Python $VenvPython @('-X', 'utf8', $Operations, 'stop', '--config', $ConfigPath)
            Invoke-Python $VenvPython @('-X', 'utf8', $Operations, 'backup', '--config', $ConfigPath, '--destination', $BackupDirectory)
        } finally {
            # Restore only the processes which were running before this backup.
            foreach ($role in @('website', 'caddy')) {
                if ($status.$role) {
                    $flag = Join-Path $InstanceRoot ('control\' + $role + '.stop')
                    Remove-Item -LiteralPath $flag -Force -ErrorAction SilentlyContinue
                    $name = if ($role -eq 'website') { 'Zhiju-Website' } else { 'Zhiju-Caddy' }
                    Start-OwnedTask $name
                }
            }
        }
    }
    'Restore' {
        Assert-Administrator
        if (-not $Snapshot -or -not $RestoreDirectory) { throw 'Restore requires -Snapshot and -RestoreDirectory (a NEW directory).' }
        Assert-NoReparse $RestoreDirectory
        # A private pre-existing parent protects restored documents from first creation.
        $parent = [IO.Directory]::GetParent([IO.Path]::GetFullPath($RestoreDirectory)).FullName
        New-PrivateArchiveRoot $parent
        Invoke-Python $VenvPython @('-X', 'utf8', $Operations, 'restore', '--config', $ConfigPath,
            '--snapshot', $Snapshot, '--destination', $RestoreDirectory)
        Write-Output 'Recovered into a new directory. Live data and task configuration were not changed.'
    }
    'Operator' {
        Assert-Administrator
        if (-not $Username) { throw 'Operator requires -Username. Password is requested privately by the account manager.' }
        Push-Location -LiteralPath $ProjectRoot
        try { Invoke-Python $VenvPython @('-X', 'utf8', '-m', 'website.manage', '--data-dir', $Config.environment.SITE_DATA_DIR, 'create-operator', $Username) }
        finally { Pop-Location }
    }
}
