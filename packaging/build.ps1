# Builds the distributable Windows app (CPU).
#   default : thin installer (~55 MB) - the app downloads the model on first launch
#   -Full   : bundles the ~600 MB weights for offline-only installs
#
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Full
param([switch]$Full)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "venv not found: $py" }

& $py -m PyInstaller --version
if ($LASTEXITCODE -ne 0) {
    throw 'Install desktop dependencies with .venv\Scripts\python.exe -m pip install -r requirements-desktop.txt'
}

$suffix = if ($Full) { '-full' } else { '' }
$bundleSource = Join-Path $root 'models\bundle'
if ($Full) {
    & $py -c "import sys; from pathlib import Path; from app.download import bundle_ready; sys.exit(0 if bundle_ready(Path(sys.argv[1]), 'fp32') else 'Missing or incomplete fp32 model bundle')" $bundleSource
    if ($LASTEXITCODE -ne 0) { throw "A complete fp32 model bundle is required at $bundleSource" }
}

Write-Host '== cleaning =='
Remove-Item build, dist -Recurse -Force -ErrorAction SilentlyContinue

Write-Host '== freezing (PyInstaller) =='
& $py -m PyInstaller packaging\vieneu.spec --noconfirm --distpath dist --workpath build
if ($LASTEXITCODE -ne 0 -or -not (Test-Path 'dist\VieNeuTTS\VieNeuTTS.exe' -PathType Leaf)) {
    throw 'PyInstaller did not produce dist\VieNeuTTS\VieNeuTTS.exe'
}

Write-Host '== checking Japanese runtime dependencies =='
& '.\dist\VieNeuTTS\VieNeuTTS.exe' --check-japanese
if ($LASTEXITCODE -ne 0) { throw 'The packaged Japanese runtime is incomplete' }

$staticSource = Join-Path $root 'app\static'
$staticBundle = Join-Path $root 'dist\VieNeuTTS\_internal\app\static'
foreach ($asset in (Get-ChildItem -LiteralPath $staticSource -Recurse -File)) {
    $relativePath = $asset.FullName.Substring($staticSource.Length + 1)
    if (-not (Test-Path -LiteralPath (Join-Path $staticBundle $relativePath) -PathType Leaf)) {
        throw "Missing packaged UI asset: $relativePath"
    }
}

if ($Full) {
    Write-Host '== copying offline model bundle (~600 MB) =='
    $dest = Join-Path $root 'dist\VieNeuTTS\models\bundle'
    New-Item -ItemType Directory -Force $dest | Out-Null
    robocopy $bundleSource $dest /E /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }

    # Check the copy against the source manifest before recording a new one.
    & $py -c "import sys; from pathlib import Path; from app.download import bundle_ready; sys.exit(0 if bundle_ready(Path(sys.argv[1]), 'fp32') else 'Missing or incomplete copied fp32 model bundle')" $dest
    if ($LASTEXITCODE -ne 0) { throw "The copied model bundle is incomplete: $dest" }

    # A manifest is what lets the app tell a complete bundle from a truncated
    # one; without it a corrupt copy would fail at inference time instead.
    Write-Host '== recording model manifest =='
    & $py -c "import sys; from pathlib import Path; from app.download import write_manifest; write_manifest(Path(sys.argv[1]))" $dest
    if ($LASTEXITCODE -ne 0) { throw 'could not write the model manifest' }
} else {
    Write-Host '== thin build: the model is downloaded on first launch =='
}

Write-Host '== zipping =='
New-Item -ItemType Directory -Force (Join-Path $root 'release') | Out-Null
$zip = Join-Path $root "release\VieNeuTTS-win64-cpu$suffix.zip"
Remove-Item $zip -Force -ErrorAction SilentlyContinue
Compress-Archive -Path (Join-Path $root 'dist\VieNeuTTS\*') -DestinationPath $zip -CompressionLevel Optimal

Write-Host '== building installer =='
$iscc = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($iscc) {
    $installerBase = "VieNeuTTS-Setup-1.0.0$suffix"
    & $iscc "/DSourceDir=$root\dist\VieNeuTTS" "/DOutBase=$installerBase" packaging\installer.iss | Select-Object -Last 3
    if ($LASTEXITCODE -ne 0) { throw "ISCC failed ($LASTEXITCODE)" }
    $installer = Get-Item -LiteralPath (Join-Path $root "release\$installerBase.exe")
    $installerMiB = [math]::Round($installer.Length / 1MB, 2)
    Write-Host "== installer: release\$($installer.Name) ($installerMiB MiB) =="
} else {
    Write-Warning 'Inno Setup not found - skipping installer, zip only (see packaging\installer.iss)'
}

$folderMb = [math]::Round((Get-ChildItem (Join-Path $root 'dist\VieNeuTTS') -Recurse -File | Measure-Object Length -Sum).Sum / 1MB)
$zipMb = [math]::Round((Get-Item $zip).Length / 1MB)
Write-Host "== done: dist\VieNeuTTS ($folderMb MB) -> release\$(Split-Path $zip -Leaf) ($zipMb MB) =="
