# install_lensed.ps1 -- STUDIO_LENSED_2026_12_14
#
# Builds one pinned commit of Lensed (github.com/sethgjosephson/lensed,
# Apache-2.0) and installs it on the share as
#
#   config\nuke\third_party\lensed\<7-char commit>\
#       lensed.ofx.bundle\     the OpenFX plugin (Contents\Win64\lensed.ofx)
#       menu.py, lensed_*.py   the Nuke panel (Filter/Lensed)
#       LICENSE, NOTICE, SOURCE.txt
#
# before_app_launch.py puts that folder on OFX_PLUGIN_PATH and NUKE_PATH for
# Nuke 17+ on Windows; its _LENSED_BUILD constant names the folder.
#
# A build folder is never overwritten: Nuke keeps lensed.ofx loaded and
# locked while it runs. A new build is a new commit, a new folder, and a
# one-line change of _LENSED_BUILD.
#
# The build and its checks run in Lensed's own plugins\ofx\test.ps1. The
# checks render through the GPU and compare with `lensed render`; if they
# fail, nothing is installed. -SkipChecks builds without them -- only for a
# machine whose GPU can't run them, and say so in SOURCE.txt.
#
# Needs, on a Windows workstation with the share mounted:
#   git, Rust (rustup, MSVC toolchain), Visual Studio C++ build tools with
#   the Windows SDK, CMake 3.20+.
#
# Run from any PowerShell (it loads the MSVC environment itself):
#   powershell -ExecutionPolicy Bypass -File C:\Volumes\atv-post-lucid3\atv-buffalo-s03\buffalo_vfx\repo\pipeline\config\nuke\third_party\install_lensed.ps1

param(
    [string]$Commit = '91fbfb826c7b32108c2f409a51e7b1e982a057f7',
    [switch]$SkipChecks
)

$ErrorActionPreference = 'Stop'
if ($Commit -notmatch '^[0-9a-f]{40}$') { throw "-Commit must be a full 40-character commit hash, not '$Commit'." }
$short = $Commit.Substring(0, 7)
$dest = Join-Path $PSScriptRoot "lensed\$short"
$stage = "$dest.partial"

function Step($text) { Write-Host "== $text" -ForegroundColor Cyan }

if (Test-Path $dest) {
    throw "$dest already exists. Builds are never overwritten (Nuke may have it loaded)."
}

# --- tools ---------------------------------------------------------------
Step 'Checking tools'
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
foreach ($exe in 'git', 'cargo', 'cmake') {
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { throw "$exe is not installed (or not on PATH)." }
}
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) { throw 'Visual Studio C++ build tools are not installed (no vswhere.exe).' }
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio is installed without the C++ x64 build tools.' }

# --- source --------------------------------------------------------------
$work = Join-Path $env:LOCALAPPDATA "BuffaloVFX\lensed_build\$short"
Step "Fetching $Commit into $work"
if (Test-Path $work) { Remove-Item -Recurse -Force $work }
git clone --quiet https://github.com/sethgjosephson/lensed $work
if ($LASTEXITCODE -ne 0) { throw 'git clone failed.' }
git -C $work -c advice.detachedHead=false checkout --quiet $Commit
if ($LASTEXITCODE -ne 0) { throw "Commit $Commit is not in the repository." }
$head = (git -C $work rev-parse HEAD).Trim()
if ($head -ne $Commit) { throw "Checked out $head, expected $Commit." }

# --- build (and check) ---------------------------------------------------
if ($SkipChecks) {
    Step 'Building WITHOUT the GPU checks (-SkipChecks)'
    $vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
    cmd /c "`"$vcvars`" >nul 2>nul && set" | ForEach-Object {
        if ($_ -match '^([^=]+)=(.*)$') { Set-Item -Path "env:$($matches[1])" -Value $matches[2] }
    }
    Push-Location (Join-Path $work 'engine')
    try { cargo build --release -p lensed-ffi; if ($LASTEXITCODE -ne 0) { throw 'cargo build failed.' } }
    finally { Pop-Location }
    $cm = Join-Path $work 'plugins\ofx\build\cmake'
    cmake -S (Join-Path $work 'plugins\ofx') -B $cm -G 'NMake Makefiles' -DCMAKE_BUILD_TYPE=Release
    if ($LASTEXITCODE -ne 0) { throw 'cmake configure failed.' }
    cmake --build $cm
    if ($LASTEXITCODE -ne 0) { throw 'cmake build failed.' }
} else {
    Step 'Building and checking with Lensed''s plugins\ofx\test.ps1'
    powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $work 'plugins\ofx\test.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'Lensed''s build or checks failed; nothing was installed.' }
}

$bundle = Join-Path $work 'plugins\ofx\build\cmake\lensed.ofx.bundle'
if (-not (Test-Path (Join-Path $bundle 'Contents\Win64\lensed.ofx'))) {
    throw "The build finished but $bundle has no Contents\Win64\lensed.ofx."
}

# --- install -------------------------------------------------------------
Step "Installing to $dest"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force $stage | Out-Null
Copy-Item -Recurse $bundle $stage
Get-ChildItem (Join-Path $work 'plugins\nuke') -File | Copy-Item -Destination $stage
Copy-Item (Join-Path $work 'LICENSE'), (Join-Path $work 'NOTICE') $stage

@(
    'Lensed -- https://github.com/sethgjosephson/lensed (Apache-2.0)'
    "commit:   $Commit"
    "built:    $(Get-Date -Format s) on $env:COMPUTERNAME by $env:USERNAME"
    "checks:   $(if ($SkipChecks) { 'SKIPPED (-SkipChecks)' } else { 'plugins\ofx\test.ps1 passed' })"
    'installer: config\nuke\third_party\install_lensed.ps1'
) | Set-Content -Encoding UTF8 (Join-Path $stage 'SOURCE.txt')

# Rename last, so the launch hook never sees half a build.
Rename-Item $stage (Split-Path $dest -Leaf)

Write-Host ''
Write-Host "Installed Lensed $short." -ForegroundColor Green
Write-Host "before_app_launch.py loads build '$short' if its _LENSED_BUILD says so."
Write-Host 'Launch Nuke 17 from Desktop: Filter > Lensed in the Nodes toolbar.'
