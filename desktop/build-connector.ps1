# Packages the existing Connector for the Desktop edition: stage\Connector\GSTR2TallyDesktopConnector.exe
# (local-tally-agent\build-exe.ps1 still builds the web Connector; it is not used or changed here.)
param([string]$Python = (Join-Path $PSScriptRoot '.buildvenv\Scripts\python.exe'))
. (Join-Path $PSScriptRoot 'tools\common.ps1')
Invoke-Step 'Preparing version information' { & $Python (Join-Path $PSScriptRoot 'tools\make_assets.py') }
Invoke-PyInstaller 'connector'
[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'stage\Connector\release.json'), '{"origin": "http://127.0.0.1:47840"}')
