# One command: builds everything and the customer installer  desktop\release\GSTR2Tally_Setup.exe
#   powershell -ExecutionPolicy Bypass -File desktop\build-exe.ps1
param([string]$BasePython = 'python', [string]$PrereqCache = 'D:\PRNPRINT\build\cache', [string]$InnoSetupCompiler = '', [switch]$SkipComponents)
. (Join-Path $PSScriptRoot 'tools\common.ps1')
$venv = Join-Path $PSScriptRoot '.buildvenv'
$python = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path $python)) {
    Invoke-Step 'Creating the build environment' { & $BasePython -m venv $venv }
    Invoke-Step 'Installing the pinned build packages' { & $python -m pip install -q --disable-pip-version-check -r (Join-Path $PSScriptRoot 'requirements-desktop.txt') }
}
if (-not $SkipComponents) {
    & (Join-Path $PSScriptRoot 'build-backend.ps1') -Python $python
    & (Join-Path $PSScriptRoot 'build-connector.ps1') -Python $python
    & (Join-Path $PSScriptRoot 'build-desktop.ps1') -Python $python
}
# Microsoft prerequisites (SQL Server Express, ODBC driver, VC runtime): bundled, so Setup needs no internet. Only Microsoft-signed files are accepted.
$prereq = Join-Path $PSScriptRoot 'prereq'
New-Item -ItemType Directory -Force $prereq | Out-Null
$urls = @{ 'SQLEXPR_x64_ENU.exe' = 'https://download.microsoft.com/download/3/8/d/38de7036-2433-4207-8eae-06e247e17b25/SQLEXPR_x64_ENU.exe'
           'msodbcsql.msi' = 'https://go.microsoft.com/fwlink/?linkid=2249006'; 'vc_redist.x64.exe' = 'https://aka.ms/vs/17/release/vc_redist.x64.exe' }
foreach ($name in $urls.Keys) {
    $file = Join-Path $prereq $name
    if (-not (Test-Path $file)) {
        $cached = Join-Path $PrereqCache $name
        if (Test-Path $cached) { Copy-Item $cached $file } else { Invoke-WebRequest -UseBasicParsing -Uri $urls[$name] -OutFile $file }
    }
    $signature = Get-AuthenticodeSignature $file
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') { throw "$name is not signed by Microsoft." }
}
# Nothing secret or development-only may be packaged.
$stage = Join-Path $PSScriptRoot 'stage'
$bad = Get-ChildItem $stage -Recurse -File | Where-Object { $_.Name -like '.env*' -or ($_.Extension -in '.log', '.sqlite3', '.pem', '.key' -and $_.Name -ne 'cacert.pem') }
if ($bad) { throw "Unexpected files in the package: $($bad.FullName -join ', ')" }
foreach ($required in 'Backend\GSTR2TallyBackend.exe', 'Connector\GSTR2TallyDesktopConnector.exe', 'Connector\release.json', 'Desktop\GSTR2TallyDesktop.exe', 'ui\index.html') {
    if (-not (Test-Path (Join-Path $stage $required))) { throw "Missing component: $required" }
}
if (-not $InnoSetupCompiler) {
    $InnoSetupCompiler = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $InnoSetupCompiler) { throw 'Inno Setup 6 (ISCC.exe) was not found.' }
$version = (& $python (Join-Path $PSScriptRoot 'tools\make_assets.py') | Select-Object -Last 1).Trim()
$release = Join-Path $PSScriptRoot 'release'
Invoke-Step 'Building the installer' { & $InnoSetupCompiler /Qp "/DAppVersion=$version" "/O$release" (Join-Path $PSScriptRoot 'installer.iss') }
$exe = Join-Path $release 'GSTR2Tally_Setup.exe'
"{0}  GSTR2Tally_Setup.exe" -f (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower() | Set-Content -Encoding ascii (Join-Path $release 'GSTR2Tally_Setup.sha256.txt')
Write-Host ("Installer: {0} ({1:N1} MB)" -f $exe, ((Get-Item $exe).Length / 1MB))
