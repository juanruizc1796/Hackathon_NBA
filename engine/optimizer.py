"""
engine/optimizer.py — Comparación de estrategias de optimización vs línea base.

Corre 4 escenarios sobre los mismos datos y config sin modificar NADA del motor
productivo. Todo está encapsulado aquí.

Escenarios:
  BASE  — motor actual tal cual
  E1    — score_final incluye score_canal (alineación con métrica del jurado)
  E2    — umbral_score_canal diferenciado por canal (correo=0.20, sms=0.15)
  E3    — allocator reemplazado por ILP (scipy.optimize.milp)

Uso:
    python3 engine/optimizer.py [config_dir] [clientes_csv]
    python3 engine/optimizer.py                              # usa defaults
"""

from __future__ import annotations

import copy
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent))

from engine.loader    import cargar_config, Config
from engine.eligibility import calcular_elegibilidad
from engine.scorer    import calcular_scores, rankear_por_cliente
from engine.allocator import asignar
from engine.explainer import generar_razones


# ---------------------------------------------------------------------------
# Resultado de un escenario
# ---------------------------------------------------------------------------

@dataclass
class ResultadoEscenario:
    nombre:        str
    descripcion:   str
    asignados:     int
    sin_accion:    int
    cobertura_pct: float
    ve_total:      float
    ve_promedio:   float
    runtime_s:     float
    parrilla:      Optional[pd.DataFrame] = None   # completa, con VE

    @property
    def delta_ve(self) -> float:
        return 0.0   # se rellena desde fuera comparando con base

    def resumen(self, base: "ResultadoEscenario | None" = None) -> str:
        d_a  = f" (Δ{self.asignados - base.asignados:+,})"           if base else ""
        d_ve = f" (Δ{self.ve_total  - base.ve_total:+.4f} / {(self.ve_total-base.ve_total)/base.ve_total*100:+.2f}%)" if base else ""
        return (
            f"  Asignados:    {self.asignados:,}{d_a}\n"
            f"  Sin acción:   {self.sin_accion:,}\n"
            f"  Cobertura:    {self.cobertura_pct:.2f}%\n"
            f"  VE total:     {self.ve_total:.4f}{d_ve}\n"
            f"  VE promedio:  {self.ve_promedio:.6f}\n"
            f"  Runtime:      {self.runtime_s:.2f}s"
        )


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _correr_pipeline(clientes: pd.DataFrame, cfg: Config,
                     scorer_fn=None, allocator_fn=None) -> tuple[pd.DataFrame, float]:
    """
    Corre el pipeline completo con funciones de scorer/allocator opcionales.
    Devuelve (parrilla_completa, runtime_s).
    """
    t0 = time.perf_counter()

    elegibles = calcular_elegibilidad(clientes, cfg)

    if scorer_fn is not None:
        scored = scorer_fn(elegibles, cfg)
    else:
        scored = calcular_scores(elegibles, cfg)
        scored = rankear_por_cliente(scored)

    if allocator_fn is not None:
        parrilla = allocator_fn(scored, cfg)
    else:
        parrilla = asignar(scored, cfg)

    runtime = time.perf_counter() - t0
    return parrilla, runtime


def _metricas(parrilla: pd.DataFrame, nombre: str, descripcion: str,
              runtime: float) -> ResultadoEscenario:
    asig = parrilla[parrilla["estado"] == "asignado"]
    sna  = parrilla[parrilla["estado"] != "asignado"]
    n    = len(parrilla)
    ve   = asig["valor_esperado_asignado"].sum() if "valor_esperado_asignado" in asig.columns else 0.0
    vep  = asig["valor_esperado_asignado"].mean() if len(asig) > 0 else 0.0
    return ResultadoEscenario(
        nombre        = nombre,
        descripcion   = descripcion,
        asignados     = len(asig),
        sin_accion    = len(sna),
        cobertura_pct = len(asig) / n * 100 if n > 0 else 0.0,
        ve_total      = round(ve,  6),
        ve_promedio   = round(vep, 6),
        runtime_s     = round(runtime, 3),
        parrilla      = parrilla,
    )


# ---------------------------------------------------------------------------
# ESCENARIO BASE
# ---------------------------------------------------------------------------

