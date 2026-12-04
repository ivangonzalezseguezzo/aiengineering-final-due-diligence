"""Configuración del RAG híbrido (variables de entorno, validadas con Pydantic).

Nada de nombres de índice ni de modelos escritos en el código de negocio: el índice de Pinecone es
OBLIGATORIO por entorno (`PINECONE_INDEX`) y el modelo de embeddings se lee de `EMBEDDINGS_MODEL`
(con un valor por defecto documentado en el .env.example).

Modos:
- `hibrido` (producción): BM25 en memoria + búsqueda vectorial en Pinecone, fusionados con RRF.
- `bm25`: solo léxico. Para tests offline o para correr sin cuenta de Pinecone; el worker lo
  avisa en el log al arrancar, no es un fallback silencioso.
"""

import os
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, model_validator

EMBEDDINGS_KEYS: dict[str, tuple[str, ...]] = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openai": ("OPENAI_API_KEY",),
}


class RAGSettings(BaseModel):
    modo: Literal["hibrido", "bm25"] = "hibrido"

    embeddings_provider: Literal["gemini", "openai"] = "gemini"
    embeddings_model: str | None = Field(default=None, min_length=1, description="EMBEDDINGS_MODEL (obligatorio en modo híbrido)")
    embeddings_dim: int = Field(
        default=768, ge=64, le=3072, description="Dimensión pedida al modelo (Matryoshka): 768 rinde casi igual que 3072"
    )
    embeddings_api_key: SecretStr | None = Field(default=None, repr=False)

    pinecone_api_key: SecretStr | None = Field(default=None, repr=False)
    pinecone_index: str | None = Field(default=None, pattern=r"^[a-z0-9-]{1,45}$")
    pinecone_namespace: str = Field(default="corpus", min_length=1)
    pinecone_cloud: str = "aws"
    pinecone_region: str = "us-east-1"

    peso_bm25: float = Field(default=0.2, ge=0, le=1, description="Elegido con el barrido de scripts/evaluar_rag.py")
    peso_vectorial: float = Field(default=0.8, ge=0, le=1)
    rrf_c: int = Field(default=60, ge=1, le=1000, description="Constante de Reciprocal Rank Fusion")
    candidatos: int = Field(default=10, ge=1, le=50, description="Candidatos que aporta cada recuperador antes de fusionar")
    cache_consultas: int = Field(default=512, ge=0, description="Embeddings de consultas cacheados por proceso")

    @model_validator(mode="after")
    def requisitos_del_modo(self) -> "RAGSettings":
        if self.modo == "bm25":
            return self
        faltan = []
        if not self.pinecone_index:
            faltan.append("PINECONE_INDEX")
        if not self.embeddings_model:
            faltan.append("EMBEDDINGS_MODEL")
        if self.pinecone_api_key is None or not self.pinecone_api_key.get_secret_value():
            faltan.append("PINECONE_API_KEY")
        if self.embeddings_api_key is None or not self.embeddings_api_key.get_secret_value():
            faltan.append(" o ".join(EMBEDDINGS_KEYS[self.embeddings_provider]))
        if faltan:
            raise ValueError(f"RAG_MODO=hibrido necesita {', '.join(faltan)} (o usá RAG_MODO=bm25 para correr sin Pinecone)")
        if self.peso_bm25 + self.peso_vectorial == 0:
            raise ValueError("RAG_PESO_BM25 y RAG_PESO_VECTORIAL no pueden ser ambos 0")
        return self

    @property
    def embeddings_id(self) -> str:
        """Identifica el espacio vectorial; se guarda como tag del índice y se verifica al abrirlo."""
        return f"{self.embeddings_provider}:{self.embeddings_model}:{self.embeddings_dim}"


def rag_settings_from_env(**overrides: Any) -> RAGSettings:
    variables = {
        "modo": "RAG_MODO",
        "embeddings_provider": "EMBEDDINGS_PROVIDER",
        "embeddings_model": "EMBEDDINGS_MODEL",
        "embeddings_dim": "EMBEDDINGS_DIM",
        "pinecone_api_key": "PINECONE_API_KEY",
        "pinecone_index": "PINECONE_INDEX",
        "pinecone_namespace": "PINECONE_NAMESPACE",
        "pinecone_cloud": "PINECONE_CLOUD",
        "pinecone_region": "PINECONE_REGION",
        "peso_bm25": "RAG_PESO_BM25",
        "peso_vectorial": "RAG_PESO_VECTORIAL",
        "rrf_c": "RAG_RRF_C",
        "candidatos": "RAG_CANDIDATOS",
    }
    data: dict[str, Any] = {campo: os.getenv(var) for campo, var in variables.items()}
    data = {k: v.strip() for k, v in data.items() if v not in (None, "")}
    provider = data.get("embeddings_provider", "gemini").lower()
    data["embeddings_api_key"] = next((os.getenv(n) for n in EMBEDDINGS_KEYS.get(provider, ()) if os.getenv(n)), None)
    data.update(overrides)
    return RAGSettings.model_validate({k: v for k, v in data.items() if v is not None})
