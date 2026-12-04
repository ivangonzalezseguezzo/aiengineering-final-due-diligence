"""Costo propio de cada ejecución (FinOps): tokens por modelo × precio de lista del proveedor.

Es el respaldo del costo que calcula LangSmith: si la plataforma no conoce el precio de un modelo
nuevo, este número igual queda en el job (`GET /tasks/{id}`) y en el informe de la prueba de carga.

Los precios no están en el código: se leen de `precios_modelos.json` (al lado de este módulo, o la
ruta de PRECIOS_MODELOS_ARCHIVO), con la fuente y la fecha de verificación. En el plan gratuito estos
modelos no se cobran: el costo informado es lo que costaría la misma corrida en el plan pago.
"""

import json
import os
from pathlib import Path
from typing import Any

ARCHIVO_PRECIOS = Path(__file__).with_name("precios_modelos.json")


def _cargar_precios() -> dict[str, tuple[float, float, float]]:
    """modelo -> (entrada, salida, entrada leída de caché), en USD por millón de tokens."""
    ruta = Path(os.getenv("PRECIOS_MODELOS_ARCHIVO") or ARCHIVO_PRECIOS)
    modelos = json.loads(ruta.read_text(encoding="utf-8"))["modelos"]
    return {nombre: (p["entrada"], p["salida"], p["entrada_cache"]) for nombre, p in modelos.items()}


# La caché implícita de Gemini cobra los tokens de entrada repetidos ~10 veces menos: el
# investigador y el crítico reenvían prompts largos en cada ronda, así que pesa en el total.
PRECIOS_USD_POR_MILLON: dict[str, tuple[float, float, float]] = _cargar_precios()


def precio_de(modelo: str) -> tuple[float, float, float] | None:
    """Precio del modelo; tolera el prefijo "models/" y sufijos de versión ("-preview", "-001")."""
    nombre = modelo.removeprefix("models/")
    candidatos = [clave for clave in PRECIOS_USD_POR_MILLON if nombre.startswith(clave)]
    return PRECIOS_USD_POR_MILLON[max(candidatos, key=len)] if candidatos else None


def costo_usd(por_modelo: dict[str, dict[str, int]]) -> dict[str, Any]:
    """Costo total y por modelo a partir del uso que mide `tracing.ContadorLLM`."""
    detalle: dict[str, float] = {}
    sin_precio: list[str] = []
    for modelo, uso in por_modelo.items():
        precio = precio_de(modelo)
        if precio is None:
            sin_precio.append(modelo)
            continue
        entrada, salida, cache = precio
        leidos_de_cache = min(uso.get("tokens_cache", 0), uso.get("tokens_entrada", 0))
        total = (uso.get("tokens_entrada", 0) - leidos_de_cache) * entrada + leidos_de_cache * cache + uso.get("tokens_salida", 0) * salida
        detalle[modelo] = round(total / 1_000_000, 6)
    return {"total_usd": round(sum(detalle.values()), 6), "por_modelo": detalle, "sin_precio": sin_precio}


def costo_por_agente(por_agente_modelo: dict[str, dict[str, dict[str, int]]]) -> dict[str, float]:
    """Costo de cada nodo/agente (supervisor, investigador, analista, crítico), de mayor a menor.

    Responde "¿qué nodo cuesta más?" sin abrir LangSmith; en el dashboard, el mismo corte es el
    costo agrupado por la metadata `langgraph_node`.
    """
    costos = {agente: costo_usd(por_modelo)["total_usd"] for agente, por_modelo in por_agente_modelo.items()}
    return dict(sorted(costos.items(), key=lambda x: x[1], reverse=True))
