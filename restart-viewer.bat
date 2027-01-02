@echo off
setlocal EnableExtensions DisableDelayedExpansion

set "VIEWER_RESTART_MODE=%~1"
if not defined VIEWER_RESTART_MODE set "VIEWER_RESTART_MODE=wait"
if not "%~2"=="" goto usage
if /i "%VIEWER_RESTART_MODE%"=="wait" goto run
if /i "%VIEWER_RESTART_MODE%"=="force" goto run

:usage
echo Usage: restart-viewer.bat [wait^|force]
echo   wait  Wait for running and queued work before restarting. ^(default^)
echo   force Restart immediately, interrupting active work.
exit /b 2

:run
set "VIEWER_RESTART_ROOT=%~dp0"
set "VIEWER_RESTART_SCRIPT=%~f0"
if not exist "%VIEWER_RESTART_ROOT%.venv\Scripts\python.exe" (
  echo Python virtual environment not found: "%VIEWER_RESTART_ROOT%.venv\Scripts\python.exe"
  exit /b 1
)
powershell.exe -NoLogo -NoProfile -NonInteractive -Command "$text = [IO.File]::ReadAllText($env:VIEWER_RESTART_SCRIPT); $marker = '# POW' + 'ERSHELL'; $index = $text.LastIndexOf($marker); if ($index -lt 0) { Write-Error 'Restart script is incomplete'; exit 1 }; & ([ScriptBlock]::Create($text.Substring($index + $marker.Length)))"
exit /b %errorlevel%

# POWERSHELL
$ErrorActionPreference = 'Stop'
$url = 'http://127.0.0.1:8765'
$python = (Resolve-Path (Join-Path $env:VIEWER_RESTART_ROOT '.venv\Scripts\python.exe')).Path

function Get-ViewerApi($path) {
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            return ,(Invoke-RestMethod -Uri "$url$path" -TimeoutSec 5)
        } catch {
            if ($attempt -eq 3) {
                throw "Cannot read $path from the viewer: $($_.Exception.Message)"
            }
            Start-Sleep -Seconds 1
        }
    }
}

function Get-Listeners {
    try {
        Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction Stop
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound,*') { throw }
    }
}

