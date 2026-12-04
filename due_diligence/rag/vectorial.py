"""Índice vectorial asíncrono: Pinecone Serverless en producción, en memoria para tests y evaluación.

Todo el I/O es no bloqueante:
- embeddings con `aembed_query` / `aembed_documents` del SDK de LangChain del proveedor;
- Pinecone con `PineconeAsyncio` / `IndexAsyncio` (cliente asyncio oficial, sobre aiohttp).

Garantías:
- La dimensión y el modelo de embeddings se guardan como tag del índice y se verifican al abrirlo:
  no se puede consultar un índice que se armó con otro espacio vectorial.
- La ingesta es idempotente: el id del vector es el id estable del fragmento
  (`vozactiva/finanzas#4`), cada vector guarda el hash de su texto y solo se re-embeben los
  fragmentos que cambiaron; los que ya no existen en el corpus se borran.
"""

import asyncio
import hashlib
import logging
import math
import re
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any, Protocol

from langchain_core.embeddings import Embeddings
from pydantic import BaseModel

from due_diligence.corpus import Fragmento
from due_diligence.rag.config import RAGSettings

logger = logging.getLogger(__name__)

TAG_EMBEDDINGS = "embeddings"
LOTE_FETCH = 100


class IndiceNoDisponible(RuntimeError):
    """El índice no existe, está vacío o se armó con otro modelo de embeddings."""


class ResumenIngesta(BaseModel):
    indice: str
    namespace: str
    fragmentos: int
    nuevos_o_cambiados: int
    sin_cambios: int
    borrados: int


def texto_a_embeber(f: Fragmento) -> str:
    """El título y la sección suman contexto al vector ("Caja", "Concentración de clientes")."""
    return f"{f.titulo}\n{f.seccion}\n{f.texto}"


def huella(f: Fragmento, embeddings_id: str) -> str:
    return hashlib.sha256(f"{embeddings_id}\n{texto_a_embeber(f)}".encode()).hexdigest()[:16]


def _tag(valor: str) -> str:
    """Los tags de Pinecone solo admiten letras, números, '_' y '-'."""
    return "".join(c if c.isalnum() or c in "_-" else "-" for c in valor)[:120]


# --- Embeddings -------------------------------------------------------------------------------


def crear_embeddings(settings: RAGSettings) -> Embeddings:
    clave = settings.embeddings_api_key
    match settings.embeddings_provider:
        case "gemini":
            from langchain_google_genai import GoogleGenerativeAIEmbeddings

            return GoogleGenerativeAIEmbeddings(model=settings.embeddings_model, google_api_key=clave)
        case "openai":
            from langchain_openai import OpenAIEmbeddings

            return OpenAIEmbeddings(model=settings.embeddings_model, api_key=clave, dimensions=settings.embeddings_dim)


