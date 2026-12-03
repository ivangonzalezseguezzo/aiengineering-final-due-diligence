"""Contratos de salida de la API: cada endpoint JSON declara su `response_model`.

FastAPI valida y serializa la respuesta con estos modelos, así que un campo con el tipo equivocado
(por ejemplo, un `costo_usd` que llegue como texto desde Redis) falla en el servidor con un 500
explícito en vez de llegar mal al cliente. También son el esquema que publica /docs (OpenAPI).

Las entradas están en `app.main.CrearTarea` y `app.hitl.PedidoAprobacion`.
"""

from typing import Any

from pydantic import BaseModel, Field

from app.hitl import PedidoAprobacion
from app.jobs import Estado
from due_diligence.state import AccionHumana, Criticidad


class Links(BaseModel):
    estado: str
    informe: str
    eventos: str
    aprobar: str


class Health(BaseModel):
    estado: str = Field(description="ok | degradado")
    redis: str
    observabilidad: dict[str, Any] = Field(description="Destino de las trazas (LangSmith) y proyecto")
    startups: dict[str, str] = Field(description="id → nombre de las startups del data room")


class TareaCreada(BaseModel):
    job_id: str
    estado: Estado
    startup: str
    links: Links


class UsoAgente(BaseModel):
    llamadas: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    tokens_cache: int = 0


class UsoLLM(BaseModel):
    por_agente: dict[str, UsoAgente] = Field(default_factory=dict)
    por_modelo: dict[str, UsoAgente] = Field(default_factory=dict)
    por_agente_modelo: dict[str, dict[str, UsoAgente]] = Field(default_factory=dict)
    total: UsoAgente = Field(default_factory=UsoAgente)


class Costo(BaseModel):
    total_usd: float
    por_modelo: dict[str, float] = Field(default_factory=dict)
    sin_precio: list[str] = Field(default_factory=list, description="Modelos usados que no tienen precio cargado")
    por_agente: dict[str, float] = Field(default_factory=dict)


class Ejecucion(BaseModel):
    """Una corrida del worker sobre el job: la inicial o una reanudación después de la decisión humana."""

    tipo: str = Field(description="iniciar | reanudar")
    inicio: str
    fin: str
    latencia_s: float
    duracion_por_nodo_s: dict[str, float]
    uso_llm: UsoLLM
    costo: Costo
    error: str | None = None


class Job(BaseModel):
    """Estado de un job tal como lo guarda Redis (GET /tasks devuelve una lista de estos)."""

    job_id: str
    startup: str
    estado: Estado
    creado_en: str
    actualizado_en: str
    ejecuciones: int = 0
    rondas_pedidas: int = 0
    llamadas_llm: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    costo_usd: float = 0.0
    latencia_total_s: float = 0.0
    recomendacion: str | None = None
    criticidad: Criticidad | None = None
    aprobacion: dict[str, Any] | None = Field(
        default=None, description="Lo que ve el comité en la pausa (motivos, score, informe preliminar)"
    )
    decision: PedidoAprobacion | None = Field(default=None, description="Última decisión humana registrada")
    decision_final: str | None = Field(default=None, description="APROBADA | RECHAZADA | EMITIDA SIN PAUSA")
    error: str | None = None
    terminado_en: str | None = None
    vencio_en: str | None = Field(default=None, description="Cuándo venció la espera humana (estado expired)")


class JobDetalle(Job):
    ejecuciones_detalle: list[Ejecucion]
    eventos: list[str]
    links: Links


class DecisionRegistrada(BaseModel):
    job_id: str
    estado: Estado
    decision: AccionHumana
    mensaje: str
    links: Links
