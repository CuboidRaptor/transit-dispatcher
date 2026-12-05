$ErrorActionPreference = "Stop"

$projectRoot = $PSScriptRoot
$python = Get-Command py -ErrorAction SilentlyContinue
if (-not $python) {
    throw "Python Launcher (py) was not found. Install Python 3.10 or newer and try again."
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "npm was not found. Install Node.js 18 or newer and try again."
}

$venvPython = Join-Path $projectRoot "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating the backend virtual environment..."
    & py -m venv (Join-Path $projectRoot "backend\.venv")
    if ($LASTEXITCODE -ne 0) { throw "Could not create the Python virtual environment." }
}

Write-Host "Installing backend dependencies..."
& $venvPython -m pip install -r (Join-Path $projectRoot "backend\requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Could not install backend dependencies." }

Write-Host "Installing root development dependencies..."
Push-Location $projectRoot
try {
    & npm install
    if ($LASTEXITCODE -ne 0) { throw "Could not install root npm dependencies." }

    Write-Host "Installing frontend dependencies..."
    & npm --prefix frontend install
    if ($LASTEXITCODE -ne 0) { throw "Could not install frontend dependencies." }
}
finally {
    Pop-Location
}

Write-Host ""
Write-Host "Setup is complete. Start the app with: npm run dev"
