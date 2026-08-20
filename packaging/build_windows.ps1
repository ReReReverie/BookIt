<##
.SYNOPSIS
    Build and stage the portable Windows one-folder application.

.DESCRIPTION
    This script creates a project-owned packaging virtual environment when
    needed, collects exact dependency license files, builds the live app.py
    entry point with PyInstaller, and copies the finished directory to the
    sibling outputs directory. It never downloads or bundles Poppler.
#>

[CmdletBinding()]
param(
    [string]$PythonExecutable = "python",
    [string]$OutputRoot = "",
    [switch]$SkipInstall,
    [switch]$ForceOutput
)

$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$packagingRoot = Join-Path $projectRoot "packaging"
$venvRoot = Join-Path $packagingRoot ".venv"
$venvPython = Join-Path $venvRoot "Scripts\python.exe"
$workRoot = Join-Path $packagingRoot ".work"
$distRoot = Join-Path $packagingRoot "dist"
$licenseRoot = Join-Path $packagingRoot "licenses"
$specPath = Join-Path $packagingRoot "pdf_to_epub_converter.spec"

if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
    $projectParent = Split-Path -Parent $projectRoot
    $OutputRoot = Join-Path $projectParent "outputs"
}
$OutputRoot = (Resolve-Path (New-Item -ItemType Directory -Force -Path $OutputRoot)).Path
$deliveryDirectory = Join-Path $OutputRoot "PDF_to_EPUB_Converter_Windows_x64"

if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "Creating isolated packaging environment at $venvRoot"
    & $PythonExecutable -m venv $venvRoot
    if ($LASTEXITCODE -ne 0) { throw "Could not create the packaging virtual environment." }
}

if (-not $SkipInstall) {
    Write-Host "Installing project development and packaging dependencies"
    & $venvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "Could not upgrade pip in the packaging environment." }
    & $venvPython -m pip install --upgrade -e "${projectRoot}[dev,packaging]"
    if ($LASTEXITCODE -ne 0) { throw "Could not install the project packaging extras." }
}

if (Test-Path -LiteralPath $licenseRoot) {
    Remove-Item -LiteralPath $licenseRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $licenseRoot | Out-Null
Write-Host "Collecting exact dependency licenses"
& $venvPython (Join-Path $packagingRoot "collect_licenses.py") --destination $licenseRoot --clean
if ($LASTEXITCODE -ne 0) { throw "License collection failed." }

if (Test-Path -LiteralPath $workRoot) {
    Remove-Item -LiteralPath $workRoot -Recurse -Force
}
if (Test-Path -LiteralPath $distRoot) {
    Remove-Item -LiteralPath $distRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $workRoot,$distRoot | Out-Null
$previousPythonIoEncoding = $env:PYTHONIOENCODING
$env:PYTHONIOENCODING = "utf-8"
try {
    & $venvPython -m pip inspect | Out-File -LiteralPath (Join-Path $workRoot "pip-inspect.json") -Encoding utf8
    if ($LASTEXITCODE -ne 0) { throw "Could not record pip inspection data." }
    & $venvPython -m pip list --format=freeze | Out-File -LiteralPath (Join-Path $workRoot "requirements-resolved.txt") -Encoding utf8
    if ($LASTEXITCODE -ne 0) { throw "Could not record resolved dependency versions." }
}
finally {
    $env:PYTHONIOENCODING = $previousPythonIoEncoding
}

Write-Host "Building one-folder executable"
& $venvPython -m PyInstaller --noconfirm --clean --distpath $distRoot --workpath (Join-Path $workRoot "pyinstaller") $specPath
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

$builtDirectory = Join-Path $distRoot "PDF_to_EPUB_Converter"
if (-not (Test-Path -LiteralPath (Join-Path $builtDirectory "PDF_to_EPUB_Converter.exe"))) {
    throw "The expected portable executable was not produced: $builtDirectory"
}
if (Test-Path -LiteralPath $deliveryDirectory) {
    if (-not $ForceOutput) {
        throw "Output already exists. Re-run with -ForceOutput only for this named release directory: $deliveryDirectory"
    }
    Remove-Item -LiteralPath $deliveryDirectory -Recurse -Force
}
Copy-Item -LiteralPath $builtDirectory -Destination $deliveryDirectory -Recurse

$unexpectedBooks = Get-ChildItem -LiteralPath $deliveryDirectory -Recurse -File |
    Where-Object { $_.Extension -in @(".pdf", ".epub") }
if ($unexpectedBooks) {
    throw "A source PDF or generated EPUB was found in the portable bundle: $($unexpectedBooks[0].FullName)"
}

$bundleAuditResult = Join-Path $OutputRoot "packaged_bundle_audit.json"
Write-Host "Auditing the selective PySide6 bundle (400 MiB ceiling)"
& $venvPython (Join-Path $packagingRoot "audit_bundle.py") `
    --bundle $deliveryDirectory `
    --result $bundleAuditResult `
    --max-size-mib 400
$bundleAuditExitCode = $LASTEXITCODE
if (-not (Test-Path -LiteralPath $bundleAuditResult -PathType Leaf)) {
    throw "The bundle audit did not write its diagnostic report: $bundleAuditResult"
}
if ($bundleAuditExitCode -ne 0) {
    throw "The packaged bundle audit failed (exit code $bundleAuditExitCode). See $bundleAuditResult"
}

$portableZip = "$deliveryDirectory.zip"
if (Test-Path -LiteralPath $portableZip) {
    Remove-Item -LiteralPath $portableZip -Force
}
Compress-Archive -LiteralPath $deliveryDirectory -DestinationPath $portableZip -CompressionLevel Optimal

$smokeDirectory = Join-Path $workRoot "smoke"
$smokeLocalAppData = Join-Path $smokeDirectory "localappdata"
New-Item -ItemType Directory -Force -Path $smokeDirectory | Out-Null
Write-Host "Running packaged isolated smoke test"
& $venvPython (Join-Path $packagingRoot "smoke_test.py") `
    --executable (Join-Path $deliveryDirectory "PDF_to_EPUB_Converter.exe") `
    --working-directory $smokeDirectory `
    --local-app-data $smokeLocalAppData `
    --result (Join-Path $OutputRoot "packaged_smoke_test.json")
if ($LASTEXITCODE -ne 0) { throw "Packaged smoke test failed." }

Write-Host "Creating source snapshot"
& $venvPython (Join-Path $packagingRoot "create_source_snapshot.py") `
    --output (Join-Path $OutputRoot "pdf_to_epub_converter_source.zip")
if ($LASTEXITCODE -ne 0) { throw "Source snapshot creation failed." }

Write-Host "Portable build staged at $deliveryDirectory"
