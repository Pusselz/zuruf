# Baut Zuruf: erst die C++-DLL (MSVC), dann die Swift-App.
# Aufruf:  .\build.ps1            (Release)
#          .\build.ps1 -Debug     (Swift ohne -O)
param([switch]$Debug)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$out  = Join-Path $root 'build'
New-Item -ItemType Directory -Force $out | Out-Null

# --- 1. C++-DLL mit MSVC ---------------------------------------------------
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio mit C++-Werkzeugen nicht gefunden.' }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$src = Join-Path $root 'native\ZurufNative.cpp'
$cl = "cl /nologo /O2 /EHsc /std:c++20 /permissive- /W3 /MD /LD `"$src`" /Fe:`"$out\ZurufNative.dll`" /Fo:`"$out\\`" /link /NOLOGO"
cmd /c "`"$vcvars`" >nul && $cl"
if ($LASTEXITCODE -ne 0) { throw "C++-Build fehlgeschlagen ($LASTEXITCODE)" }

# --- 2. Swift-App ----------------------------------------------------------
if (-not $env:SDKROOT) {
    $env:SDKROOT = [Environment]::GetEnvironmentVariable('SDKROOT', 'User')
}
if (-not $env:SDKROOT) { throw 'SDKROOT fehlt (Swift für Windows installieren).' }
$sources = Get-ChildItem (Join-Path $root 'Sources\Zuruf') -Filter *.swift | ForEach-Object FullName
[string[]]$opt = if ($Debug) { @('-Onone', '-g') } else { @('-O') }
& swiftc @opt -parse-as-library -I (Join-Path $root 'native\include') -L $out `
    @sources -o (Join-Path $out 'Zuruf.exe')
if ($LASTEXITCODE -ne 0) { throw "Swift-Build fehlgeschlagen ($LASTEXITCODE)" }

# Swift-Laufzeit-DLLs liegen im PATH der Swift-Installation. Für einen Start
# ohne Swift-Installation müssten sie neben die .exe kopiert werden.
Write-Host "OK -> $out\Zuruf.exe"
