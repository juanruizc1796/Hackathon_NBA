"""
allocator.py — Capa 3 del motor NBA: asignación global con cupos.

Recibe la tabla de combinaciones scored (salida de scorer.py) y decide,
para cada cliente, qué canal y qué productos asignar, respetando:
  - Un solo canal por cliente por corrida (R13)
  - Cupo máximo por canal (R16)
  - Máximo de productos por canal (R14)

Algoritmo: heurística de valor marginal
  En lugar de asignar en orden de score (greedy simple, que agota los
  canales escasos con los primeros clientes), se calcula para cada cliente
  cuánto PIERDE en valor_esperado si no obtiene su mejor canal disponible.
  Los clientes con mayor pérdida marginal tienen prioridad para los canales
  de cupo limitado (asesor, whatsapp). Esto garantiza que los cupos escasos
  vayan a quienes más los necesitan.
"""

from __future__ import annotations

import pandas as pd
from engine.loader import Config


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _mejor_por_canal(grupo: pd.DataFrame, max_productos: int) -> dict:
    """
    Dado un grupo (cliente, canal) con sus campañas rankeadas,
    selecciona hasta max_productos campañas de mayor score_final.
    Devuelve un dict con campana_1, campana_2 y valor_esperado_total.
    """
    top = grupo.nlargest(max_productos, "score_final")
    campanas = top["campana_id"].tolist()
    valor = top["valor_esperado"].sum()
    return {
        "campana_1": campanas[0] if len(campanas) > 0 else None,
        "campana_2": campanas[1] if len(campanas) > 1 else None,
        "valor_esperado_asignado": round(valor, 6),
        "score_final_max": top["score_final"].max(),
    }


