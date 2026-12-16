param(
  [switch]$OneFile
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$modeFlag = if ($OneFile) { "--onefile" } else { "--onedir" }

python -m PyInstaller `
  --noconfirm `
  --clean `
  $modeFlag `
  --windowed `
  --name "PhoneDrop" `
  --add-data "phonedrop\static;phonedrop\static" `
  --collect-all "pillow_heif" `
  --hidden-import "uvicorn.logging" `
  --hidden-import "uvicorn.loops.auto" `
  --hidden-import "uvicorn.protocols.http.auto" `
  --hidden-import "uvicorn.protocols.websockets.auto" `
  --hidden-import "uvicorn.lifespan.on" `
  run.py

if ($OneFile) {
  Write-Host "Build completed: $PSScriptRoot\dist\PhoneDrop.exe"
} else {
  Write-Host "Build completed: $PSScriptRoot\dist\PhoneDrop\PhoneDrop.exe"
}
