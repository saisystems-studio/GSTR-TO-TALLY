# Packages the local Django backend: stage\Backend\GSTR2TallyBackend.exe
param([string]$Python = (Join-Path $PSScriptRoot '.buildvenv\Scripts\python.exe'))
. (Join-Path $PSScriptRoot 'tools\common.ps1')
Invoke-Step 'Preparing version information' { & $Python (Join-Path $PSScriptRoot 'tools\make_assets.py') }
Invoke-Step 'Staging the backend sources' { & $Python (Join-Path $PSScriptRoot 'tools\stage_backend.py') (Join-Path $PSScriptRoot '..\backend') (Join-Path $PSScriptRoot 'build\backend-src') }
Invoke-PyInstaller 'backend'
