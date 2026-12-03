"""RAG híbrido del sistema (Módulos 3 y 4 integrados como herramienta de los agentes)."""

import logging

from due_diligence.corpus import Corpus
from due_diligence.rag.config import RAGSettings, rag_settings_from_env
from due_diligence.rag.recuperador import RecuperadorHibrido, fusionar_rrf
from due_diligence.rag.vectorial import Embedder, IndiceMemoria, IndiceNoDisponible, IndicePinecone, crear_embeddings

logger = logging.getLogger(__name__)

__all__ = [
    "Embedder",
    "IndiceMemoria",
    "IndiceNoDisponible",
    "IndicePinecone",
    "RAGSettings",
    "RecuperadorHibrido",
    "abrir_recuperador",
    "fusionar_rrf",
    "rag_settings_from_env",
]


async def abrir_recuperador(corpus: Corpus, settings: RAGSettings | None = None) -> RecuperadorHibrido:
    """Abre el índice de Pinecone (sin crearlo), verifica que esté al día y lo conecta al corpus.

    Con RAG_MODO=bm25 no abre nada y lo avisa: el sistema funciona, pero sin búsqueda semántica.
    """
    settings = settings or rag_settings_from_env()
    if settings.modo == "bm25":
        logger.warning("RAG_MODO=bm25: las herramientas de búsqueda usan solo BM25 (sin Pinecone)")
        recuperador = RecuperadorHibrido(corpus, None, settings)
    else:
        indice = await IndicePinecone.abrir(settings, Embedder(crear_embeddings(settings), settings))
        try:
            vectores = await indice.contar()
            if vectores == 0:
                raise IndiceNoDisponible(
                    f"el namespace '{settings.pinecone_namespace}' de '{settings.pinecone_index}' está vacío: "
                    "corré  python scripts/ingestar.py"
                )
            if vectores != len(corpus.fragmentos):
                logger.warning(
                    "Pinecone tiene %d vectores y el corpus %d fragmentos: corré  python scripts/ingestar.py",
                    vectores,
                    len(corpus.fragmentos),
                )
        except BaseException:
            await indice.cerrar()
            raise
        recuperador = RecuperadorHibrido(corpus, indice, settings)
        logger.info(
            "RAG híbrido listo: Pinecone '%s/%s' (%d vectores, %s) + BM25, RRF c=%d pesos %.2f/%.2f",
            settings.pinecone_index,
            settings.pinecone_namespace,
            vectores,
            settings.embeddings_id,
            settings.rrf_c,
            settings.peso_bm25,
            settings.peso_vectorial,
        )
    corpus.usar_recuperador(recuperador)
    return recuperador
