"""
explainer.py — Genera la razón legible de cada decisión de asignación.

v1.0: texto determinístico basado en reglas.
v2.0 (pendiente): llamada a LLM para razón en lenguaje más natural.
"""

from __future__ import annotations

import pandas as pd
from engine.loader import Config


RAZONES_SIN_ACCION = {
    "sin_elegibles":   "Sin productos elegibles: todas las combinaciones producto-canal fueron descartadas por las reglas activas.",
    "sin_cupo":        "Sin cupo disponible en ningún canal en esta corrida.",
}


def generar_razones(
    parrilla: pd.DataFrame,
    scored: pd.DataFrame,
    config: Config,
) -> pd.DataFrame:
    """
    Añade la columna 'razon' a la parrilla de asignación.

    Para clientes asignados: explica el canal elegido y los productos.
    Para clientes sin acción: indica si fue por falta de elegibilidad o de cupo.
    """

    params = config.parametros

    # Clientes que tenían al menos una opción elegible
    clientes_con_opciones = set(scored["id_cliente"].unique())

    razones: list[str] = []

    for _, fila in parrilla.iterrows():
        if fila["estado"] == "asignado":
            canal = fila["canal"]
            campana_1 = fila["campana_1"]
            campana_2 = fila["campana_2"]
            score = round(fila["score_final_max"], 3)
            ve = round(fila["valor_esperado_asignado"], 4)

            productos_str = campana_1
            if pd.notna(campana_2):
                productos_str += f" + {campana_2}"

            razones.append(
                f"Asignado por {canal} con {productos_str}. "
                f"Score final: {score}. Valor esperado: {ve}. "
                f"Canal elegido por {'mayor score de canal' if params.criterio_canal == 'score_canal' else 'orden de preferencia'} "
                f"con cupo disponible."
            )
        else:
            if fila["id_cliente"] in clientes_con_opciones:
                razones.append(RAZONES_SIN_ACCION["sin_cupo"])
            else:
                razones.append(RAZONES_SIN_ACCION["sin_elegibles"])

    parrilla = parrilla.copy()
    parrilla["razon"] = razones
    return parrilla
