"""Piezas compartidas por los especialistas: contratos de salida de las herramientas y formato del contexto.

Entradas y salidas de las herramientas son Pydantic: la entrada la valida el `args_schema` de cada
@tool (ver los `*Input` de cada agente) y la salida se arma con los modelos de este módulo, que se
serializan a JSON para el LLM (`salida`). Así un cambio de forma en una herramienta rompe un test en
vez de confundir al agente en producción.
"""

import json
from typing import Any

from pydantic import BaseModel, ConfigDict

from due_diligence.corpus import Fragmento
from due_diligence.state import METRICAS, Correccion, Critica, Discrepancia, Investigacion

# --- Contratos de salida de las herramientas --------------------------------------------------


class SalidaHerramienta(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorHerramienta(SalidaHerramienta):
    """Error devuelto como dato (no excepción): el agente lo lee y corrige en la ronda siguiente."""

    error: str
    sugerencia: str
    campos: list[dict[str, Any]] | None = None
    faltan: list[str] | None = None


class FragmentoSalida(SalidaHerramienta):
    id: str
    documento: str
    seccion: str
    texto: str
    url: str | None = None


class ResultadoBusqueda(SalidaHerramienta):
    total: int
    fragmentos: list[FragmentoSalida]
    origen: str | None = None


class Rechazo(SalidaHerramienta):
    """Un ítem que la herramienta no aceptó, con el motivo y cómo corregirlo."""

    error: str
    sugerencia: str
    metrica: str | None = None
    valor: float | None = None
    afirmacion: str | None = None
    titulo: str | None = None
    correccion: str | None = None


class MetricaAceptada(SalidaHerramienta):
    metrica: str
    valor: float
    fuente: str


class ResultadoMetricas(SalidaHerramienta):
    aceptadas: list[MetricaAceptada]
    rechazadas: list[Rechazo]
    faltan_todavia: list[str]


class HallazgoAceptado(SalidaHerramienta):
    tema: str
    fuente: str


class ResultadoHallazgos(SalidaHerramienta):
    aceptados: list[HallazgoAceptado]
    rechazados: list[Rechazo]


class ObservacionAceptada(SalidaHerramienta):
    red_flag: str | None = None
    fuente: str | None = None
    correccion: str | None = None
    para: str | None = None


class ResultadoObservaciones(SalidaHerramienta):
    aceptadas: list[ObservacionAceptada]
    rechazadas: list[Rechazo]
    siguiente_paso: str


class ResultadoContraste(SalidaHerramienta):
    discrepancias: list[Discrepancia]
    total: int


class ResultadoCalculo(SalidaHerramienta):
    resultado: dict[str, Any]
    autocompletadas: list[str]


def salida(modelo: SalidaHerramienta) -> str:
    """Serializa la salida validada para el LLM (sin los campos opcionales vacíos)."""
    return modelo.model_dump_json(exclude_none=True)


def a_json(datos: Any) -> str:
    return json.dumps(datos, ensure_ascii=False, default=str)


def error(mensaje: str, sugerencia: str, **extra: Any) -> str:
    return salida(ErrorHerramienta(error=mensaje, sugerencia=sugerencia, **extra))


def fragmentos_a_json(fragmentos: list[Fragmento], origen: str | None = None) -> str:
    return salida(ResultadoBusqueda(
        total=len(fragmentos), origen=origen,
        fragmentos=[FragmentoSalida(**f.como_dict(), url=f.documento if origen else None) for f in fragmentos],
    ))  # fmt: skip


def correcciones_pendientes(critica: Critica | None, agente: str, atendidas: list[str]) -> list[Correccion]:
    if critica is None:
        return []
    return [c for c in critica.correcciones if c.agente_afectado == agente and c.id not in atendidas]


def formatear_correcciones(correcciones: list[Correccion]) -> str:
    if not correcciones:
        return "(ninguna)"
    lineas = []
    for c in correcciones:
        dato = f" Registrá {c.metrica} = {c.valor_correcto:g}." if c.metrica and c.valor_correcto is not None else ""
        evidencia = f' Evidencia: "{c.cita}" [{c.fuente}]' if c.cita else ""
        lineas.append(f"- {c.id} ({c.severidad}): {c.descripcion}{dato}{evidencia}")
    return "\n".join(lineas)


def formatear_metricas(investigacion: Investigacion | None, *, con_definicion: bool = False) -> str:
    if investigacion is None or not investigacion.metricas:
        return "(ninguna)"
    lineas = []
    for nombre, m in investigacion.metricas.items():
        definicion = f" — {METRICAS[nombre]}" if con_definicion else ""
        lineas.append(f"- {nombre} = {m.valor:g}{definicion} [fuente: {m.fuente}]")
    return "\n".join(lineas)


def formatear_hallazgos(investigacion: Investigacion | None) -> str:
    if investigacion is None or not investigacion.hallazgos:
        return "(ninguno)"
    return "\n".join(f"- ({h.tema}) {h.afirmacion} [fuente: {h.fuente}]" for h in investigacion.hallazgos)


def vocabulario() -> str:
    return "\n".join(f"- {nombre}: {definicion}" for nombre, definicion in METRICAS.items())
