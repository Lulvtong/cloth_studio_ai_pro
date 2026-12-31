# Build cloth_engine for Windows x64 (primary target) with Visual Studio 2022.
# Run from a "x64 Native Tools Command Prompt for VS 2022" or PowerShell with VS installed.
#
# CPU reference build (default):
#   .\scripts\build_windows.ps1
# CUDA probe + minimal kernel build (requires NVIDIA CUDA Toolkit + compatible driver/VS):
#   .\scripts\build_windows.ps1 -WithCuda
param(
    [switch]$WithCuda
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$ConfigureArgs = @(
    "-S", "engine",
    "-B", "engine/build-windows",
    "-G", "Visual Studio 17 2022",
    "-A", "x64",
    "-DCSP_WITH_CUDA=" + ($(if ($WithCuda) { "ON" } else { "OFF" }))
)
cmake @ConfigureArgs
cmake --build engine/build-windows --config Release

$Exe = Join-Path $Root "engine\build-windows\bin\Release\cloth_engine.exe"
if (-not (Test-Path $Exe)) {
    $Exe = Join-Path $Root "engine\build-windows\bin\cloth_engine.exe"
}
if (-not (Test-Path $Exe)) {
    throw "cloth_engine.exe was not produced"
}

& $Exe --version
& $Exe --self-test
if ($LASTEXITCODE -ne 0) { throw "self-test failed" }

$Stage = Join-Path $Root "blender_addon\bin\windows-x64"
New-Item -ItemType Directory -Force -Path $Stage | Out-Null
Copy-Item $Exe (Join-Path $Stage "cloth_engine.exe") -Force
Write-Host "Windows engine built and staged: blender_addon\bin\windows-x64\cloth_engine.exe"

if ($WithCuda) {
    Write-Host "Running CUDA probe/self-test (exit code 3 means no GPU/CUDA runtime available):"
    & $Exe --probe-gpu
    & $Exe --cuda-self-test
}
