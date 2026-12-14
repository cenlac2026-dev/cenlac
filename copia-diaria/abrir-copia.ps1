# CENLAC: abre en esta PC la última copia diaria, para seguir trabajando si la aplicación de internet no funciona.
$ErrorActionPreference = 'Stop'
$carpeta = $PSScriptRoot
$copias = @(Get-ChildItem $carpeta -Filter 'cenlac-copia-*.zip' | Sort-Object Name -Descending)
if (-not $copias) { Write-Host 'No hay copias en esta carpeta todavía.' -ForegroundColor Red; exit 1 }

Write-Host 'Copias disponibles (la primera es la más nueva):'
for ($i = 0; $i -lt [math]::Min(10, $copias.Count); $i++) { Write-Host ("  {0}) {1}" -f ($i + 1), $copias[$i].Name) }
$eleccion = Read-Host 'Número de la copia a abrir [Enter = 1]'
if (-not $eleccion) { $eleccion = 1 }
$zip = $copias[[int]$eleccion - 1]
$fecha = $zip.BaseName -replace '^cenlac-copia-', ''

Write-Host ''
Write-Host "ATENCIÓN: esta es la copia del $fecha. Lo que se cargue acá queda SOLO en esta PC" -ForegroundColor Yellow
Write-Host 'y no aparece en la aplicación de internet. Para volver a subirlo a Supabase, ver COMO-FUNCIONA.txt.' -ForegroundColor Yellow

# Cada copia se abre en su propia carpeta. Si ya se abrió antes, se sigue usando (no se pierde lo cargado).
$destino = Join-Path $carpeta "abierta\$fecha"
$app = Join-Path $destino 'cenlac'
if (-not (Test-Path (Join-Path $app 'registro.db'))) {
    Write-Host "Descomprimiendo $($zip.Name)..."
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    New-Item -ItemType Directory -Force $destino | Out-Null
    [IO.Compression.ZipFile]::ExtractToDirectory($zip.FullName, $destino)
} else {
    Write-Host "Se abre la carpeta que ya estaba en uso: $destino"
}
$cons = Join-Path $carpeta 'consentimientos'
if (Test-Path $cons) {
    New-Item -ItemType Directory -Force (Join-Path $app 'consentimientos') | Out-Null
    Get-ChildItem $cons | Where-Object { -not (Test-Path (Join-Path $app "consentimientos\$($_.Name)")) } |
        Copy-Item -Destination (Join-Path $app 'consentimientos')
}
Write-Host 'Abriendo CENLAC en esta PC. No cierre la ventana negra mientras se use.' -ForegroundColor Green
Start-Process -FilePath (Join-Path $app 'iniciar-cenlac.bat') -WorkingDirectory $app
