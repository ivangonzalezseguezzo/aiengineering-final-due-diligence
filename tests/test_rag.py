"""RAG híbrido: fusión RRF, aislamiento por ámbito, degradación a BM25, caché y configuración.

Offline: el índice vectorial es el de memoria con embeddings falsos deterministas (bolsa de
palabras), así que no hace falta Pinecone ni la API de embeddings.
"""

import hashlib

import pytest
from langchain_core.embeddings import Embeddings
from pydantic import ValidationError

from due_diligence.corpus import AMBITO_FONDO, AMBITO_MERCADO
from due_diligence.lexico import tokenizar
from due_diligence.rag import Embedder, IndiceMemoria, RAGSettings, RecuperadorHibrido, fusionar_rrf, vectorial

DIM = 64


class EmbeddingsFalsos(Embeddings):
    """Bolsa de palabras hasheada: textos con palabras en común quedan cerca."""

    def __init__(self) -> None:
        self.llamadas_consulta = 0
        self.fallos_pendientes = 0

    def _vector(self, texto: str) -> list[float]:
        v = [0.0] * DIM
        for token in tokenizar(texto):
            v[int(hashlib.md5(token.encode()).hexdigest(), 16) % DIM] += 1.0
        return v

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)

    async def aembed_documents(self, texts: list[str], **_) -> list[list[float]]:
        if self.fallos_pendientes:
            self.fallos_pendientes -= 1
            raise RuntimeError("429 RESOURCE_EXHAUSTED. Please retry in 0.01s.")
        return self.embed_documents(texts)

    async def aembed_query(self, text: str, **_) -> list[float]:
        self.llamadas_consulta += 1
        return self._vector(text)


class IndiceCaido:
    nombre = "caido"

    async def consultar(self, consulta, ambitos, k):
        raise ConnectionError("Pinecone no responde")

    async def cerrar(self):
        return None


@pytest.fixture
def settings() -> RAGSettings:
    return RAGSettings(modo="bm25", embeddings_provider="openai")


@pytest.fixture
async def recuperador(corpus, settings) -> RecuperadorHibrido:
    embedder = Embedder(EmbeddingsFalsos(), settings)
    indice = await IndiceMemoria.desde_fragmentos(corpus.fragmentos, embedder)
    return RecuperadorHibrido(corpus, indice, settings)


def test_rrf_premia_lo_que_aparece_en_los_dos_rankings():
    fusion = fusionar_rrf([(["a", "b", "c"], 0.5), (["c", "d", "a"], 0.5)], c=60)
    ids = [fid for fid, _ in fusion]
    assert ids[:2] == ["a", "c"]  # están en ambas listas
    assert set(ids) == {"a", "b", "c", "d"}
    assert fusion[0][1] == pytest.approx(0.5 / 61 + 0.5 / 63)


def test_rrf_respeta_los_pesos():
    solo_vectorial = fusionar_rrf([(["a"], 0.0), (["b"], 1.0)], c=60)
    assert solo_vectorial[0][0] == "b"


async def test_hibrido_no_mezcla_data_rooms(recuperador):
    fragmentos = await recuperador.buscar("caja disponible y runway en meses", ("vozactiva",), k=4)
    assert fragmentos
    assert all(f.ambito == "vozactiva" for f in fragmentos)


async def test_hibrido_busca_en_mercado_y_fondo(recuperador):
    fragmentos = await recuperador.buscar("ticket de inversión del fondo", (AMBITO_MERCADO, AMBITO_FONDO), k=4)
    assert any(f.ambito == AMBITO_FONDO for f in fragmentos)
    assert all(f.ambito in (AMBITO_MERCADO, AMBITO_FONDO) for f in fragmentos)


async def test_salida_trazada_indica_por_que_via_llego_cada_fragmento(recuperador):
    salida = await recuperador._buscar_trazado("caja runway", ["vozactiva"], 4)
    assert salida["degradado"] is False
    assert {d["via"] for d in salida["documentos"]} <= {"bm25", "vectorial", "bm25+vectorial"}
    assert len(salida["documentos"]) <= 4


async def test_si_pinecone_falla_degrada_a_bm25(corpus, settings):
    recuperador = RecuperadorHibrido(corpus, IndiceCaido(), settings)
    salida = await recuperador._buscar_trazado("caja runway", ["vozactiva"], 4)
    assert salida["degradado"] is True
    assert salida["documentos"]
    assert all(d["via"] == "bm25" for d in salida["documentos"])


async def test_corpus_abuscar_delega_en_el_recuperador(corpus, recuperador):
    assert await corpus.abuscar("caja", ("vozactiva",)) == corpus.buscar("caja", ("vozactiva",))  # sin recuperador: BM25
    corpus.usar_recuperador(recuperador)
    try:
        hibrido = await corpus.abuscar("caja", ("vozactiva",))
        assert hibrido == await recuperador.buscar("caja", ("vozactiva",))
    finally:
        corpus.usar_recuperador(None)


async def test_cache_de_consultas_evita_embeber_dos_veces(settings):
    falsos = EmbeddingsFalsos()
    embedder = Embedder(falsos, settings)
    await embedder.consulta("Caja  disponible")
    await embedder.consulta("caja disponible")
    assert falsos.llamadas_consulta == 1


async def test_ingesta_reintenta_ante_429(settings, monkeypatch):
    falsos = EmbeddingsFalsos()
    falsos.fallos_pendientes = 1
    monkeypatch.setattr(vectorial, "_espera_sugerida", lambda _msg: 0)
    vectores = await Embedder(falsos, settings).documentos(["uno", "dos", "tres"], lote=2)
    assert len(vectores) == 3


def test_modo_hibrido_exige_indice_y_claves():
    with pytest.raises(ValidationError, match="PINECONE_INDEX"):
        RAGSettings(modo="hibrido", embeddings_api_key="x", pinecone_api_key="y")
    with pytest.raises(ValidationError, match="PINECONE_API_KEY"):
        RAGSettings(modo="hibrido", embeddings_api_key="x", pinecone_index="indice")
    with pytest.raises(ValidationError, match="EMBEDDINGS_MODEL"):
        RAGSettings(modo="hibrido", embeddings_api_key="x", pinecone_api_key="y", pinecone_index="indice")
    ok = RAGSettings(
        modo="hibrido", embeddings_api_key="x", pinecone_api_key="y", pinecone_index="indice", embeddings_model="emb-x"
    )
    assert ok.embeddings_id == "gemini:emb-x:768"


def test_nombre_de_indice_invalido():
    with pytest.raises(ValidationError):
        RAGSettings(modo="bm25", pinecone_index="Indice_Con_Mayusculas")
