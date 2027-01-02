import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT / "restart-viewer.bat"
POWERSHELL = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(sys.platform != "win32" or not POWERSHELL, reason="Windows PowerShell required")

MOCKS = r"""
$script:phase = if ($env:RESTART_TEST_SCENARIO -eq 'absent') { 'absent' } else { 'old' }
$script:jobChecks = 0
$script:runChecks = 0
$script:calculationChecks = 0
$script:workerChecks = 0
function Resolve-Path {
    param($Path)
    [pscustomobject]@{ Path = 'C:\repo\.venv\Scripts\python.exe' }
}
function Get-NetTCPConnection {
    [CmdletBinding()]
    param($LocalPort, $State)
    if ($script:phase -eq 'old') {
        [pscustomobject]@{ LocalAddress = '127.0.0.1'; OwningProcess = 4321 }
    } elseif ($script:phase -eq 'started') {
        [pscustomobject]@{ LocalAddress = '127.0.0.1'; OwningProcess = 5001 }
    }
}
function Get-CimInstance {
    [CmdletBinding()]
    param($ClassName, $Filter)
    if ($Filter -eq 'ProcessId=4321') {
        $command = if ($env:RESTART_TEST_SCENARIO -eq 'foreign') { 'python.exe -m other.server' }
                   else { 'python.exe -m history_option_data.storage.chain_server --no-browser' }
        [pscustomobject]@{ ProcessId = 4321; ParentProcessId = 4000; Name = 'python.exe';
            ExecutablePath = 'C:\Python313\python.exe'; CommandLine = $command; CreationDate = 'original' }
    } elseif ($Filter -eq 'ProcessId=4000') {
        [pscustomobject]@{ ExecutablePath = 'C:\repo\.venv\Scripts\python.exe' }
    } elseif ($Filter -eq 'ProcessId=5001') {
        [pscustomobject]@{ ProcessId = 5001; ParentProcessId = 5000 }
    } elseif ($Filter -eq 'ProcessId=6000') {
        if ($script:phase -eq 'stopped') {
            $script:workerChecks++
            if ($script:workerChecks -gt 1 -and $env:RESTART_TEST_SCENARIO -ne 'calc-stuck') { return }
        }
        $parent = if ($env:RESTART_TEST_SCENARIO -eq 'calc-foreign') { 9999 } else { 4321 }
        [pscustomobject]@{ ProcessId = 6000; ParentProcessId = $parent; Name = 'python.exe';
            CreationDate = 'worker-original' }
    }
}
function Invoke-RestMethod {
    [CmdletBinding()]
    param($Uri, $TimeoutSec)
    if ($Uri.EndsWith('/api/config')) {
        $store = if ($script:phase -eq 'started' -and $env:RESTART_TEST_SCENARIO -eq 'changed') {
            'C:\different'
        } else { 'C:\data folder\options' }
        $worker = if ($env:RESTART_TEST_SCENARIO -like 'calc-*') { 6000 } else { $null }
        return [pscustomobject]@{ service = 'option-chain-viewer'; store = $store; calculation_pid = $worker;
            underlying = 'C:\data folder\history'; research_journal = 'C:\data folder\journal.sqlite' }
    }
    if ($Uri.EndsWith('/api/calculation-status')) {
        Write-Host 'MOCK CALCULATIONS'
        if ($env:RESTART_TEST_SCENARIO -eq 'calc-invalid') {
            return [pscustomobject]@{ active_requests = 'unknown' }
        }
        $script:calculationChecks++
        $active = if ($env:RESTART_TEST_SCENARIO -eq 'calc-busy' -and $script:calculationChecks -eq 1) { 1 } else { 0 }
        return [pscustomobject]@{ active_requests = $active }
    }
    if ($Uri.EndsWith('/api/research-runs')) {
        Write-Host 'MOCK RUNS'
        if ($env:RESTART_TEST_SCENARIO -eq 'unavailable') { throw 'service unavailable' }
        $script:runChecks++
        if ($env:RESTART_TEST_SCENARIO -eq 'runbusy' -and $script:runChecks -eq 1) {
            return [pscustomobject]@{ runs = @([pscustomobject]@{ worker_active = $true }) }
        }
        if ($env:RESTART_TEST_SCENARIO -eq 'invalid-run') {
            return [pscustomobject]@{ runs = @([pscustomobject]@{ state = 'running' }) }
        }
        return [pscustomobject]@{ runs = @() }
    }
    if ($Uri.EndsWith('/api/jobs')) {
        Write-Host 'MOCK JOBS'
        $script:jobChecks++
        if ($env:RESTART_TEST_SCENARIO -eq 'invalid') { return 'invalid' }
        if ($env:RESTART_TEST_SCENARIO -eq 'invalid-job') {
            return ,@([pscustomobject]@{ id = 1 })
        }
        if ($env:RESTART_TEST_SCENARIO -eq 'busy' -and $script:jobChecks -eq 1) {
            return ,@([pscustomobject]@{ state = 'running' })
        }
        if ($env:RESTART_TEST_SCENARIO -eq 'paused') {
            return ,@([pscustomobject]@{ state = 'paused' })
        }
        return ,@()
    }
    throw "Unexpected API request $Uri"
}
function Stop-Process {
    [CmdletBinding()]
    param($Id)
    Write-Host "MOCK STOP $Id"
    $script:phase = 'stopped'
}
function Start-Process {
    [CmdletBinding()]
    param($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle, [switch]$PassThru)
    Write-Host ('MOCK START ' + ($ArgumentList -join '|'))
    $script:phase = 'started'
    [pscustomobject]@{ Id = 5000 }
}
function Start-Sleep {
    [CmdletBinding()]
    param($Seconds)
    Write-Host "MOCK SLEEP $Seconds"
}
"""


