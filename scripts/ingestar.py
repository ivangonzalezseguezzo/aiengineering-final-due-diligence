"""Ingesta idempotente del corpus en Pinecone (crea el índice si no existe).

    python scripts/ingestar.py            # sincroniza: solo embebe lo nuevo o cambiado
    python scripts/ingestar.py --verificar  # además hace una consulta de prueba por ámbito

Se puede correr las veces que haga falta: los ids son los ids estables de los fragmentos y cada
vector guarda la huella de su texto. Con Docker Compose corre sola antes del worker (servicio `ingesta`).
"""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv
from pydantic import ValidationError

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from due_diligence.config import dd_settings_from_env, describir_error_config  # noqa: E402
from due_diligence.corpus import Corpus  # noqa: E402
from due_diligence.logging_setup import configurar_logging  # noqa: E402
from due_diligence.rag import Embedder, IndicePinecone, rag_settings_from_env  # noqa: E402
from due_diligence.rag.vectorial import crear_embeddings  # noqa: E402

PRUEBAS = [
    ("vozactiva", "¿cuánto dinero le queda en el banco y para cuántos meses alcanza?"),
    ("mercado", "cantidad de empresas que podrían comprar software legal en la región"),
    ("fondo", "qué ticket invierte el fondo y en qué etapa"),
]


async def main() -> int:
    load_dotenv(RAIZ / ".env")
    configurar_logging(logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verificar", action="store_true", help="consulta de prueba después de sincronizar")
    args = parser.parse_args()
    try:
        settings = rag_settings_from_env()
        corpus = Corpus.desde_directorio(dd_settings_from_env().data_dir)
    except ValidationError as exc:
        print(describir_error_config(exc), file=sys.stderr)
        return 2
    if settings.modo == "bm25":
        print("RAG_MODO=bm25: no hay nada que ingestar.")
        return 0

    indice = await IndicePinecone.abrir(settings, Embedder(crear_embeddings(settings), settings), crear=True)
    try:
        resumen = await indice.sincronizar(corpus.fragmentos)
        print(json.dumps(resumen.model_dump(), ensure_ascii=False, indent=2))
        if args.verificar:
            if resumen.nuevos_o_cambiados:
                # La cuota gratuita de embeddings es por minuto: la ingesta recién la usó.
                print("Esperando 60 s a que se renueve la cuota de embeddings antes de verificar...")
                await asyncio.sleep(60)
            # Pinecone es eventualmente consistente: los vectores recién subidos tardan unos segundos en verse.
            for _ in range(20):
                if await indice.contar() == len(corpus.fragmentos):
                    break
                await asyncio.sleep(3)
            for ambito, consulta in PRUEBAS:
                resultados = await indice.consultar(consulta, [ambito], 3)
                print(f"\n[{ambito}] {consulta}")
                for fid, score in resultados:
                    print(f"  {score:.3f}  {fid}  ({corpus.fragmento(fid).seccion if corpus.fragmento(fid) else '¿?'})")
    finally:
        await indice.cerrar()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
