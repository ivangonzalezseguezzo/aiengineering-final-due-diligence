"""Recuperador híbrido: BM25 (léxico) + vectorial (Pinecone), fusionados con Reciprocal Rank Fusion.

    consulta ──► BM25 sobre el corpus local (candidatos) ───────┐
             └─► Pinecone, filtrado por ámbito (candidatos) ────┴─► RRF ──► top-k fragmentos

Por qué híbrido en este dominio (ver la evaluación en scripts/evaluar_rag.py y el README):
- BM25 encuentra términos exactos que los embeddings diluyen: "Nota 3", "USD 1.150.000",
  "créditos promocionales", nombres de clientes.
- La búsqueda vectorial encuentra paráfrasis: "¿cuánto dinero le queda?" ≈ "caja disponible / runway",
  "dependencia de pocos clientes" ≈ "concentración de ingresos".
- RRF combina por POSICIÓN, no por score: el score de BM25 y el coseno viven en escalas
  incomparables. score(d) = Σ peso_r / (c + posición_r(d)), con c = 60 (el valor del paper
  original de Cormack et al. y el default de LangChain; ver README, "Parámetros del RAG").

Robustez: si Pinecone o la API de embeddings fallan en medio de un análisis, la búsqueda sigue con
BM25 y lo deja registrado (log + metadata de la traza `degradado=true`). El análisis no se cae por
una búsqueda, y la degradación es visible en LangSmith.
"""

import logging
import time
from collections.abc import Sequence
from typing import Any

from langsmith import traceable

from due_diligence.corpus import Corpus, Fragmento
from due_diligence.rag.config import RAGSettings
from due_diligence.rag.vectorial import IndiceVectorial

logger = logging.getLogger(__name__)


def fusionar_rrf(rankings: Sequence[tuple[Sequence[str], float]], c: int) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion de varios rankings (ids ordenados, peso). Devuelve (id, score) ordenado."""
    puntajes: dict[str, float] = {}
    for ids, peso in rankings:
        for posicion, fid in enumerate(ids, start=1):
            puntajes[fid] = puntajes.get(fid, 0.0) + peso / (c + posicion)
    return sorted(puntajes.items(), key=lambda x: x[1], reverse=True)


def _salida_retriever(salida: dict[str, Any]) -> dict[str, Any]:
    """Formato de documentos que LangSmith muestra como lista en los spans de tipo retriever."""
    return {
        "documents": [
            {"page_content": d["texto"], "type": "Document", "metadata": {k: v for k, v in d.items() if k != "texto"}}
            for d in salida["documentos"]
        ],
        "degradado": salida["degradado"],
    }


class RecuperadorHibrido:
    def __init__(self, corpus: Corpus, indice: IndiceVectorial | None, settings: RAGSettings) -> None:
        self.corpus = corpus
        self.indice = indice
        self.settings = settings

    @property
    def modo(self) -> str:
        return f"hibrido ({self.indice.nombre})" if self.indice else "bm25"

    async def buscar(self, consulta: str, ambitos: tuple[str, ...], k: int = 4) -> list[Fragmento]:
        salida = await self._buscar_trazado(consulta, list(ambitos), k)
        return [f for d in salida["documentos"] if (f := self.corpus.fragmento(d["id"]))]

    @traceable(run_type="retriever", name="recuperador_hibrido", process_outputs=_salida_retriever)
    async def _buscar_trazado(self, consulta: str, ambitos: list[str], k: int) -> dict[str, Any]:
        inicio = time.perf_counter()
        n = self.settings.candidatos
        lexicos = [f.id for f in self.corpus.buscar(consulta, tuple(ambitos), k=n)]
        vectoriales: list[str] = []
        degradado = False
        if self.indice is not None:
            try:
                vectoriales = [fid for fid, _ in await self.indice.consultar(consulta, ambitos, n)]
            except Exception as exc:  # red, cuota de embeddings, Pinecone caído: se sigue con BM25
                degradado = True
                logger.warning("Búsqueda vectorial fallida (%s: %s): se usa solo BM25", type(exc).__name__, str(exc)[:200])

        if vectoriales:
            fusion = fusionar_rrf(
                [(lexicos, self.settings.peso_bm25), (vectoriales, self.settings.peso_vectorial)], self.settings.rrf_c
            )
        else:
            fusion = [(fid, 0.0) for fid in lexicos]

        documentos = []
        for fid, score in fusion:
            fragmento = self.corpus.fragmento(fid)
            if fragmento is None:  # el índice tiene un id que el corpus local ya no tiene: falta re-ingestar
                logger.warning("Pinecone devolvió '%s', que no está en el corpus local: corré scripts/ingestar.py", fid)
                continue
            documentos.append(
                {
                    "id": fid,
                    "documento": fragmento.titulo,
                    "seccion": fragmento.seccion,
                    "texto": fragmento.texto,
                    "score_rrf": round(score, 5),
                    "via": "+".join(v for v, ids in (("bm25", lexicos), ("vectorial", vectoriales)) if fid in ids),
                }
            )
            if len(documentos) == k:
                break
        logger.debug("RAG %s: %d léxicos, %d vectoriales -> %d", self.modo, len(lexicos), len(vectoriales), len(documentos))
        return {"documentos": documentos, "degradado": degradado, "latencia_ms": round((time.perf_counter() - inicio) * 1000, 1)}

    async def cerrar(self) -> None:
        if self.indice is not None:
            await self.indice.cerrar()