def _calcular_perdida_marginal(cliente_df: pd.DataFrame) -> float:
    """
    Para un cliente, calcula la pérdida marginal en valor_esperado_asignado
    entre su mejor canal y su segundo mejor canal.
    Un valor alto → depende mucho de su primer canal (candidato prioritario).
    """
    if len(cliente_df) < 2:
        return cliente_df["valor_esperado_asignado"].iloc[0] if len(cliente_df) == 1 else 0.0
    ordenado = cliente_df.sort_values("valor_esperado_asignado", ascending=False)
    return float(
        ordenado["valor_esperado_asignado"].iloc[0]
        - ordenado["valor_esperado_asignado"].iloc[1]
    )


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def asignar(
    scored: pd.DataFrame,
    config: Config,
) -> pd.DataFrame:
    """
    Asigna canal y producto(s) a cada cliente respetando cupos globales.

    Devuelve un DataFrame con una fila por cliente asignado:
        id_cliente, estado, canal, campana_1, campana_2,
        valor_esperado_asignado, score_final_max
    """

    if scored.empty:
        return pd.DataFrame(columns=[
            "id_cliente", "estado", "canal",
            "campana_1", "campana_2", "valor_esperado_asignado", "score_final_max"
        ])

    params = config.parametros
    cupos = dict(params.capacidad_por_corrida)          # canal → cupo disponible
    max_prod = params.max_productos_por_canal           # canal → máx productos

    # --- Paso 1: por cada (cliente, canal), seleccionar los mejores productos ---
    # Versión vectorizada: ordena por score_final desc, toma rank dentro del grupo,
    # pivota campana_1 y campana_2, y suma valor_esperado.

    scored_sorted = scored.sort_values(
        ["id_cliente", "canal", "score_final"], ascending=[True, True, False]
    ).copy()
    scored_sorted["prod_rank"] = scored_sorted.groupby(
        ["id_cliente", "canal"]
    ).cumcount() + 1

    # Aplicar tope por canal
    canal_tope = scored_sorted["canal"].map(lambda c: max_prod.get(c, 1))
    scored_sorted = scored_sorted[scored_sorted["prod_rank"] <= canal_tope]

    # Pivot: campana_1 (rank=1) y campana_2 (rank=2)
    p1 = (
        scored_sorted[scored_sorted["prod_rank"] == 1]
        [["id_cliente", "canal", "campana_id", "score_final", "valor_esperado"]]
        .rename(columns={"campana_id": "campana_1", "score_final": "score_final_max"})
    )
    p2 = (
        scored_sorted[scored_sorted["prod_rank"] == 2]
        [["id_cliente", "canal", "campana_id", "valor_esperado"]]
        .rename(columns={"campana_id": "campana_2", "valor_esperado": "valor_esperado_2"})
    )

    opciones = p1.merge(p2, on=["id_cliente", "canal"], how="left")
    opciones["valor_esperado_asignado"] = (
        opciones["valor_esperado"] + opciones["valor_esperado_2"].fillna(0.0)
    ).round(6)
    opciones = opciones.drop(columns=["valor_esperado", "valor_esperado_2"])

    # --- Paso 2: pérdida marginal vectorizada ---
    # Para cada cliente, mejor ve por canal vs segundo mejor ve por canal
    ranked_ve = opciones.sort_values(
        ["id_cliente", "valor_esperado_asignado"], ascending=[True, False]
    ).copy()
    ranked_ve["ve_rank"] = ranked_ve.groupby("id_cliente").cumcount() + 1

    ve1 = ranked_ve[ranked_ve["ve_rank"] == 1][["id_cliente", "valor_esperado_asignado"]].rename(
        columns={"valor_esperado_asignado": "ve_mejor"}
    )
    ve2 = ranked_ve[ranked_ve["ve_rank"] == 2][["id_cliente", "valor_esperado_asignado"]].rename(
        columns={"valor_esperado_asignado": "ve_segundo"}
    )
    perdida_df = ve1.merge(ve2, on="id_cliente", how="left")
    perdida_df["perdida_marginal"] = (
        perdida_df["ve_mejor"] - perdida_df["ve_segundo"].fillna(0.0)
    )
    opciones = opciones.merge(perdida_df[["id_cliente", "perdida_marginal"]], on="id_cliente", how="left")

    # --- Paso 3: asignación con heurística de valor marginal ---
    # Orden de canales: de más escaso a más abundante
    canales_ordenados = sorted(
        cupos.keys(),
        key=lambda c: cupos.get(c, 0)
    )

    asignados: dict[str, dict] = {}   # id_cliente → fila de asignación

    for canal in canales_ordenados:
        if cupos.get(canal, 0) <= 0:
            continue

        # Clientes que tienen este canal como opción y aún no fueron asignados
        candidatos = opciones[
            (opciones["canal"] == canal) &
            (~opciones["id_cliente"].isin(asignados))
        ].copy()

        if candidatos.empty:
            continue

        # Ordenar por pérdida marginal desc, luego valor_esperado desc como desempate
        candidatos = candidatos.sort_values(
            ["perdida_marginal", "valor_esperado_asignado"],
            ascending=[False, False]
        )

        cupo_disponible = cupos[canal]
        seleccionados = candidatos.head(cupo_disponible)
        cupos[canal] -= len(seleccionados)

        for _, fila in seleccionados.iterrows():
            asignados[fila["id_cliente"]] = {
                "id_cliente":               fila["id_cliente"],
                "estado":                   "asignado",
                "canal":                    canal,
                "campana_1":                fila["campana_1"],
                "campana_2":                fila["campana_2"],
                "valor_esperado_asignado":  fila["valor_esperado_asignado"],
                "score_final_max":          fila["score_final_max"],
            }

    # --- Paso 4: clientes sin asignación ---
    todos_clientes = scored["id_cliente"].unique()
    sin_accion = [
        {
            "id_cliente": cid,
            "estado": "sin_accion",
            "canal": None,
            "campana_1": None,
            "campana_2": None,
            "valor_esperado_asignado": 0.0,
            "score_final_max": 0.0,
        }
        for cid in todos_clientes
        if cid not in asignados
    ]

    resultado = list(asignados.values()) + sin_accion
    return pd.DataFrame(resultado)


# ---------------------------------------------------------------------------
# Smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    sys.path.insert(0, ".")
    from engine.loader import cargar_config
    from engine.eligibility import calcular_elegibilidad
    from engine.scorer import calcular_scores, rankear_por_cliente
    import pandas as pd

    config_dir    = sys.argv[1] if len(sys.argv) > 1 else "config"
    clientes_path = sys.argv[2] if len(sys.argv) > 2 else "config/clientes.csv"

    cfg      = cargar_config(config_dir)
    clientes = pd.read_csv(clientes_path)

    elegibles  = calcular_elegibilidad(clientes, cfg)
    scored     = calcular_scores(elegibles, cfg)
    scored     = rankear_por_cliente(scored)
    parrilla   = asignar(scored, cfg)

    asignados    = parrilla[parrilla["estado"] == "asignado"]
    sin_accion   = parrilla[parrilla["estado"] == "sin_accion"]
    valor_total  = asignados["valor_esperado_asignado"].sum()

    print(f"Clientes totales:      {len(clientes):,}")
    print(f"Clientes asignados:    {len(asignados):,}")
    print(f"Clientes sin acción:   {len(sin_accion):,}")
    print(f"Valor esperado total:  {valor_total:,.1f}")
    print(f"\nDistribución por canal:")
    print(asignados["canal"].value_counts().to_string())
    print(f"\nProductos asignados (campana_1 + campana_2):")
    c1 = asignados["campana_1"].value_counts()
    c2 = asignados["campana_2"].dropna().value_counts()
    print((c1.add(c2, fill_value=0)).astype(int).to_string())
