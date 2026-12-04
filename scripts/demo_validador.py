"""Demo de corrección de errores: el supervisor intenta cerrar antes de tiempo y el validador lo frena.

    python scripts/demo_validador.py              # VozActiva
    python scripts/demo_validador.py contralia

En el camino feliz real el supervisor híbrido nunca cierra antes de tiempo (el orden lo decide el
código), así que el rechazo del validador no se ve en una corrida normal. Para mostrarlo con
agentes reales, este script cambia UNA sola pieza: las tres primeras decisiones del LLM del
supervisor siguen un guion (investigador -> analista -> "finalizar" sin crítica). Todo lo demás
es el sistema real: los especialistas con Gemini y el RAG híbrido, el validador, las guardas, el
triage, la pausa humana y la aprobación. Desde la cuarta decisión, el supervisor es Gemini.

Recorrido esperado:
    supervisor delega -> investigador -> analista -> supervisor "finalizar" (prematuro)
    -> validador RECHAZA (falta la crítica) -> vuelve al supervisor -> crítico
    -> validador aprueba -> informe -> triage -> pausa humana -> aprobación -> cierre
"""

import asyncio
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from app.graph import config_hilo, crear_grafo  # noqa: E402
from app.worker import PEDIDO_POR_DEFECTO  # noqa: E402
from due_diligence.agents.supervisor import DecisionSupervisor  # noqa: E402
from due_diligence.config import dd_settings_from_env  # noqa: E402
from due_diligence.costos import costo_usd  # noqa: E402
from due_diligence.graph import Modelos  # noqa: E402
from due_diligence.llm import get_chat_model_con_respaldo  # noqa: E402
from due_diligence.rag import abrir_recuperador  # noqa: E402
from due_diligence.state import estado_inicial, serializador  # noqa: E402
from due_diligence.tracing import ContadorLLM, describir  # noqa: E402

GUION = [
    DecisionSupervisor(razonamiento="Primero hacen falta datos.", siguiente="investigador", instruccion="Investigá el data room."),
    DecisionSupervisor(razonamiento="Con las métricas, calcular.", siguiente="analista", instruccion="Calculá unit economics y scoring."),
    DecisionSupervisor(razonamiento="Con el score alcanza: cierro ya.", siguiente="finalizar", instruccion=""),  # sin crítica
]


class SupervisorConGuion(BaseChatModel):
    """Devuelve las decisiones del guion y, cuando se acaban, delega en el LLM real."""

    guion: list[DecisionSupervisor]
    real: Any  # el modelo con respaldo (RunnableWithFallbacks)

    @property
    def _llm_type(self) -> str:
        return "supervisor-con-guion"

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> Any:
        raise NotImplementedError("el supervisor solo se usa con salida estructurada")

    def with_structured_output(self, schema: Any, **kwargs: Any) -> RunnableLambda:
        estructurado = self.real.with_structured_output(schema, **kwargs)

        async def decidir(mensajes: Any) -> Any:
            if self.guion:
                return self.guion.pop(0)
            return await estructurado.ainvoke(mensajes)

        return RunnableLambda(lambda _: None, afunc=decidir, name="supervisor")


async def correr(startup: str = "vozactiva", decision: str = "aprobar") -> dict[str, Any]:
    load_dotenv(RAIZ / ".env")
    # Supervisor clásico: consulta al LLM en cada paso (con el híbrido, el código decidiría el orden y
    # el guion no se usaría). "siempre": también este caso pasa por la aprobación humana.
    settings = dd_settings_from_env().model_copy(update={"supervisor_hibrido": False, "hitl_modo": "siempre"})
    real = get_chat_model_con_respaldo()
    modelos = Modelos(supervisor=SupervisorConGuion(guion=list(GUION), real=real), investigador=real, analista=real, critico=real)
    grafo, corpus, settings = crear_grafo(InMemorySaver(serde=serializador()), settings=settings, modelos=modelos)
    recuperador = await abrir_recuperador(corpus)
    contador = ContadorLLM()
    config = {**config_hilo(f"demo-validador-{startup}", settings), "callbacks": [contador],
              "metadata": {"origen": "demo_validador", "startup": startup}}  # fmt: skip
    paso: Any = estado_inicial(startup, PEDIDO_POR_DEFECTO.format(nombre=corpus.startups[startup]))
    try:
        while paso is not None:
            async for actualizacion in grafo.astream(paso, config, stream_mode="updates"):
                for nodo, cambios in actualizacion.items():
                    if nodo == "__interrupt__":
                        r = cambios[0].value
                        print(f"⏸ PAUSA ({r['nivel_riesgo']}): {r['recomendacion']} · esperando al comité")
                        continue
                    for linea in describir(nodo, cambios or {}):
                        print(linea)
            if (await grafo.aget_state(config)).interrupts:
                print(f"▶ el comité decide: {decision}")
                paso = Command(resume={"decision": decision, "comentario": "Revisado en la demo.", "aprobador": "Ana (comité)"})
            else:
                paso = None
    finally:
        await recuperador.cerrar()
    valores = (await grafo.aget_state(config)).values
    validaciones = [a for a in valores["aportes"] if a.agente == "validador"]
    uso = contador.resumen()
    print(f"\nValidaciones: {[v.detalle.split(';')[0] for v in validaciones]}")
    print(f"Final: {valores.get('decision_final')} · {valores.get('recomendacion')} · "
          f"{uso['total']['llamadas']} llamadas al LLM · USD {costo_usd(uso['por_modelo'])['total_usd']:.4f}")  # fmt: skip
    return valores


if __name__ == "__main__":
    asyncio.run(correr(*sys.argv[1:2]))
