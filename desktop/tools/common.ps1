$ErrorActionPreference = 'Stop'
function Invoke-Step([string]$Title, [scriptblock]$Action) {
    Write-Host "== $Title"
    $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'   # native tools write progress to stderr; the exit code decides
    try { $global:LASTEXITCODE = 0; & $Action; $code = $global:LASTEXITCODE } finally { $ErrorActionPreference = $previous }
    if ($code) { throw "$Title failed (exit code $code)." }
}
function Invoke-PyInstaller([string]$Name) {
    $root = Split-Path -Parent $PSScriptRoot
    Invoke-Step "Packaging $Name" { & $Python -m PyInstaller --noconfirm --clean --log-level WARN --distpath (Join-Path $root 'stage') --workpath (Join-Path $root "build\pyi-$Name") (Join-Path $root "specs\$Name.spec") }
}
