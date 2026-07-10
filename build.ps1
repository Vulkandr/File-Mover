# File Mover - build script
#
# Produces BOTH distributables in one go:
#   1. Installer_Output\v<version>\FM_Portable_v<version>.exe   (single-file, no install)
#   2. Installer_Output\v<version>\FM_Setup_v<version>.exe      (proper Windows installer)
#
# Usage:
#   .\build.ps1
#
# If Inno Setup is installed somewhere other than the default location, pass its path:
#   .\build.ps1 -InnoCompiler "D:\Some\Other\Path\ISCC.exe"
#
# Note: this builds PyInstaller twice - once as --onefile (for the portable download,
# kept as a true single file) and once as --onedir (bundled into the installer). The
# installer already produces multiple files on disk once installed (totally normal for
# Windows apps), so using --onedir there avoids PyInstaller's onefile temp-extraction
# bug entirely for anyone using the installed version.

param(
    [string]$InnoCompiler = "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
)

$ErrorActionPreference = "Stop"

# ---------------------------------------------------------------------------
# Anchor everything to this script's folder, so it works from any working dir.
# NOTE: --add-data source paths must be ABSOLUTE. Because we pass --specpath "build",
# PyInstaller resolves relative data paths against the spec folder, not this folder,
# which would make it look for build\version.txt and fail.
# ---------------------------------------------------------------------------
$root = $PSScriptRoot
if (-not $root) { $root = (Get-Location).Path }
Set-Location $root
$versionTxt = Join-Path $root "version.txt"

# ---------------------------------------------------------------------------
# Read version from version.txt (single source of truth)
# ---------------------------------------------------------------------------
$version = (Get-Content $versionTxt -Raw).Trim()
Write-Host "`nBuilding File Mover v$version`n" -ForegroundColor Cyan

# ---------------------------------------------------------------------------
# Locate the sv_ttk package (needed for --add-data)
# ---------------------------------------------------------------------------
$svTtkPath = (python -c "import sv_ttk, os; print(os.path.dirname(sv_ttk.__file__))").Trim()
if (-not $svTtkPath -or -not (Test-Path $svTtkPath)) {
    Write-Error "Could not locate the sv_ttk package. Is it installed? (pip install sv-ttk pywinstyles send2trash)"
    exit 1
}

# Verify the other runtime deps are importable before wasting time on a build
python -c "import pywinstyles, send2trash" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Error "Missing pywinstyles and/or send2trash. Run: python -m pip install sv-ttk pywinstyles send2trash"
    exit 1
}

# Icon is optional - build works fine without one
$iconArgs = @()
if (Test-Path "app_icon.ico") {
    $iconPath = Join-Path $root "app_icon.ico"
    $iconArgs = @("--icon=$iconPath", "--add-data", "$iconPath;.")
} else {
    Write-Host "No app_icon.ico found - building without a custom icon." -ForegroundColor Yellow
}

# ---------------------------------------------------------------------------
# Step 1: Build the portable exe with PyInstaller (--onefile)
# ---------------------------------------------------------------------------
Write-Host "Step 1/3: Building portable exe (--onefile)..." -ForegroundColor Cyan

pyinstaller --onefile --windowed --noupx --noconfirm --name "FileMover" `
    --distpath "dist\portable" `
    --workpath "build\portable" `
    --specpath "build" `
    --add-data "$versionTxt;." `
    --add-data "$svTtkPath;sv_ttk" `
    --hidden-import "send2trash" `
    --hidden-import "pywinstyles" `
    @iconArgs `
    "$root\filemover.py"

if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller (onefile) build failed."
    exit 1
}

$versionFolder = "Installer_Output\v$version"
New-Item -ItemType Directory -Force -Path $versionFolder | Out-Null

$portableName = "FM_Portable_v$version.exe"
Copy-Item "dist\portable\FileMover.exe" "$versionFolder\$portableName" -Force
Write-Host "Portable exe created: $versionFolder\$portableName`n" -ForegroundColor Green

# ---------------------------------------------------------------------------
# Step 2: Build the folder version with PyInstaller (--onedir), for the installer
# ---------------------------------------------------------------------------
Write-Host "Step 2/3: Building app folder for the installer (--onedir)..." -ForegroundColor Cyan

pyinstaller --onedir --windowed --noupx --noconfirm --name "FileMover" `
    --distpath "dist\installer" `
    --workpath "build\installer" `
    --specpath "build" `
    --add-data "$versionTxt;." `
    --add-data "$svTtkPath;sv_ttk" `
    --hidden-import "send2trash" `
    --hidden-import "pywinstyles" `
    @iconArgs `
    "$root\filemover.py"

if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller (onedir) build failed."
    exit 1
}
Write-Host "App folder created: dist\installer\FileMover\`n" -ForegroundColor Green

# ---------------------------------------------------------------------------
# Step 3: Compile the installer with Inno Setup
# ---------------------------------------------------------------------------
Write-Host "Step 3/3: Compiling the installer with Inno Setup..." -ForegroundColor Cyan

if (-not (Test-Path $InnoCompiler)) {
    Write-Warning "Inno Setup compiler not found at:`n  $InnoCompiler"
    Write-Warning "The portable exe was still built successfully."
    Write-Warning "Install Inno Setup 6, or rerun with:  .\build.ps1 -InnoCompiler `"path\to\ISCC.exe`""
    exit 1
}

& $InnoCompiler "filemover.iss"

if ($LASTEXITCODE -ne 0) {
    Write-Error "Inno Setup compilation failed."
    exit 1
}

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
Write-Host "`n=======================================" -ForegroundColor Green
Write-Host " Build complete - File Mover v$version" -ForegroundColor Green
Write-Host "=======================================" -ForegroundColor Green
Write-Host "`nBoth files are in: $versionFolder`n"
Get-ChildItem $versionFolder | Format-Table Name, @{N="Size";E={"{0:N1} MB" -f ($_.Length / 1MB)}}
