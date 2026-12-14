# CENLAC: deja esta PC bajando sola, todos los días, una copia completa de la base. Se corre una sola vez.
$ErrorActionPreference = 'Stop'
$origen = $PSScriptRoot
$carpeta = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'CENLAC-copias'
$tarea = 'CENLAC copia diaria'

function Titulo($texto) { Write-Host ''; Write-Host "== $texto ==" -ForegroundColor Cyan }

Write-Host 'CENLAC - Instalación de la copia diaria' -ForegroundColor Magenta
Write-Host "Las copias se van a guardar en: $carpeta"
New-Item -ItemType Directory -Force $carpeta | Out-Null
foreach ($archivo in 'copia-diaria.ps1', 'abrir-copia.ps1', 'BAJAR-COPIA-AHORA.bat', 'ABRIR-ULTIMA-COPIA.bat', 'COMO-FUNCIONA.txt') {
    Copy-Item -Force (Join-Path $origen $archivo) $carpeta
}

# 1 y 2. Dirección de la aplicación y hora de la copia
Titulo '1. Dirección de CENLAC en internet'
$anterior = @{}
$rutaConfig = Join-Path $carpeta 'config.txt'
if (Test-Path $rutaConfig) {
    Get-Content $rutaConfig -Encoding UTF8 | ForEach-Object { if ($_ -match '^\s*([^#=]+?)\s*=\s*(.*?)\s*$') { $anterior[$matches[1]] = $matches[2] } }
}
do {
    $sugerida = $anterior['DIRECCION']
    $direccion = Read-Host "Pegue la dirección con la que abren CENLAC (por ejemplo https://cenlac.onrender.com)$(if ($sugerida) { " [Enter = $sugerida]" })"
    if (-not $direccion) { $direccion = $sugerida }
    $direccion = ("$direccion".Trim() -replace '(/(ingresar|listado|estadisticas)?)?/?$', '')
} until ($direccion -match '^https?://[^/\s]+$')

Titulo '2. Hora de la copia'
$horaSugerida = if ($anterior['HORA']) { $anterior['HORA'] } else { '13:00' }
do {
    $hora = Read-Host "¿A qué hora se baja la copia todos los días? [Enter = $horaSugerida]"
    if (-not $hora) { $hora = $horaSugerida }
} until ($hora -match '^([01]?\d|2[0-3]):[0-5]\d$')
Set-Content -Path $rutaConfig -Encoding UTF8 -Value @(
    '# Configuración de la copia diaria de CENLAC. Para cambiarla, volver a correr INSTALAR-COPIA-DIARIA.bat.',
    "DIRECCION=$direccion",
    "HORA=$hora"
)

# 3. Clave de esta PC: se genera acá, se guarda cifrada para este usuario de Windows y se pega en Render.
Titulo '3. Clave de esta PC'
$rutaClave = Join-Path $carpeta 'clave.dat'
$nueva = $true
if (Test-Path $rutaClave) {
    $nueva = (Read-Host 'Esta PC ya tiene una clave. ¿Generar una nueva? (s/N)') -match '^[sS]'
}
if ($nueva) {
    $caracteres = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
    $bytes = New-Object byte[] 40
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $clave = -join ($bytes | ForEach-Object { $caracteres[$_ % $caracteres.Length] })
    ConvertTo-SecureString $clave -AsPlainText -Force | ConvertFrom-SecureString | Set-Content $rutaClave
    Set-Clipboard -Value $clave
    Write-Host ''
    Write-Host 'Se creó una clave nueva y ya está COPIADA (como con Ctrl+C). Ahora, en Render:' -ForegroundColor Yellow
    Write-Host '  a) Entrar a https://dashboard.render.com y abrir el servicio "cenlac".'
    Write-Host '  b) Menú Environment > Edit (o "+ Add Environment Variable").'
    Write-Host '  c) Key: CLAVE_COPIA    Value: pegar con Ctrl+V    (si ya existía, reemplazar el valor)'
    Write-Host '  d) Guardar eligiendo la opción que vuelve a publicar ("Save and deploy" o "Save, rebuild, and deploy").'
    Write-Host '     Esperar 3 a 5 minutos a que el servicio diga "Live".'
    Write-Host 'No mande esta clave por chat ni por correo: solo va en Render.' -ForegroundColor Yellow
    Start-Process 'https://dashboard.render.com'
    Read-Host 'Cuando Render diga "Live", presione Enter para seguir'
}

# 4. Tarea programada de Windows: todos los días a la hora elegida. Si la PC estaba apagada, corre al prenderla.
Titulo '4. Programar la copia diaria'
$accion = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$(Join-Path $carpeta 'copia-diaria.ps1')`""
$disparador = New-ScheduledTaskTrigger -Daily -At $hora
$ajustes = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $tarea -Action $accion -Trigger $disparador -Settings $ajustes `
    -Description 'Baja la copia completa de CENLAC (base y programa) a Documentos\CENLAC-copias.' -Force | Out-Null
Write-Host "Listo: la copia se baja todos los días a las $hora (si la PC está apagada, apenas se prende)."

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host ''
    Write-Host 'Aviso: esta PC no tiene Python. La copia se baja igual, pero para poder ABRIRLA hace falta Python 3:' -ForegroundColor Yellow
    Write-Host 'instálelo desde https://www.python.org/downloads/ marcando "Add python.exe to PATH".' -ForegroundColor Yellow
}

# 5. Prueba
Titulo '5. Prueba'
if ((Read-Host '¿Bajar una copia ahora para probar? (S/n)') -notmatch '^[nN]') {
    & (Join-Path $carpeta 'copia-diaria.ps1') -Ver
    if ($LASTEXITCODE -eq 0) { Write-Host 'La prueba salió bien.' -ForegroundColor Green }
    else { Write-Host 'La prueba no salió bien: revise el mensaje de arriba.' -ForegroundColor Red }
}
Start-Process explorer.exe $carpeta
