# SPDX-License-Identifier: Apache-2.0
# Builds credhelper.dll with MSVC for x86 and x64 into build/credhelper/<arch>/.
# Inno Setup 6 runs a 32-bit Setup; a 64-bit Setup needs the x64 DLL, so the
# installer carries both and uses whichever loads.
#
#   pwsh native/credhelper/build.ps1 [-OutDir build/credhelper] [-Arch x86,x64]
param(
    [string]$OutDir = (Join-Path $PSScriptRoot '..\..\build\credhelper'),
    [string[]]$Arch = @('x86', 'x64')
)
$ErrorActionPreference = 'Stop'

$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (-not (Test-Path $vswhere)) { throw 'vswhere.exe not found: install Visual Studio Build Tools (C++)' }
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'MSVC C++ tools not found' }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvarsall.bat'

$src = Join-Path $PSScriptRoot 'credhelper.c'
$def = Join-Path $PSScriptRoot 'credhelper.def'
New-Item -ItemType Directory -Force $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path

foreach ($a in $Arch) {
    $dir = Join-Path $OutDir $a
    New-Item -ItemType Directory -Force $dir | Out-Null
    $cl = "cl /nologo /O2 /W4 /WX /GS /guard:cf /sdl /LD /DUNICODE /D_UNICODE " +
          "/Fo`"$dir\\`" `"$src`" /link /DEF:`"$def`" /DYNAMICBASE /NXCOMPAT /GUARD:CF " +
          "/OUT:`"$dir\credhelper.dll`" /IMPLIB:`"$dir\credhelper.lib`" advapi32.lib"
    cmd /c "`"$vcvars`" $a >nul && $cl"
    if ($LASTEXITCODE -ne 0) { throw "credhelper build failed for $a" }
    Write-Output (Join-Path $dir 'credhelper.dll')
}
