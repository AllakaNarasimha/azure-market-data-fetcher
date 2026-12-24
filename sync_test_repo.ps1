$source = "D:\NS\test_repo"

$oneDrive = $env:OneDriveCommercial

if (-not $oneDrive) {
    Write-Error "OneDrive for work is not configured."
    exit 1
}

$destination = Join-Path $oneDrive "test_repo"

if (-not (Test-Path $source)) {
    Write-Error "Source folder not found."
    exit 1
}

$excludeDirs = @(
    ".git"
    ".venv"
    ".python_packages"
    "__pycache__"
    ".pytest_cache"
    ".copilot-tracking"
    ".azure-personal"   
    "node_modules"
)

$excludeFiles = @(
    ".env"
    ".env.*"
    "*.tmp"
    "*.pyc"
    "*.pyo"
)

robocopy $source $destination `
    /E `
    /R:2 `
    /W:2 `
    /XD $excludeDirs `
    /XF $excludeFiles

if ($LASTEXITCODE -ge 8) {
    Write-Error "Synchronization failed."
    exit 1
}

Write-Host "Synchronization completed."