$ErrorActionPreference = "Stop"
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    python -m venv (Join-Path $PSScriptRoot ".venv")
}

& $py -m pip install --quiet -r (Join-Path $PSScriptRoot "requirements.txt")
& $py -m uvicorn app.main:app --reload --port 8000
