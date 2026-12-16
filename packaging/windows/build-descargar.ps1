<#
.SYNOPSIS
  Builds the standalone downloader: wheel -> frozen onefile SAT-Descargar.exe.

.DESCRIPTION
  Nothing here needs a developer's environment: the script makes its own virtualenv under
  build\windows-descargar\venv, installs the project *wheel* into it (not the checkout), and
  freezes from that installed package. Freezing the checkout would produce an executable that
  still reaches for a repository at run time — the defect Step 0 removed for the desktop build,
  and the same one here.

  The result is a single file on purpose. `cli/descargar.py` takes its data root from
  `Path(sys.executable).parent` when frozen, which is the folder the accountant dropped the
  executable into *only* with a onefile build. See `SAT-Descargar.spec` for the accepted costs.

.PARAMETER Version
  Version of the wheel to install and freeze. Defaults to pyproject.toml's; if given it must match.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\windows\build-descargar.ps1
#>
param(
    [string]$Version = "",
    [string]$PythonCommand = "python"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = (Resolve-Path (Join-Path $here "..\..")).Path
$work = Join-Path $root "build\windows-descargar"
$venv = Join-Path $work "venv"
$py = Join-Path $venv "Scripts\python.exe"
$dist = Join-Path $here "dist"

function Write-Step([string]$Message) {
    Write-Host "==> $Message" -ForegroundColor Cyan
}

Write-Step "virtualenv de build en $venv"
New-Item -ItemType Directory -Force -Path $work | Out-Null
if (-not (Test-Path $py)) {
    & $PythonCommand -m venv $venv
}
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet hatchling pyinstaller

# La version sale de pyproject.toml: es la unica fuente. Un -Version explicito solo se acepta si
# coincide, para que un numero viejo falle aqui, con las dos versiones a la vista, y no mas abajo
# con "no se construyo el wheel esperado".
$declared = (& $py -c "import tomllib, pathlib; print(tomllib.loads(pathlib.Path(r'$root\pyproject.toml').read_text(encoding='utf-8'))['project']['version'])").Trim()
if ($LASTEXITCODE -ne 0 -or -not $declared) { throw "no se pudo leer la version de pyproject.toml" }
if (-not $Version) { $Version = $declared }
if ($Version -ne $declared) {
    throw "la version pedida ($Version) no coincide con pyproject.toml ($declared): omita -Version o corrijalo"
}

Write-Step "wheel del proyecto"
Push-Location $root
try {
    & $py -m hatchling build -t wheel
} finally {
    Pop-Location
}
$wheel = Join-Path $root "dist\sat_descarga_masiva-$Version-py3-none-any.whl"
if (-not (Test-Path $wheel)) {
    throw "no se construyo el wheel esperado: $wheel"
}

Write-Step "instalar el wheel en el virtualenv de build"
& $py -m pip install --quiet --force-reinstall $wheel

Write-Step "congelar el descargador (onefile, con consola)"
if (Test-Path $dist) { Remove-Item -Recurse -Force $dist }
& $py -m PyInstaller --noconfirm --clean `
    --distpath $dist `
    --workpath (Join-Path $work "pyinstaller") `
    (Join-Path $here "SAT-Descargar.spec")

$exe = Join-Path $dist "SAT-Descargar.exe"
if (-not (Test-Path $exe)) {
    throw "PyInstaller no produjo $exe"
}
# A onefile build must be exactly one file: a stray _internal\ folder means the spec silently
# produced an onedir build, and the data root would then be the program folder.
if (Test-Path (Join-Path $dist "SAT-Descargar")) {
    throw "se esperaba un solo archivo y aparecio una carpeta SAT-Descargar (onedir)"
}

$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Step "listo: $exe ($size MB, sin firmar)"
