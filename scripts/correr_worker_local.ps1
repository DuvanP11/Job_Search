# Corre el worker de AI Auto Apply en este PC (Windows) contra la base de datos de Vercel.
# Pide las claves sin mostrarlas ni guardarlas en disco.
#
#   powershell -ExecutionPolicy Bypass -File scripts\correr_worker_local.ps1             # dry-run: rellena, NO envía
#   powershell -ExecutionPolicy Bypass -File scripts\correr_worker_local.ps1 -EnvioReal  # envía de verdad (pide confirmación)
#
# El envío real solo afecta a esta ventana: al cerrarla, la próxima vez vuelve a dry-run.
# Para no escribirlas cada vez, defínelas antes como variables de usuario de Windows
# (DATABASE_URL, ANTHROPIC_API_KEY, OPENROUTER_API_KEY): el script las usa si ya existen.

param(
    [switch]$EnvioReal
)

$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')

function Read-Secreto([string]$mensaje) {
    $seguro = Read-Host -Prompt $mensaje -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($seguro)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

function Get-Limpio([string]$valor) {
    # Quita lo típico al copiar: prefijo NOMBRE=, comillas y espacios.
    $v = $valor.Trim() -replace '^[A-Za-z_]+=', ''
    return $v.Trim('"', "'", ' ')
}

# --- Base de datos (la MISMA que usa Vercel) -------------------------------
$db = $env:DATABASE_URL
if (-not $db) { $db = Read-Secreto 'Pega la DATABASE_URL de Vercel y pulsa Enter (no se ve)' }
$db = Get-Limpio $db
if ($db -notmatch '^postgres(ql)?://') {
    Write-Host "Eso no parece una URL de Postgres (debe empezar por postgres:// o postgresql://)." -ForegroundColor Red
    exit 1
}
$db = $db -replace '^postgres://', 'postgresql://'
$hostDb = ($db -replace '^[^@]*@', '') -replace '[/:?].*$', ''
Write-Host "Base de datos: $hostDb"
$env:DATABASE_URL = $db

# --- Claude ------------------------------------------------------------------
# Opcional: si la guardaste en la web (/autoaplicar/ia) el worker la lee de la base.
if (-not $env:ANTHROPIC_API_KEY) {
    $ak = Read-Secreto 'ANTHROPIC_API_KEY (Enter para usar la guardada en la web)'
    if ($ak) { $env:ANTHROPIC_API_KEY = Get-Limpio $ak }
}
if ($env:ANTHROPIC_API_KEY -and $env:ANTHROPIC_API_KEY -notmatch '^sk-ant-') {
    Write-Host 'La clave de Anthropic debe empezar por sk-ant-' -ForegroundColor Red
    exit 1
}

# --- Respaldo gratuito (opcional) ------------------------------------------------
if (-not $env:OPENROUTER_API_KEY) {
    $or = Read-Secreto 'OPENROUTER_API_KEY (opcional, Enter para omitir)'
    if ($or) { $env:OPENROUTER_API_KEY = Get-Limpio $or }
}


# --- Envío real (solo con -EnvioReal y confirmación escrita) ---------------------
Remove-Item Env:AUTOAPPLY_ENABLE_SUBMIT -ErrorAction SilentlyContinue
if ($EnvioReal) {
    Write-Host ''
    Write-Host '*** ENVÍO REAL ***' -ForegroundColor Yellow
    Write-Host 'El agente pulsará "Enviar" en los formularios de Greenhouse/Lever de las ofertas que tú autorices'
    Write-Host '(o que cumplan tus reglas si el modo Autónomo está activo). Una postulación enviada no se puede deshacer.'
    $confirma = Read-Host 'Escribe ENVIAR para confirmar (cualquier otra cosa = dry-run)'
    if ($confirma -ceq 'ENVIAR') {
        $env:AUTOAPPLY_ENABLE_SUBMIT = '1'
    } else {
        Write-Host 'No confirmado: sigo en dry-run (rellena y verifica, no envía).' -ForegroundColor Yellow
    }
}

if ($env:AUTOAPPLY_ENABLE_SUBMIT -eq '1') {
    Write-Host 'Worker iniciado con ENVÍO REAL HABILITADO. Ctrl+C para detenerlo.' -ForegroundColor Red
} else {
    Write-Host 'Worker iniciado (envío real: deshabilitado). Ctrl+C para detenerlo.' -ForegroundColor Green
}
& .\.venv\Scripts\python.exe -m autoapply.worker
