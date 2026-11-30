"""
scorer.py — Capa 2 del motor NBA: scoring ponderado por tripleta.

Recibe la tabla de combinaciones elegibles (salida de eligibility.py) y
los parámetros de configuración, y devuelve la misma tabla enriquecida
con el score final por (cliente, campaña, canal).

Fórmula configurable:
    score_final = w_producto × score_producto
                + w_negocio  × valor_negocio
                + w_jerarquia × score_jerarquia

donde score_jerarquia es 1.0 para la campaña de mayor prioridad,
decayendo linealmente hasta 0.0 para la última.
"""

from __future__ import annotations

import pandas as pd
from engine.loader import Config


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def calcular_scores(
    elegibles: pd.DataFrame,
    config: Config,
) -> pd.DataFrame:
    """
    Enriquece la tabla de elegibles con columnas de score.

    Columnas añadidas:
        score_jerarquia  — posición de jerarquía normalizada a [0, 1]
        score_final      — suma ponderada de las tres dimensiones
        valor_esperado   — score_producto × score_canal × valor_negocio
                           (métrica que usa el jurado; se calcula aquí para
                           transparencia aunque el ranking usa score_final)

    La tabla de entrada NO se modifica; se devuelve una copia enriquecida.
    """
    if elegibles.empty:
        for col in ("score_jerarquia", "score_final", "valor_esperado"):
            elegibles[col] = pd.Series(dtype=float)
        return elegibles

    df = elegibles.copy()

    pesos = config.parametros.pesos
    w_producto  = pesos["score_producto"]
    w_negocio   = pesos["valor_negocio"]
    w_jerarquia = pesos["jerarquia"]

    # Score de jerarquía: normaliza jerarquia_pos a [0,1] invertido
    # (pos=0 → score=1.0; pos=N-1 → score=0.0)
    n_campanas = max(df["jerarquia_pos"].max() + 1, 1)
    df["score_jerarquia"] = 1.0 - (df["jerarquia_pos"] / n_campanas)

    # Score final ponderado
    df["score_final"] = (
        w_producto  * df["score_producto"] +
        w_negocio   * df["valor_negocio"]  +
        w_jerarquia * df["score_jerarquia"]
    ).round(6)

    # Valor esperado (métrica del jurado)
    df["valor_esperado"] = (
        df["score_producto"] * df["score_canal"] * df["valor_negocio"]
    ).round(6)

    return df


def rankear_por_cliente(scored: pd.DataFrame) -> pd.DataFrame:
    """
    Para cada cliente, ordena sus combinaciones elegibles de mayor a menor
    score_final. Facilita la selección posterior en el allocator.

    Devuelve el mismo DataFrame ordenado con una columna 'rank' por cliente.
    """
    scored = scored.sort_values(
        ["id_cliente", "score_final"], ascending=[True, False]
    ).copy()
    scored["rank"] = scored.groupby("id_cliente").cumcount() + 1
    return scored


# ---------------------------------------------------------------------------
# Smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    sys.path.insert(0, ".")
    from engine.loader import cargar_config
    from engine.eligibility import calcular_elegibilidad
    import pandas as pd

    config_dir    = sys.argv[1] if len(sys.argv) > 1 else "config"
    clientes_path = sys.argv[2] if len(sys.argv) > 2 else "config/clientes.csv"

    cfg      = cargar_config(config_dir)
    clientes = pd.read_csv(clientes_path)

    elegibles = calcular_elegibilidad(clientes, cfg)
    scored    = calcular_scores(elegibles, cfg)
    scored    = rankear_por_cliente(scored)

    print(f"Combinaciones con score: {len(scored):,}")
    print(f"\nEstadísticas de score_final:")
    print(scored["score_final"].describe().round(4).to_string())
    print(f"\nEstadísticas de valor_esperado:")
    print(scored["valor_esperado"].describe().round(4).to_string())
    print(f"\nTop 5 combinaciones por score_final:")
    cols = ["id_cliente", "campana_id", "canal", "score_producto",
            "score_canal", "valor_negocio", "score_jerarquia", "score_final", "valor_esperado"]
    print(scored.nlargest(5, "score_final")[cols].to_string(index=False))
