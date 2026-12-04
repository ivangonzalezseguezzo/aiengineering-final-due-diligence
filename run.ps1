# Levanta el sistema completo con un solo comando (Windows PowerShell):
#
#     powershell -ExecutionPolicy Bypass -File .\run.ps1
#
# Hace lo mismo que run.sh: verifica Python 3.12+ y el .env, crea .venv, instala dependencias (solo
# si cambiaron), sincroniza el corpus con Pinecone y levanta la API (en otra ventana) y el worker.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = $null
foreach ($candidato in @("py -3.13", "py -3.12", "python")) {
    $partes = $candidato.Split(" ")
    try {
        & $partes[0] $partes[1..9] -c "import sys; sys.exit(sys.version_info < (3, 12))" 2>$null
        if ($LASTEXITCODE -eq 0) { $python = $partes; break }
    } catch { }
}
if (-not $python) { Write-Error "Hace falta Python 3.12 o superior (https://www.python.org/downloads/)." }

if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
    Write-Host "Se creó .env a partir de .env.example. Completá GEMINI_API_KEY, PINECONE_API_KEY, LANGSMITH_API_KEY"
    Write-Host "y REDIS_URL (o poné RAG_MODO=bm25 para probar sin Pinecone) y volvé a correr .\run.ps1"
    exit 1
}

if (-not (Test-Path .venv)) {
    Write-Host "> Creando el entorno virtual"
    & $python[0] $python[1..9] -m venv .venv
}
$vpy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

# Misma huella que run.sh. Sin comillas dobles adentro: PowerShell 5.1 las quita al pasarle el argumento a python.
$huella = & $vpy -c "import hashlib; print(hashlib.sha256(open('requirements.txt', 'rb').read() + open('constraints.txt', 'rb').read()).hexdigest())"
if ($LASTEXITCODE -ne 0 -or -not $huella) { Write-Error "No se pudo calcular la huella de las dependencias." }
$previa = if (Test-Path .venv\.requirements) { (Get-Content .venv\.requirements -Raw).Trim() } else { "" }
if ($previa -ne $huella) {
    Write-Host "> Instalando dependencias (requirements.txt con las versiones de constraints.txt)"
    & $vpy -m pip install --quiet --upgrade pip
    & $vpy -m pip install --quiet -r requirements.txt -c constraints.txt
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Set-Content .venv\.requirements $huella -Encoding ascii
}

Write-Host "> Sincronizando el corpus con Pinecone"
& $vpy scripts\ingestar.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$puerto = if ($env:PORT) { $env:PORT } else { "8000" }
Write-Host "> API en http://localhost:$puerto/docs"
$api = Start-Process -FilePath $vpy -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", $puerto -PassThru -NoNewWindow
try {
    Write-Host "> Worker (Ctrl+C para detener todo)"
    & $vpy -m app.worker
} finally {
    Write-Host "> Deteniendo la API"
    Stop-Process -Id $api.Id -Force -ErrorAction SilentlyContinue
}
