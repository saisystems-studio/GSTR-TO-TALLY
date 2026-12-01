# Builds the bundled React UI (stage\ui) and the desktop window (stage\Desktop\GSTR2TallyDesktop.exe)
param([string]$Python = (Join-Path $PSScriptRoot '.buildvenv\Scripts\python.exe'))
. (Join-Path $PSScriptRoot 'tools\common.ps1')
$ui = Join-Path $PSScriptRoot 'stage\ui'
Push-Location (Join-Path $PSScriptRoot '..\frontend')
try {
    if (-not (Test-Path 'node_modules\vite')) { Invoke-Step 'Installing the locked frontend packages' { & npm.cmd ci --no-audit --no-fund } }
    Invoke-Step 'Building the user interface' { & node.exe 'node_modules\vite\bin\vite.js' build --mode desktoplocal --base ./ --outDir $ui --emptyOutDir }
} finally { Pop-Location }
Invoke-Step 'Preparing the offline user interface' { & $Python (Join-Path $PSScriptRoot 'tools\prepare_ui.py') $ui (Join-Path $PSScriptRoot 'assets\fonts') }
Invoke-Step 'Preparing version information' { & $Python (Join-Path $PSScriptRoot 'tools\make_assets.py') }
Invoke-PyInstaller 'desktop'
