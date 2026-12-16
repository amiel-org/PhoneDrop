$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

python -m PyInstaller `
  --noconfirm `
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

Write-Host "Build completed: $PSScriptRoot\dist\PhoneDrop\PhoneDrop.exe"