def escenario_base(clientes: pd.DataFrame, cfg: Config) -> ResultadoEscenario:
    parrilla, rt = _correr_pipeline(clientes, cfg)
    return _metricas(parrilla, "BASE", "Motor actual sin modificaciones", rt)


# ---------------------------------------------------------------------------
# ESCENARIO 1 — score_final alineado con VE del jurado (incluye score_canal)
# ---------------------------------------------------------------------------

def _scorer_e1(elegibles: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """
    Reemplaza la fórmula de score_final para incluir score_canal en el ranking.
    Distribución de pesos: score_producto=0.5, score_canal=0.3, valor_negocio=0.2
    (jerarquía se absorbe en valor_negocio — es el cambio más limpio).
    El valor_esperado del jurado se mantiene igual.
    """
    if elegibles.empty:
        for col in ("score_jerarquia", "score_final", "valor_esperado"):
            elegibles[col] = pd.Series(dtype=float)
        return elegibles

    df = elegibles.copy()

    # score_jerarquia se mantiene para transparencia, pero su peso baja
    n_campanas = max(df["jerarquia_pos"].max() + 1, 1)
    df["score_jerarquia"] = 1.0 - (df["jerarquia_pos"] / n_campanas)

    # Nueva fórmula: score_canal entra explícitamente en el ranking
    df["score_final"] = (
        0.50 * df["score_producto"] +
        0.30 * df["score_canal"]    +
        0.20 * df["valor_negocio"]
    ).round(6)

    # valor_esperado igual que siempre (métrica del jurado, no cambia)
    df["valor_esperado"] = (
        df["score_producto"] * df["score_canal"] * df["valor_negocio"]
    ).round(6)

    df = df.sort_values(["id_cliente", "score_final"], ascending=[True, False])
    df["rank"] = df.groupby("id_cliente").cumcount() + 1
    return df


def escenario_1(clientes: pd.DataFrame, cfg: Config) -> ResultadoEscenario:
    parrilla, rt = _correr_pipeline(
        clientes, cfg,
        scorer_fn=_scorer_e1,
    )
    return _metricas(
        parrilla,
        "E1 — Alineación score_canal",
        "score_final incluye score_canal (w=0.5/0.3/0.2). "
        "Ranking prioriza canales con alta propensión de respuesta.",
        rt,
    )


# ---------------------------------------------------------------------------
# ESCENARIO 2 — Umbrales de canal diferenciados por canal
# ---------------------------------------------------------------------------

# Umbrales propuestos (justificación: costo marginal decreciente por canal)
_UMBRALES_CANAL = {
    "asesor":    0.30,   # canal premium, costo de gestión real → exigente
    "whatsapp":  0.25,   # mantener umbral actual
    "correo":    0.20,   # costo ≈ 0, tolera menos score
    "sms":       0.15,   # canal masivo, umbral mínimo
}


def _elegibilidad_e2(clientes: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """
    Recalcula elegibilidad aplicando umbrales de canal diferenciados.
    Todo lo demás (reglas de elegibilidad, umbral producto) es idéntico al motor base.
    """
    from engine.eligibility import _evaluar_regla

    reglas_activas       = cfg.reglas_activas
    campanas_activas     = cfg.campanas_activas
    params               = cfg.parametros

    reglas_elegibilidad  = [r for r in reglas_activas if r.tipo == "elegibilidad"]
    reglas_canal         = [r for r in reglas_activas if r.tipo == "canal"]
    jerarquia_idx        = {cid: i for i, cid in enumerate(params.jerarquia)}

    filas_elegibles: list[pd.DataFrame] = []

    for campana in campanas_activas:
        # --- Elegibilidad de producto (igual que motor base) ---
        mascara_excluidos = pd.Series(False, index=clientes.index)
        for regla in reglas_elegibilidad:
            if regla.alcance_nivel == "global":
                aplica = True
            elif regla.alcance_nivel == "campana":
                aplica = campana.id in regla.alcance_valores
            else:
                aplica = False
            if not aplica:
                continue
            mascara_excluidos |= _evaluar_regla(clientes[regla.atributo], regla, campana.producto)

        col_score = campana.columna_score
        mascara_excluidos |= (
            pd.to_numeric(clientes[col_score], errors="coerce") < params.umbral_score_producto
        )
        elegibles_prod = clientes[~mascara_excluidos]
        if elegibles_prod.empty:
            continue

        # --- Elegibilidad de canal con umbral diferenciado ---
        for canal in campana.canales_permitidos:
            umbral_canal = _UMBRALES_CANAL.get(canal, params.umbral_score_canal)

            mascara_canal = pd.Series(False, index=elegibles_prod.index)
            for regla in reglas_canal:
                if regla.alcance_nivel == "canal":
                    aplica = canal in regla.alcance_valores
                elif regla.alcance_nivel == "global":
                    aplica = True
                else:
                    aplica = False
                if not aplica:
                    continue
                mascara_canal |= _evaluar_regla(elegibles_prod[regla.atributo], regla, campana.id)

            col_score_canal = f"score_canal_{canal}"
            if col_score_canal in elegibles_prod.columns:
                mascara_canal |= (
                    pd.to_numeric(elegibles_prod[col_score_canal], errors="coerce") < umbral_canal
                )

            if "contactos_semana_actual" in elegibles_prod.columns:
                mascara_canal |= (
                    pd.to_numeric(elegibles_prod["contactos_semana_actual"], errors="coerce")
                    >= params.max_contactos_semana
                )

            elegibles_canal = elegibles_prod[~mascara_canal]
            if elegibles_canal.empty:
                continue

            pos_j = jerarquia_idx.get(campana.id, len(params.jerarquia))
            batch = pd.DataFrame({
                "id_cliente":    elegibles_canal["id_cliente"].values,
                "campana_id":    campana.id,
                "canal":         canal,
                "score_producto": pd.to_numeric(elegibles_canal[col_score].values, errors="coerce"),
                "score_canal":   pd.to_numeric(
                    elegibles_canal.get(
                        col_score_canal,
                        pd.Series(0.0, index=elegibles_canal.index)
                    ).values, errors="coerce"
                ),
                "valor_negocio": campana.valor_negocio,
                "jerarquia_pos": pos_j,
            })
            filas_elegibles.append(batch)

    if not filas_elegibles:
        return pd.DataFrame(columns=[
            "id_cliente", "campana_id", "canal",
            "score_producto", "score_canal", "valor_negocio", "jerarquia_pos"
        ])
    return pd.concat(filas_elegibles, ignore_index=True)


def escenario_2(clientes: pd.DataFrame, cfg: Config) -> ResultadoEscenario:
    t0 = time.perf_counter()
    elegibles = _elegibilidad_e2(clientes, cfg)
    scored    = calcular_scores(elegibles, cfg)
    scored    = rankear_por_cliente(scored)
    parrilla  = asignar(scored, cfg)
    rt        = time.perf_counter() - t0

    umbrales_str = " | ".join(f"{c}={v}" for c, v in _UMBRALES_CANAL.items())
    return _metricas(
        parrilla,
        "E2 — Umbral canal diferenciado",
        f"Umbral score_canal por canal: {umbrales_str}. "
        "Canales digitales de bajo costo toleran menor score de propensión.",
        rt,
    )


# ---------------------------------------------------------------------------
# ESCENARIO 3 — ILP con scipy.optimize.milp
# ---------------------------------------------------------------------------

def _allocator_ilp(scored: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    """
    Allocator por programación lineal (LP) — relajación continua del ILP.

    Con 60k+ clientes × 4 canales la formulación entera es intratable en segundos,
    pero la RELAJACIÓN LP (x[i,j] ∈ [0,1] en vez de {0,1}) se resuelve en <10s y
    produce un valor objetivo que es un upper-bound exacto del óptimo entero.
    Como la estructura del problema es una asignación (totalmente unimodular),
    la solución LP suele ser entera o casi entera; redondeamos a {0,1}.

    Formulación:
        Variables: x[i,j] ∈ [0,1]  (cliente i asignado a canal j)
        Maximizar: Σ x[i,j] · VE[i,j]
        Sujeto a:
          Σ_i x[i,j] ≤ cupo[j]       ∀ canal j
          Σ_j x[i,j] ≤ 1             ∀ cliente i

    HiGHS solver via scipy.optimize.milp (integrality=None → LP puro).
    """
    from scipy.optimize import milp, LinearConstraint, Bounds
    from scipy.sparse import csr_matrix

    params   = cfg.parametros
    cupos    = dict(params.capacidad_por_corrida)
    max_prod = params.max_productos_por_canal

    if scored.empty:
        return pd.DataFrame(columns=[
            "id_cliente", "estado", "canal",
            "campana_1", "campana_2", "valor_esperado_asignado", "score_final_max",
        ])

    # --- Preparar opciones (igual que el allocator original, Paso 1) ---
    scored_sorted = scored.sort_values(
        ["id_cliente", "canal", "score_final"], ascending=[True, True, False]
    ).copy()
    scored_sorted["prod_rank"] = scored_sorted.groupby(["id_cliente", "canal"]).cumcount() + 1
    canal_tope = scored_sorted["canal"].map(lambda c: max_prod.get(c, 1))
    scored_sorted = scored_sorted[scored_sorted["prod_rank"] <= canal_tope]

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
    opciones = opciones.reset_index(drop=True)

    n_vars        = len(opciones)
    canales_uniq  = [c for c in cupos if cupos[c] > 0]

    # Índice entero por cliente para construir filas sparse de forma vectorizada
    clientes_uniq = opciones["id_cliente"].unique()
    cli_to_int    = {cid: i for i, cid in enumerate(clientes_uniq)}
    n_cli         = len(clientes_uniq)

    # --- Función objetivo (negativa porque milp minimiza) ---
    c_obj = -opciones["valor_esperado_asignado"].values

    # --- Restricciones sparse ---
    filas_data, filas_row, filas_col = [], [], []
    filas_lb, filas_ub = [], []
    row_idx = 0

    # Restricciones de capacidad por canal: Σ_i x[i,j] ≤ cupo[j]
    for canal in canales_uniq:
        cols = opciones.index[opciones["canal"] == canal].tolist()
        if not cols:
            continue
        filas_data.extend([1.0] * len(cols))
        filas_row.extend([row_idx] * len(cols))
        filas_col.extend(cols)
        filas_lb.append(-np.inf)
        filas_ub.append(float(cupos[canal]))
        row_idx += 1

    # Restricciones de un canal por cliente: Σ_j x[i,j] ≤ 1
    # Vectorizado: agrupamos por cliente usando el índice entero
    cli_int = opciones["id_cliente"].map(cli_to_int).values
    var_idx = opciones.index.values

    for ci in range(n_cli):
        cols = var_idx[cli_int == ci].tolist()
        if len(cols) <= 1:
            continue   # restricción trivialmente satisfecha
        filas_data.extend([1.0] * len(cols))
        filas_row.extend([row_idx] * len(cols))
        filas_col.extend(cols)
        filas_lb.append(-np.inf)
        filas_ub.append(1.0)
        row_idx += 1

    n_restricciones = row_idx
    A_sparse = csr_matrix(
        (filas_data, (filas_row, filas_col)),
        shape=(n_restricciones, n_vars),
        dtype=np.float64,
    )

    constraints = LinearConstraint(A_sparse, np.array(filas_lb), np.array(filas_ub))
    bounds      = Bounds(lb=0, ub=1)

    print(f"  [LP]  Variables: {n_vars:,}  |  Restricciones: {n_restricciones:,}  |  Solver: HiGHS (relajación LP)")
    # integrality=None → LP puro (relajación continua), resuelve en segundos
    resultado = milp(c_obj, constraints=constraints, integrality=None, bounds=bounds)
    print(f"  [LP]  Status: {resultado.status} — {resultado.message}")

    if resultado.status not in (0, 1):
        print("  [LP]  Sin solución — usando heurística como fallback.")
        return asignar(scored, cfg)

    x = np.round(resultado.x).astype(int)
    asignados_idx = np.where(x == 1)[0]
    asignados_df  = opciones.iloc[asignados_idx].copy()

    # Clientes sin asignación
    ids_asig  = set(asignados_df["id_cliente"])
    ids_todos = set(opciones["id_cliente"].unique()) | set(scored["id_cliente"].unique())
    sin_accion = [
        {
            "id_cliente":              cid,
            "estado":                  "sin_accion",
            "canal":                   None,
            "campana_1":               None,
            "campana_2":               None,
            "valor_esperado_asignado": 0.0,
            "score_final_max":         0.0,
        }
        for cid in ids_todos if cid not in ids_asig
    ]

    asignados_df = asignados_df.assign(estado="asignado")[
        ["id_cliente", "estado", "canal", "campana_1", "campana_2",
         "valor_esperado_asignado", "score_final_max"]
    ]
    return pd.concat([asignados_df, pd.DataFrame(sin_accion)], ignore_index=True)


def escenario_3(clientes: pd.DataFrame, cfg: Config) -> ResultadoEscenario:
    t0 = time.perf_counter()
    elegibles = calcular_elegibilidad(clientes, cfg)
    scored    = calcular_scores(elegibles, cfg)
    scored    = rankear_por_cliente(scored)
    try:
        parrilla = _allocator_ilp(scored, cfg)
    except ImportError:
        print("  [E3] scipy.optimize.milp no disponible. Instala: pip install scipy>=1.9")
        raise
    rt = time.perf_counter() - t0
    return _metricas(
        parrilla,
        "E3 — LP relajado (upper-bound exacto)",
        "Relajación LP del ILP: x∈[0,1]. Resuelve en segundos y produce un upper-bound "
        "exacto del óptimo entero. Redondeado a {0,1} da asignación casi óptima.",
        rt,
    )


# ---------------------------------------------------------------------------
# Runner principal — corre los 4 escenarios y reporta
# ---------------------------------------------------------------------------

def comparar_escenarios(
    config_dir:    str = "config",
    clientes_path: str = "config/clientes.csv",
) -> list[ResultadoEscenario]:

    print("=" * 60)
    print("NBA OPTIMIZER — Comparación de estrategias")
    print("=" * 60)

    cfg      = cargar_config(config_dir)
    clientes = pd.read_csv(clientes_path)
    print(f"Clientes: {len(clientes):,}  |  Campañas activas: {len(cfg.campanas_activas)}  |  Reglas activas: {len(cfg.reglas_activas)}\n")

    resultados: list[ResultadoEscenario] = []

    escenarios = [
        ("BASE", escenario_base),
        ("E1",   escenario_1),
        ("E2",   escenario_2),
        ("E3",   escenario_3),
    ]

    for nombre, fn in escenarios:
        print(f"▶ Corriendo {nombre}…", flush=True)
        try:
            r = fn(clientes, cfg)
            resultados.append(r)
            base = resultados[0] if resultados else None
            print(r.resumen(base if nombre != "BASE" else None))
        except Exception as e:
            print(f"  ❌ Error: {e}")
        print()

    # --- Tabla resumen ---
    print("=" * 60)
    print("RESUMEN COMPARATIVO")
    print("=" * 60)
    base = resultados[0] if resultados else None

    header = f"{'Escenario':<28} {'Asignados':>10} {'Δ Asig':>8} {'VE Total':>12} {'Δ VE':>10} {'Δ VE %':>8} {'RT(s)':>7}"
    print(header)
    print("-" * len(header))

    for r in resultados:
        d_a  = r.asignados - base.asignados if base and r.nombre != "BASE" else 0
        d_ve = r.ve_total  - base.ve_total  if base and r.nombre != "BASE" else 0.0
        d_p  = d_ve / base.ve_total * 100   if base and base.ve_total > 0 and r.nombre != "BASE" else 0.0
        d_a_s  = f"{d_a:+,}"   if r.nombre != "BASE" else "—"
        d_ve_s = f"{d_ve:+.4f}" if r.nombre != "BASE" else "—"
        d_p_s  = f"{d_p:+.2f}%" if r.nombre != "BASE" else "—"
        print(f"{r.nombre:<28} {r.asignados:>10,} {d_a_s:>8} {r.ve_total:>12.4f} {d_ve_s:>10} {d_p_s:>8} {r.runtime_s:>7.2f}")

    print()
    return resultados


if __name__ == "__main__":
    config_dir    = sys.argv[1] if len(sys.argv) > 1 else "config"
    clientes_path = sys.argv[2] if len(sys.argv) > 2 else "config/clientes.csv"
    comparar_escenarios(config_dir, clientes_path)