class Embedder:
    """Embeddings asíncronos con la tarea correcta (consulta vs. documento) y caché de consultas.

    Los agentes repiten consultas parecidas entre rondas y entre análisis: la caché LRU evita
    gastar cuota de embeddings en la misma frase dos veces dentro de un proceso.
    """

    def __init__(self, embeddings: Embeddings, settings: RAGSettings) -> None:
        self.embeddings = embeddings
        self.dim = settings.embeddings_dim
        self.gemini = settings.embeddings_provider == "gemini"
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._max_cache = settings.cache_consultas

    def _extra(self, tarea: str) -> dict[str, Any]:
        # Gemini entrena distinto los vectores de consulta y de documento (como los prefijos "query:"/"passage:" de los modelos E5).
        return {"task_type": tarea, "output_dimensionality": self.dim} if self.gemini else {}

    async def consulta(self, texto: str) -> list[float]:
        clave = " ".join(texto.split()).casefold()
        if (vector := self._cache.get(clave)) is not None:
            self._cache.move_to_end(clave)
            return vector
        vector = await self.embeddings.aembed_query(texto, **self._extra("RETRIEVAL_QUERY"))
        if self._max_cache:
            self._cache[clave] = vector
            if len(self._cache) > self._max_cache:
                self._cache.popitem(last=False)
        return vector

    async def documentos(self, textos: list[str], lote: int = 50, intentos: int = 5) -> list[list[float]]:
        """Embebe en lotes. El plan gratuito de Gemini cuenta cada texto como una request (100/min):
        ante un 429 espera lo que indica la API (retryDelay) y reintenta el mismo lote."""
        vectores: list[list[float]] = []
        for inicio in range(0, len(textos), lote):
            parte = textos[inicio : inicio + lote]
            for intento in range(1, intentos + 1):
                try:
                    vectores += await self.embeddings.aembed_documents(parte, **self._extra("RETRIEVAL_DOCUMENT"))
                    break
                except Exception as exc:
                    if "429" not in str(exc) or intento == intentos:
                        raise
                    espera = _espera_sugerida(str(exc))
                    logger.info("Cuota de embeddings: lote %d esperando %.0fs (intento %d)", inicio // lote + 1, espera, intento)
                    await asyncio.sleep(espera)
        return vectores


def _espera_sugerida(mensaje: str, defecto: float = 30) -> float:
    if m := re.search(r"retry in ([\d.]+)s", mensaje):
        return float(m.group(1)) + 2
    return defecto


# --- Índices ----------------------------------------------------------------------------------


class IndiceVectorial(Protocol):
    nombre: str

    async def consultar(self, consulta: str, ambitos: Sequence[str], k: int) -> list[tuple[str, float]]:
        """(id de fragmento, similitud) de los k más cercanos dentro de los ámbitos pedidos."""
        ...

    async def cerrar(self) -> None: ...


class IndiceMemoria:
    """Mismos fragmentos y embeddings en memoria: para tests y para evaluar sin cuenta de Pinecone."""

    nombre = "memoria"

    def __init__(self, embedder: Embedder) -> None:
        self.embedder = embedder
        self._vectores: dict[str, tuple[str, list[float]]] = {}

    @classmethod
    async def desde_fragmentos(cls, fragmentos: Sequence[Fragmento], embedder: Embedder) -> "IndiceMemoria":
        indice = cls(embedder)
        vectores = await embedder.documentos([texto_a_embeber(f) for f in fragmentos])
        indice._vectores = {f.id: (f.ambito, v) for f, v in zip(fragmentos, vectores, strict=True)}
        return indice

    async def consultar(self, consulta: str, ambitos: Sequence[str], k: int) -> list[tuple[str, float]]:
        q = await self.embedder.consulta(consulta)
        puntajes = [(fid, _coseno(q, v)) for fid, (ambito, v) in self._vectores.items() if ambito in ambitos]
        return sorted(puntajes, key=lambda x: x[1], reverse=True)[:k]

    async def cerrar(self) -> None:
        return None


def _coseno(a: list[float], b: list[float]) -> float:
    norma = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / norma if norma else 0.0


class IndicePinecone:
    """Índice serverless de Pinecone con el cliente asyncio oficial."""

    nombre = "pinecone"

    def __init__(self, pc: Any, index: Any, embedder: Embedder, settings: RAGSettings) -> None:
        self._pc = pc
        self._index = index
        self.embedder = embedder
        self.settings = settings

    @classmethod
    async def abrir(cls, settings: RAGSettings, embedder: Embedder, *, crear: bool = False) -> "IndicePinecone":
        """Abre el índice (y lo crea si `crear`). Verifica dimensión y modelo de embeddings."""
        from pinecone import PineconeAsyncio, ServerlessSpec

        nombre = settings.pinecone_index
        pc = PineconeAsyncio(api_key=settings.pinecone_api_key.get_secret_value())
        try:
            if not await pc.has_index(nombre):
                if not crear:
                    raise IndiceNoDisponible(f"el índice '{nombre}' no existe: corré  python scripts/ingestar.py")
                logger.info("Creando el índice serverless '%s' (dim=%d, cosine)", nombre, settings.embeddings_dim)
                await pc.create_index(
                    name=nombre,
                    dimension=settings.embeddings_dim,
                    metric="cosine",
                    spec=ServerlessSpec(cloud=settings.pinecone_cloud, region=settings.pinecone_region),
                    tags={TAG_EMBEDDINGS: _tag(settings.embeddings_id), "proyecto": "due-diligence"},
                )
            descripcion = await _esperar_listo(pc, nombre)
            if descripcion.dimension != settings.embeddings_dim:
                raise IndiceNoDisponible(
                    f"el índice '{nombre}' tiene dimensión {descripcion.dimension} y EMBEDDINGS_DIM={settings.embeddings_dim}: "
                    "usá otro PINECONE_INDEX o borrá el índice"
                )
            tags = descripcion.tags.to_dict() if hasattr(descripcion.tags, "to_dict") else dict(descripcion.tags or {})
            if tags.get(TAG_EMBEDDINGS) not in (None, _tag(settings.embeddings_id)):
                raise IndiceNoDisponible(
                    f"el índice se armó con '{tags[TAG_EMBEDDINGS]}' y el entorno configura '{settings.embeddings_id}'"
                )
            index = pc.IndexAsyncio(host=descripcion.host)
        except BaseException:
            await pc.close()
            raise
        return cls(pc, index, embedder, settings)

    async def cerrar(self) -> None:
        await self._index.close()
        await self._pc.close()

    async def contar(self) -> int:
        stats = await self._index.describe_index_stats()
        ns = (stats.namespaces or {}).get(self.settings.pinecone_namespace)
        return ns.vector_count if ns else 0

    async def consultar(self, consulta: str, ambitos: Sequence[str], k: int) -> list[tuple[str, float]]:
        vector = await self.embedder.consulta(consulta)
        respuesta = await self._index.query(
            vector=vector,
            top_k=k,
            namespace=self.settings.pinecone_namespace,
            # Filtro duro dentro de Pinecone: el investigador de VozActiva no puede ver el data room de otra startup.
            filter={"ambito": {"$in": list(ambitos)}},
        )
        return [(m.id, float(m.score)) for m in respuesta.matches]

    async def _ids_existentes(self) -> list[str]:
        ids: list[str] = []
        async for pagina in self._index.list(namespace=self.settings.pinecone_namespace):
            ids += [v.id for v in pagina.vectors] if hasattr(pagina, "vectors") else list(pagina)
        return ids

    async def sincronizar(self, fragmentos: Sequence[Fragmento]) -> ResumenIngesta:
        """Ingesta idempotente: embebe solo lo nuevo o cambiado y borra lo que ya no está en el corpus."""
        ns = self.settings.pinecone_namespace
        huellas = {f.id: huella(f, self.settings.embeddings_id) for f in fragmentos}
        existentes = await self._ids_existentes()

        guardadas: dict[str, str] = {}
        for inicio in range(0, len(existentes), LOTE_FETCH):
            respuesta = await self._index.fetch(ids=existentes[inicio : inicio + LOTE_FETCH], namespace=ns)
            guardadas |= {vid: (v.metadata or {}).get("huella", "") for vid, v in respuesta.vectors.items()}

        pendientes = [f for f in fragmentos if guardadas.get(f.id) != huellas[f.id]]
        if pendientes:
            vectores = await self.embedder.documentos([texto_a_embeber(f) for f in pendientes])
            payload = [
                {
                    "id": f.id,
                    "values": v,
                    "metadata": {
                        "ambito": f.ambito,
                        "documento": f.documento,
                        "titulo": f.titulo,
                        "seccion": f.seccion,
                        "texto": f.texto,
                        "huella": huellas[f.id],
                    },
                }
                for f, v in zip(pendientes, vectores, strict=True)
            ]
            await self._index.upsert(vectors=payload, namespace=ns, batch_size=100, show_progress=False)
        obsoletos = sorted(set(existentes) - set(huellas))
        for inicio in range(0, len(obsoletos), 1000):
            await self._index.delete(ids=obsoletos[inicio : inicio + 1000], namespace=ns)
        return ResumenIngesta(
            indice=self.settings.pinecone_index,
            namespace=ns,
            fragmentos=len(fragmentos),
            nuevos_o_cambiados=len(pendientes),
            sin_cambios=len(fragmentos) - len(pendientes),
            borrados=len(obsoletos),
        )


async def _esperar_listo(pc: Any, nombre: str, timeout_s: float = 120) -> Any:
    limite = asyncio.get_running_loop().time() + timeout_s
    while True:
        descripcion = await pc.describe_index(nombre)
        if getattr(descripcion.status, "ready", False):
            return descripcion
        if asyncio.get_running_loop().time() > limite:
            raise IndiceNoDisponible(f"el índice '{nombre}' no quedó listo en {timeout_s:.0f}s")
        logger.info("Esperando a que el índice '%s' esté listo...", nombre)
        await asyncio.sleep(3)