def _run_script(mode, scenario):
    source = BATCH.read_text(encoding="utf-8").split("# POWERSHELL\n", 1)[1]
    env = {**os.environ, "VIEWER_RESTART_ROOT": r"C:\repo", "VIEWER_RESTART_MODE": mode,
           "RESTART_TEST_SCENARIO": scenario}
    return subprocess.run(
        [POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
         "$script = [Console]::In.ReadToEnd(); & ([ScriptBlock]::Create($script))"],
        input=MOCKS + "\n" + source, capture_output=True, text=True, env=env, timeout=30, check=False,
    )


def test_wait_waits_for_active_work_and_preserves_viewer_paths():
    result = _run_script("wait", "busy")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("MOCK JOBS") == 2
    assert result.stdout.index("MOCK SLEEP 5") < result.stdout.index("MOCK STOP 4321")
    assert '--store|"C:\\data folder\\options"' in result.stdout
    assert '--research-journal|"C:\\data folder\\journal.sqlite"' in result.stdout
    assert "Viewer ready" in result.stdout


def test_wait_does_not_block_on_paused_downloads():
    result = _run_script("wait", "paused")
    assert result.returncode == 0, result.stderr
    assert "MOCK SLEEP 5" not in result.stdout
    assert "MOCK STOP 4321" in result.stdout


def test_wait_waits_for_active_backtests():
    result = _run_script("wait", "runbusy")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("MOCK RUNS") == 2
    assert result.stdout.index("MOCK SLEEP 5") < result.stdout.index("MOCK STOP 4321")


def test_wait_waits_for_calculations_and_the_worker_process():
    result = _run_script("wait", "calc-busy")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("MOCK CALCULATIONS") == 2
    assert result.stdout.index("MOCK SLEEP 5") < result.stdout.index("MOCK STOP 4321")
    assert result.stdout.index("MOCK SLEEP 1") > result.stdout.index("MOCK STOP 4321")
    assert result.stdout.index("MOCK SLEEP 1") < result.stdout.index("MOCK START")


@pytest.mark.parametrize("scenario", ["calc-invalid", "calc-foreign"])
def test_invalid_calculation_status_or_owner_is_not_stopped(scenario):
    result = _run_script("wait", scenario)
    assert result.returncode != 0
    assert "MOCK STOP" not in result.stdout
    assert "MOCK START" not in result.stdout


def test_restart_does_not_start_a_new_viewer_if_calculation_worker_remains():
    result = _run_script("force", "calc-stuck")
    assert result.returncode != 0
    assert "MOCK STOP 4321" in result.stdout
    assert "MOCK START" not in result.stdout
    assert "calculation process did not stop" in result.stderr


def test_force_skips_waiting_and_stops_only_the_verified_pid():
    result = _run_script("force", "busy")
    assert result.returncode == 0, result.stderr
    assert "MOCK JOBS" not in result.stdout
    assert "MOCK RUNS" not in result.stdout
    assert "MOCK STOP 4321" in result.stdout
    assert "may be interrupted" in result.stdout


@pytest.mark.parametrize("scenario", ["foreign", "invalid", "invalid-run", "invalid-job", "unavailable"])
def test_unsafe_process_or_unknown_work_status_is_not_stopped(scenario):
    result = _run_script("wait", scenario)
    assert result.returncode != 0
    assert "MOCK STOP" not in result.stdout
    assert "MOCK START" not in result.stdout
    assert "Restart failed" in result.stderr


def test_start_without_existing_server_uses_default_paths():
    result = _run_script("wait", "absent")
    assert result.returncode == 0, result.stderr
    assert "MOCK STOP" not in result.stdout
    assert "--store" not in result.stdout
    assert "Viewer ready" in result.stdout


def test_changed_data_path_is_reported_as_a_failure():
    result = _run_script("wait", "changed")
    assert result.returncode != 0
    assert "different store path" in result.stderr
    assert "Viewer ready" not in result.stdout


@pytest.mark.parametrize(("argument", "mode"), [("", "wait"), ("FORCE", "FORCE"), ("WAIT", "WAIT")])
def test_batch_dispatches_mode_to_embedded_powershell(tmp_path, argument, mode):
    wrapper = BATCH.read_text(encoding="utf-8").split("# POWERSHELL\n", 1)[0]
    batch = tmp_path / "restart-viewer.bat"
    batch.write_text(
        wrapper + '# POWERSHELL\nWrite-Host "MOCK BATCH MODE $env:VIEWER_RESTART_MODE"\nexit 0\n',
        encoding="utf-8",
    )
    python = tmp_path / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    command = ["cmd.exe", "/d", "/c", batch.name]
    if argument:
        command.append(argument)
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
    assert f"MOCK BATCH MODE {mode}" in result.stdout


def test_invalid_batch_argument_prints_usage_without_starting():
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", str(BATCH), "invalid"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    assert result.returncode == 2
    assert "Usage:" in result.stdout