try {
    $listeners = @(Get-Listeners)
    if ($listeners.Count -gt 1) {
        throw 'Multiple processes are listening on port 8765; no process was stopped.'
    }
    $config = $null
    if ($listeners.Count -eq 1) {
        $listener = $listeners[0]
        if ($listener.LocalAddress -ne '127.0.0.1') {
            throw 'Port 8765 is not bound to the expected local viewer; no process was stopped.'
        }
        $serverPid = [int]$listener.OwningProcess
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$serverPid"
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($owner.ParentProcessId)" -ErrorAction SilentlyContinue
        if ($owner.Name -ine 'python.exe' -or
            $owner.CommandLine -notmatch '(^|\s)-m\s+history_option_data\.storage\.chain_server(\s|$)' -or
            ($owner.ExecutablePath -ine $python -and $parent.ExecutablePath -ine $python)) {
            throw 'Port 8765 is not owned by this repository''s viewer; no process was stopped.'
        }
        $config = Get-ViewerApi '/api/config'
        if ($config.service -ne 'option-chain-viewer') {
            throw 'The service on port 8765 is not the option-chain viewer; no process was stopped.'
        }
        foreach ($name in @('store', 'underlying', 'research_journal')) {
            if ([string]::IsNullOrWhiteSpace($config.$name)) {
                throw "The viewer did not report its $name path; no process was stopped."
            }
        }
        $calculationOwner = $null
        if ($null -ne $config.calculation_pid) {
            $calculationPid = 0
            if (-not [int]::TryParse([string]$config.calculation_pid, [ref]$calculationPid) -or $calculationPid -lt 1) {
                throw 'The viewer reported an invalid calculation process; no process was stopped.'
            }
            $calculationOwner = Get-CimInstance Win32_Process -Filter "ProcessId=$calculationPid"
            if ($calculationOwner -and ($calculationOwner.ParentProcessId -ne $serverPid -or
                $calculationOwner.Name -ine 'python.exe')) {
                throw 'The calculation process could not be verified; no process was stopped.'
            }
        }
        if ($env:VIEWER_RESTART_MODE -ieq 'force') {
            Write-Host 'Force restart: active downloads, backtests, and calculations may be interrupted.'
        } else {
            Write-Host 'Waiting for running downloads, backtests, and calculations. Press Ctrl+C to cancel.'
            do {
                $runs = Get-ViewerApi '/api/research-runs'
                $jobs = Get-ViewerApi '/api/jobs'
                $busyCalculations = 0
                if ($calculationOwner) {
                    $status = Get-ViewerApi '/api/calculation-status'
                    if (($status.active_requests -isnot [int] -and $status.active_requests -isnot [long]) -or
                        $status.active_requests -lt 0) {
                        throw 'The viewer returned an invalid calculation status; no process was stopped.'
                    }
                    $busyCalculations = $status.active_requests
                }
                if ($runs.runs -isnot [array] -or $jobs -isnot [array]) {
                    throw 'The viewer returned an invalid work status; no process was stopped.'
                }
                foreach ($run in $runs.runs) {
                    if ($run.worker_active -isnot [bool]) {
                        throw 'The viewer returned an invalid backtest status; no process was stopped.'
                    }
                }
                foreach ($job in $jobs) {
                    if ($job.state -notin @('queued', 'running', 'pause_requested', 'terminate_requested',
                                            'paused', 'completed', 'failed', 'terminated')) {
                        throw 'The viewer returned an invalid download status; no process was stopped.'
                    }
                }
                $busyRuns = @($runs.runs | Where-Object { $_.worker_active })
                $busyJobs = @($jobs | Where-Object {
                    $_.state -in @('queued', 'running', 'pause_requested', 'terminate_requested')
                })
                if ($busyRuns.Count -or $busyJobs.Count -or $busyCalculations) {
                    Start-Sleep -Seconds 5
                }
            } while ($busyRuns.Count -or $busyJobs.Count -or $busyCalculations)
        }
        $current = @(Get-Listeners)
        if ($current.Count -ne 1 -or $current[0].OwningProcess -ne $serverPid) {
            throw 'The viewer process changed while waiting; no process was stopped.'
        }
        $currentOwner = Get-CimInstance Win32_Process -Filter "ProcessId=$serverPid"
        if (-not $currentOwner -or $currentOwner.CreationDate -ne $owner.CreationDate) {
            throw 'The viewer process changed while waiting; no process was stopped.'
        }
        Stop-Process -Id $serverPid
        for ($attempt = 0; $attempt -lt 15; $attempt++) {
            $current = @(Get-Listeners)
            if ($current.Count -eq 0) { break }
            if ($current.Count -ne 1 -or $current[0].OwningProcess -ne $serverPid) {
                throw 'Another process took port 8765; no new viewer was started.'
            }
            Start-Sleep -Seconds 1
        }
        if (@(Get-Listeners).Count -ne 0) {
            throw 'The viewer did not release port 8765.'
        }
        if ($calculationOwner) {
            for ($attempt = 0; $attempt -lt 60; $attempt++) {
                $currentWorker = Get-CimInstance Win32_Process -Filter "ProcessId=$calculationPid"
                if (-not $currentWorker -or $currentWorker.CreationDate -ne $calculationOwner.CreationDate) {
                    break
                }
                Start-Sleep -Seconds 1
            }
            if ($currentWorker -and $currentWorker.CreationDate -eq $calculationOwner.CreationDate) {
                throw 'The calculation process did not stop; no new viewer was started.'
            }
        }
    } else {
        Write-Host 'No viewer is running; starting one with the default data paths.'
    }

    $arguments = @('-m', 'history_option_data.storage.chain_server', '--no-browser')
    if ($config) {
        foreach ($name in @('store', 'underlying', 'research_journal')) {
            $option = '--' + $name.Replace('_', '-')
            $arguments += @($option, ([char]34 + $config.$name + [char]34))
        }
    }
    $started = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $env:VIEWER_RESTART_ROOT -WindowStyle Minimized -PassThru
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        try {
            $newConfig = Invoke-RestMethod -Uri "$url/api/config" -TimeoutSec 2
            $newListeners = @(Get-Listeners)
            if ($newConfig.service -eq 'option-chain-viewer' -and $newListeners.Count -eq 1) {
                $newOwner = Get-CimInstance Win32_Process -Filter "ProcessId=$($newListeners[0].OwningProcess)"
                if ($newOwner.ProcessId -ne $started.Id -and $newOwner.ParentProcessId -ne $started.Id) {
                    throw 'Another process is using port 8765.'
                }
                foreach ($name in @('store', 'underlying', 'research_journal')) {
                    if ($config -and $newConfig.$name -ne $config.$name) {
                        throw "The restarted viewer reported a different $name path."
                    }
                }
                Write-Host "Viewer ready at $url/"
                exit 0
            }
        } catch {
            if ($_.Exception.Message -like 'Another process*' -or
                $_.Exception.Message -like 'The restarted viewer*') {
                throw
            }
        }
        Start-Sleep -Seconds 1
    }
    throw 'The viewer did not become ready. Check its minimized console for errors.'
} catch {
    [Console]::Error.WriteLine("Restart failed: $($_.Exception.Message)")
    exit 1
}
