
$ErrorActionPreference = "Stop"

$XERCES_MAJOR = 3
$XERCES_MINOR = 3
$XERCES_PATCH = 0

$XERCES_VERSION = "$XERCES_MAJOR.$XERCES_MINOR.$XERCES_PATCH"
# SHA-256 of the GitHub tag archive below; update together with the version.
$XERCES_SHA256 = "0f28ea2d7a0a3824d326c8bc4be26a3bb01dde289663beb6f15b241f80cbd3ae"
$XSD_BUILD_AREA = "$env:TEMP/build_xerces_c"
$INSTALL_PREFIX = "$env:TEMP/xerces_c"

if (-not (Test-Path $XSD_BUILD_AREA)) { New-Item -ItemType Directory -Path $XSD_BUILD_AREA | Out-Null }
Set-Location $XSD_BUILD_AREA

Write-Host "Download Xerces-C..."
Invoke-WebRequest -Uri "https://github.com/apache/xerces-c/archive/v${XERCES_VERSION}.tar.gz" -OutFile "xerces-c-${XERCES_VERSION}.tar.gz"

Write-Host "Verify Xerces-C checksum..."
# Get-FileHash is not reliably resolvable when powershell.exe is launched by
# cibuildwheel, so hash with .NET directly.
$stream = [System.IO.File]::OpenRead((Join-Path $PWD.Path "xerces-c-${XERCES_VERSION}.tar.gz"))
try {
    $actual = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($stream)).Replace("-", "")
} finally {
    $stream.Dispose()
}
if ($actual -ne $XERCES_SHA256) {
    throw "Xerces-C checksum mismatch: expected $XERCES_SHA256, got $actual"
}

Write-Host "Extract Xerces-C..."
tar xzf "xerces-c-${XERCES_VERSION}.tar.gz"
Set-Location "xerces-c-${XERCES_VERSION}"

Write-Host "Configure Xerces-C..."
if (-not (Test-Path "build")) { New-Item -ItemType Directory -Path "build" | Out-Null }
Set-Location "build"
cmake -G "Visual Studio 17 2022" -A x64 -DCMAKE_INSTALL_PREFIX="$INSTALL_PREFIX" ..

Write-Host "Build Xerces-C..."
cmake --build . --config Release --target install --parallel

Write-Host "Xerces-C installed to: $INSTALL_PREFIX"
