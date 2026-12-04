#!/usr/bin/env bash
# Levanta el sistema completo con un solo comando (Linux, macOS o Git Bash en Windows):
#
#     ./run.sh
#
# 1. Verifica Python 3.12+ y el .env (si no existe, lo crea desde .env.example y se detiene).
# 2. Crea el entorno virtual .venv e instala requirements.txt con las versiones exactas de
#    constraints.txt (solo si alguno de los dos cambió).
# 3. Sincroniza el corpus con Pinecone (idempotente: si no cambió nada, no embebe nada).
# 4. Levanta la API (http://localhost:8000/docs) en segundo plano y el worker en primer plano.
#    Ctrl+C detiene los dos; los análisis en curso se retoman desde su checkpoint al volver a correrlo.
#
# Redis: usa REDIS_URL del .env (Redis 8 / Redis Stack / Redis Cloud). Con Docker, la alternativa
# es `docker compose up --build`, que además levanta su propio Redis.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON=""
for candidato in ${PYTHON_BIN:-} python3.13 python3.12 python3 python py; do
  if command -v "$candidato" >/dev/null 2>&1 && "$candidato" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
    PYTHON="$candidato"
    break
  fi
done
if [ -z "$PYTHON" ]; then
  echo "✘ Hace falta Python 3.12 o superior (podés indicarlo con PYTHON_BIN=/ruta/a/python ./run.sh)." >&2
  exit 1
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Se creó .env a partir de .env.example. Completá GEMINI_API_KEY, PINECONE_API_KEY, LANGSMITH_API_KEY"
  echo "y REDIS_URL (o poné RAG_MODO=bm25 para probar sin Pinecone) y volvé a correr ./run.sh"
  exit 1
fi

if [ ! -d .venv ]; then
  echo "▶ Creando el entorno virtual con $("$PYTHON" --version)"
  "$PYTHON" -m venv .venv
fi
VPY=.venv/bin/python
[ -x "$VPY" ] || VPY=.venv/Scripts/python.exe

HUELLA=$("$VPY" -c 'import hashlib; print(hashlib.sha256(open("requirements.txt", "rb").read() + open("constraints.txt", "rb").read()).hexdigest())')
if [ "$(cat .venv/.requirements 2>/dev/null || true)" != "$HUELLA" ]; then
  echo "▶ Instalando dependencias (requirements.txt con las versiones de constraints.txt)"
  "$VPY" -m pip install --quiet --upgrade pip
  "$VPY" -m pip install --quiet -r requirements.txt -c constraints.txt
  echo "$HUELLA" > .venv/.requirements
fi

echo "▶ Sincronizando el corpus con Pinecone"
"$VPY" scripts/ingestar.py

echo "▶ API en http://localhost:${PORT:-8000}/docs"
"$VPY" -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" &
API_PID=$!
trap 'echo; echo "▶ Deteniendo la API"; kill "$API_PID" 2>/dev/null || true' EXIT INT TERM

echo "▶ Worker (Ctrl+C para detener todo)"
"$VPY" -m app.worker
