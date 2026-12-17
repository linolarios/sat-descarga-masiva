<#
.SYNOPSIS
  Builds the Windows installer end to end: wheel -> frozen onedir app -> Inno Setup .exe.

.DESCRIPTION
  Nothing here needs a developer's environment: the script makes its own virtualenv under
  build\windows\venv, installs the project *wheel* into it (not the checkout), freezes from
  that installed package, and hands the result to Inno Setup.

  Order matters. The wheel is built first because the frontend is package data: freezing the
  source tree would produce an executable that still reaches for a repository at run time,
  which is exactly the defect Step 0 removed.

.PARAMETER Version
  Version written into the installer. Defaults to pyproject.toml's; if given it must match.

.PARAMETER SkipInstaller
  Freeze only. Useful when iterating on the spec without compiling the setup.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
#>
param(
    [string]$Version = "",
    [string]$PythonCommand = "python",
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = (Resolve-Path (Join-Path $here "..\..")).Path
$work = Join-Path $root "build\windows"
$venv = Join-Path $work "venv"
$py = Join-Path $venv "Scripts\python.exe"
$dist = Join-Path $here "dist"
$vendor = Join-Path $here "vendor"
$bootstrapper = Join-Path $vendor "MicrosoftEdgeWebview2Setup.exe"

function Write-Step([string]$Message) {
    Write-Host "==> $Message" -ForegroundColor Cyan
}

Write-Step "virtualenv de build en $venv"
New-Item -ItemType Directory -Force -Path $work, $vendor | Out-Null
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

Write-Step "instalar el wheel (con la ventana nativa) en el virtualenv de build"
& $py -m pip install --quiet --upgrade --force-reinstall "$wheel[desktop]"

# La version resuelta **se mide y se exige** aqui: el instalador anterior se congelo con una
# `cryptography` que no exponia `not_valid_before_utc`, y nada en la salida del build lo decia.
# Este paso convierte "que version se resolvio" en un dato del artefacto (`versions.txt`) y en
# una puerta: un entorno que no puede leer un certificado no produce instalador.
Write-Step "verificar las dependencias resueltas"
$resolved = & $py -c "from importlib.metadata import version; print(version('cryptography'), version('satcfdi'))"
if ($LASTEXITCODE -ne 0) { throw "no se pudieron leer las versiones resueltas" }
$parts = ($resolved -split '\s+')
$cryptographyVersion = $parts[0]
$satcfdiVersion = $parts[1]
Write-Host "    cryptography $cryptographyVersion / satcfdi $satcfdiVersion"
$minimum = [version]"42.0"
if ([version]$cryptographyVersion -lt $minimum) {
    throw ("cryptography $cryptographyVersion no expone not_valid_before_utc (se requiere >= 42): " +
        "la aplicacion no podria leer el certificado. Borre build\\windows\\venv y reconstruya.")
}

Write-Step "congelar la aplicacion (onedir, sin consola)"
if (Test-Path $dist) { Remove-Item -Recurse -Force $dist }
& $py -m PyInstaller --noconfirm --clean `
    --distpath $dist `
    --workpath (Join-Path $work "pyinstaller") `
    (Join-Path $here "SAT-Descarga-Masiva.spec")

$exe = Join-Path $dist "SAT-Descarga-Masiva\SAT-Descarga-Masiva.exe"
if (-not (Test-Path $exe)) {
    throw "PyInstaller no produjo $exe"
}

if ($SkipInstaller) {
    Write-Step "listo: $exe (sin instalador, por -SkipInstaller)"
    exit 0
}

if (-not (Test-Path $bootstrapper)) {
    Write-Step "descargar el instalador Evergreen de WebView2"
    Invoke-WebRequest -UseBasicParsing `
        -Uri "https://go.microsoft.com/fwlink/p/?LinkId=2124703" `
        -OutFile $bootstrapper
}

$iscc = $env:ISCC
if (-not $iscc) {
    $candidates = @(
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
    )
    $iscc = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $iscc) {
    throw "no se encontro ISCC.exe (Inno Setup 6): instale Inno Setup o defina la variable ISCC"
}

Write-Step "compilar el instalador con $iscc"
Push-Location $here
try {
    & $iscc "/DAppVersion=$Version" "installer.iss"
} finally {
    Pop-Location
}

$setup = Join-Path $here "Output\SAT-Descarga-Masiva-Setup-x64.exe"
if (-not (Test-Path $setup)) {
    throw "Inno Setup no produjo $setup"
}

# El dato que el instalador anterior no dejaba en ninguna parte: con que dependencias se
# congelo. Se escribe junto al `.exe`, asi que se puede leer sin abrir la aplicacion.
@(
    "application_version=$Version",
    "cryptography=$cryptographyVersion",
    "satcfdi=$satcfdiVersion",
    "built_at=$((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))"
) | Set-Content -Encoding ASCII (Join-Path $here "Output\versions.txt")

$size = [math]::Round((Get-Item $setup).Length / 1MB, 1)
Write-Step "listo: $setup ($size MB, sin firmar)"
