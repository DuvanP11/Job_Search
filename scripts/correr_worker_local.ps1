# Corre el worker de AI Auto Apply en este PC (Windows) contra la base de datos de Vercel.
# Pide las claves sin mostrarlas ni guardarlas en disco. NO activa el envío real.
#
#   powershell -ExecutionPolicy Bypass -File scripts\correr_worker_local.ps1
#
# Para no escribirlas cada vez, defínelas antes como variables de usuario de Windows
# (DATABASE_URL, ANTHROPIC_API_KEY, OPENROUTER_API_KEY): el script las usa si ya existen.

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
if (-not $env:ANTHROPIC_API_KEY) { $env:ANTHROPIC_API_KEY = Get-Limpio (Read-Secreto 'Pega tu ANTHROPIC_API_KEY (sk-ant-...)') }
if ($env:ANTHROPIC_API_KEY -notmatch '^sk-ant-') {
    Write-Host 'La clave de Anthropic debe empezar por sk-ant-' -ForegroundColor Red
    exit 1
}

# --- Respaldo gratuito (opcional) ------------------------------------------------
if (-not $env:OPENROUTER_API_KEY) {
    $or = Read-Secreto 'OPENROUTER_API_KEY (opcional, Enter para omitir)'
    if ($or) { $env:OPENROUTER_API_KEY = Get-Limpio $or }
}

if (-not $env:AI_PROVIDER_ORDER) { $env:AI_PROVIDER_ORDER = 'anthropic,openrouter' }
Remove-Item Env:AUTOAPPLY_ENABLE_SUBMIT -ErrorAction SilentlyContinue

Write-Host "Orden de IA: $($env:AI_PROVIDER_ORDER)"
Write-Host 'Worker iniciado (envío real: deshabilitado). Ctrl+C para detenerlo.' -ForegroundColor Green
& .\.venv\Scripts\python.exe -m autoapply.worker
