# CENLAC: baja la copia completa de la base (programa + todos los datos) y la guarda en esta PC.
# La corre sola la tarea programada "CENLAC copia diaria" (ver instalar.ps1). Con -Ver muestra el avance.
param([switch]$Ver)

$ErrorActionPreference = 'Stop'
$carpeta = $PSScriptRoot
$registro = Join-Path $carpeta 'registro-copias.txt'
$diasGuardados = 60   # las copias diarias se guardan 60 días; las del día 1 de cada mes, siempre

function Anotar($texto) {
    $linea = '{0:dd/MM/yyyy HH:mm}  {1}' -f (Get-Date), $texto
    Add-Content -Path $registro -Value $linea -Encoding UTF8
    if ($Ver) { Write-Host $texto }
}

function Avisar($texto) {
    Anotar $texto
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show($texto, 'CENLAC - copia diaria', 'OK', 'Warning') | Out-Null
}

function Bajar($url, $destino, $clave, $intentos) {
    # Render gratis "duerme" la app: el primer pedido puede tardar un par de minutos en responder.
    for ($i = 1; $i -le $intentos; $i++) {
        try {
            Invoke-WebRequest -Uri $url -Headers @{ 'X-Clave-Copia' = $clave } -OutFile $destino `
                -TimeoutSec 300 -UseBasicParsing -MaximumRedirection 0
            return
        } catch {
            $codigo = $null
            if ($_.Exception.Response) { $codigo = [int]$_.Exception.Response.StatusCode }
            if ($codigo -eq 403) { throw 'La aplicación no aceptó la clave de esta PC (CLAVE_COPIA en Render). Vuelva a correr INSTALAR-COPIA-DIARIA.bat.' }
            if ($codigo -eq 404) { throw 'No encontrado' }
            if ($i -eq $intentos) { throw }
            if ($Ver) { Write-Host "La aplicación no respondió (intento $i de $intentos). Se reintenta en 1 minuto..." }
            Start-Sleep -Seconds 60
        }
    }
}

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $config = @{}
    Get-Content (Join-Path $carpeta 'config.txt') -Encoding UTF8 | ForEach-Object {
        if ($_ -match '^\s*([^#=]+?)\s*=\s*(.*?)\s*$') { $config[$matches[1]] = $matches[2] }
    }
    $direccion = $config['DIRECCION'].TrimEnd('/')
    $segura = Get-Content (Join-Path $carpeta 'clave.dat') | ConvertTo-SecureString
    $clave = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($segura))

    if ($Ver) { Write-Host "Bajando la copia completa de $direccion ..." }
    $temporal = Join-Path $carpeta 'copia-en-curso.tmp'
    Bajar "$direccion/copia/completa" $temporal $clave 4

    # Se comprueba que sea un .zip sano con la base adentro antes de guardarlo.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($temporal)
    try {
        $base = $zip.Entries | Where-Object { $_.FullName -eq 'cenlac/registro.db' }
        if (-not $base -or $base.Length -lt 1024) { throw 'La copia llegó sin la base de datos.' }
        $lista = $zip.Entries | Where-Object { $_.FullName -eq 'consentimientos.txt' }
        $consentimientos = @()
        if ($lista) {
            $lector = New-Object IO.StreamReader($lista.Open())
            $consentimientos = $lector.ReadToEnd() -split "`r?`n" | Where-Object { $_ }
            $lector.Close()
        }
    } finally { $zip.Dispose() }

    $nombre = 'cenlac-copia-{0:yyyy-MM-dd}.zip' -f (Get-Date)
    Move-Item -Force $temporal (Join-Path $carpeta $nombre)
    $tamanio = [math]::Round((Get-Item (Join-Path $carpeta $nombre)).Length / 1MB, 1)

    # Consentimientos: se bajan solo los que todavía no están en esta PC.
    $carpetaCons = Join-Path $carpeta 'consentimientos'
    New-Item -ItemType Directory -Force $carpetaCons | Out-Null
    $nuevos = 0; $fallidos = 0
    foreach ($archivo in $consentimientos) {
        $destino = Join-Path $carpetaCons $archivo
        if (Test-Path $destino) { continue }
        try {
            Bajar "$direccion/copia/consentimiento/$([uri]::EscapeDataString($archivo))" "$destino.tmp" $clave 2
            Move-Item -Force "$destino.tmp" $destino
            $nuevos++
        } catch {
            Remove-Item -Force -ErrorAction SilentlyContinue "$destino.tmp"
            $fallidos++
        }
    }

    # Limpieza: se borran las copias de más de 60 días, salvo las del día 1 de cada mes.
    $limite = (Get-Date).Date.AddDays(-$diasGuardados)
    Get-ChildItem $carpeta -Filter 'cenlac-copia-*.zip' | ForEach-Object {
        if ($_.BaseName -match '(\d{4})-(\d{2})-(\d{2})$') {
            $fecha = Get-Date -Year $matches[1] -Month $matches[2] -Day $matches[3]
            if ($fecha -lt $limite -and $matches[3] -ne '01') { Remove-Item -Force $_.FullName }
        }
    }

    $texto = "OK  $nombre ($tamanio MB). Consentimientos nuevos: $nuevos."
    if ($fallidos) { $texto += " No se pudieron bajar $fallidos consentimiento(s); se reintenta mañana." }
    Anotar $texto
    Set-Content -Path (Join-Path $carpeta 'ultima-copia-correcta.txt') -Value $nombre -Encoding UTF8
    exit 0
} catch {
    Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $carpeta 'copia-en-curso.tmp')
    Avisar ("No se pudo bajar la copia diaria de CENLAC.`n`n" + $_.Exception.Message +
            "`n`nSe vuelve a intentar mañana. Para probar ahora: BAJAR-COPIA-AHORA.bat en la carpeta de las copias.")
    exit 1
}
