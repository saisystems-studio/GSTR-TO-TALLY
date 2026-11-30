# Developer only, one command: .\run-dev-connector.ps1
# Runs the connector FROM SOURCE against the LOCAL backend (never production). Idempotent; never kills or edits an installed connector.
param(
    [string]$Backend = 'http://127.0.0.1:8000',
    [string]$Web = 'http://127.0.0.1:5173/login',
    [string]$PythonExe = (Join-Path $PSScriptRoot '..\backend\.venv\Scripts\pythonw.exe')
)
if (-not (Test-Path $PythonExe)) { $PythonExe = (Join-Path $PSScriptRoot '..\backend\.venv\Scripts\python.exe') }
try {
    $h = Invoke-RestMethod -Uri 'http://127.0.0.1:47831/health' -TimeoutSec 2
    $o = $h.server.origin
    if ($o -eq $Backend) { Write-Host "Dev connector already running for $Backend."; exit 0 }
    Write-Host "Port 47831 is held by a Connector for '$o' (installed/production or another build). Stop it first (Task Manager > GSTR2TallyConnector); it is NOT touched by this script." -ForegroundColor Yellow
    exit 1
} catch { }
$env:GSTR_CONNECTOR_DEV_ORIGIN = $Backend
$env:GSTR_CONNECTOR_DEV_WEB_URL = $Web
Start-Process -FilePath $PythonExe -ArgumentList ('"' + (Join-Path $PSScriptRoot 'tally_local_agent.py') + '"') -WindowStyle Hidden
Start-Sleep 3
try { Invoke-RestMethod -Uri 'http://127.0.0.1:47831/health' -TimeoutSec 3 | ConvertTo-Json -Depth 4 } catch { Write-Host 'Dev connector did not answer /health; see %LOCALAPPDATA%\GSTR2TallyConnector\connector.log' -ForegroundColor Red; exit 1 }
