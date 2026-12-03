"""Evaluación cuantitativa del recuperador: BM25 vs. vectorial (Pinecone) vs. híbrido (RRF).

    python scripts/evaluar_rag.py

Usa eval/golden_set.json y el índice real de Pinecone. Métricas por modo, con k = el que reciben
los agentes (4): Recall@k (fracción de relevantes recuperados), Hit@k (al menos uno) y MRR
(1/posición del primer relevante). Guarda el detalle en evidencia/final/evaluacion_rag.json.
"""

import asyncio
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from due_diligence.config import dd_settings_from_env  # noqa: E402
from due_diligence.corpus import Corpus  # noqa: E402
from due_diligence.rag import abrir_recuperador, fusionar_rrf, rag_settings_from_env  # noqa: E402

MODOS = ("bm25", "vectorial", "hibrido")


def metricas(recuperados: list[str], relevantes: list[str]) -> dict[str, float]:
    encontrados = [r for r in relevantes if r in recuperados]
    primera = next((i for i, fid in enumerate(recuperados, start=1) if fid in relevantes), None)
    return {
        "recall": len(encontrados) / len(relevantes),
        "hit": 1.0 if encontrados else 0.0,
        "mrr": 1 / primera if primera else 0.0,
    }


def hibrido(lexicos: list[str], vectoriales: list[str], p_bm25: float, p_vec: float, c: int, k: int) -> list[str]:
    return [fid for fid, _ in fusionar_rrf([(lexicos, p_bm25), (vectoriales, p_vec)], c)][:k]


def promedio(filas: list[dict[str, float]], clave: str) -> float:
    return round(sum(f[clave] for f in filas) / len(filas), 3) if filas else 0.0


async def main() -> int:
    load_dotenv(RAIZ / ".env")
    golden = json.loads((RAIZ / "eval" / "golden_set.json").read_text(encoding="utf-8"))
    k = golden["k"]
    settings = rag_settings_from_env()
    if settings.modo != "hibrido":
        print("La evaluación compara contra Pinecone: necesita RAG_MODO=hibrido.", file=sys.stderr)
        return 2
    corpus = Corpus.desde_directorio(dd_settings_from_env().data_dir)
    recuperador = await abrir_recuperador(corpus, settings)
    detalle = []
    try:
        for item in golden["consultas"]:
            ambitos = tuple(item["ambitos"])
            # Los mismos candidatos que usa el recuperador (settings.candidatos por rama); la fusión se
            # hace con la misma función, así el barrido de pesos no gasta llamadas extra.
            lexicos = [f.id for f in corpus.buscar(item["consulta"], ambitos, k=settings.candidatos)]
            vectoriales = [fid for fid, _ in await recuperador.indice.consultar(item["consulta"], ambitos, settings.candidatos)]
            ids = {
                "bm25": lexicos[:k],
                "vectorial": vectoriales[:k],
                "hibrido": hibrido(lexicos, vectoriales, settings.peso_bm25, settings.peso_vectorial, settings.rrf_c, k),
            }
            detalle.append(
                {**item, "candidatos": {"bm25": lexicos, "vectorial": vectoriales}, "recuperados": ids,
                 "metricas": {m: metricas(ids[m], item["relevantes"]) for m in MODOS}}
            )
    finally:
        await recuperador.cerrar()

    resumen = {}
    for grupo in ("todas", "parafrasis", "exacta"):
        filas = [d for d in detalle if grupo == "todas" or d["tipo"] == grupo]
        resumen[grupo] = {
            m: {c: promedio([d["metricas"][m] for d in filas], c) for c in ("recall", "hit", "mrr")} | {"n": len(filas)}
            for m in MODOS
        }

    print(f"k = {k} · {len(detalle)} consultas · índice {settings.pinecone_index} ({settings.embeddings_id})\n")
    print(f"{'grupo':<11} {'modo':<10} {'Recall@k':>9} {'Hit@k':>7} {'MRR':>7}")
    for grupo, por_modo in resumen.items():
        for modo, m in por_modo.items():
            print(f"{grupo + ' (' + str(m['n']) + ')':<11} {modo:<10} {m['recall']:>9.3f} {m['hit']:>7.3f} {m['mrr']:>7.3f}")
    print("\nBarrido del peso de BM25 en el híbrido (peso vectorial = 1 - peso BM25), todas las consultas:")
    print(f"{'peso bm25':>9} {'Recall@k':>9} {'MRR':>7} {'Recall exactas':>15}")
    barrido = []
    for decimo in range(0, 11):
        p = decimo / 10
        filas = [metricas(hibrido(d["candidatos"]["bm25"], d["candidatos"]["vectorial"], p, 1 - p, settings.rrf_c, k), d["relevantes"]) | {"tipo": d["tipo"]} for d in detalle]
        fila = {"peso_bm25": p, "recall": promedio(filas, "recall"), "mrr": promedio(filas, "mrr"),
                "recall_exactas": promedio([f for f in filas if f["tipo"] == "exacta"], "recall")}
        barrido.append(fila)
        print(f"{p:>9.1f} {fila['recall']:>9.3f} {fila['mrr']:>7.3f} {fila['recall_exactas']:>15.3f}")
    fallas = [d for d in detalle if d["metricas"]["hibrido"]["hit"] == 0]
    for d in fallas:
        print(f"\n✘ híbrido sin relevantes: {d['consulta']} -> {d['recuperados']['hibrido']}")

    salida = RAIZ / "evidencia" / "final" / "evaluacion_rag.json"
    salida.write_text(
        json.dumps({"k": k, "indice": settings.pinecone_index, "embeddings": settings.embeddings_id,
                    "rrf_c": settings.rrf_c, "pesos": [settings.peso_bm25, settings.peso_vectorial],
                    "resumen": resumen, "barrido_pesos": barrido, "detalle": detalle}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nDetalle: {salida.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
