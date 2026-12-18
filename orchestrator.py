"""
orchestrator.py — Ensambla las tres capas y produce la parrilla final.

Uso:
    python3 orchestrator.py [config_dir] [clientes_csv] [output_csv]

Defaults:
    config_dir   = config/
    clientes_csv = config/clientes.csv
    output_csv   = output/parrilla.csv
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))

from engine.loader import cargar_config
from engine.eligibility import calcular_elegibilidad, explicar_no_elegibles
from engine.scorer import calcular_scores, rankear_por_cliente
from engine.allocator import asignar
from engine.explainer import generar_razones


def run(
    config_dir: str = "config",
    clientes_path: str = "config/clientes.csv",
    output_path: str = "output/parrilla.csv",
    verbose: bool = True,
) -> pd.DataFrame:
    t0 = time.perf_counter()

    def log(msg: str):
        if verbose:
            elapsed = time.perf_counter() - t0
            print(f"[{elapsed:5.1f}s] {msg}")

    # --- Carga ---
    log("Cargando configuración...")
    cfg = cargar_config(config_dir)
    log(f"  {len(cfg.campanas_activas)} campañas activas, {len(cfg.reglas_activas)} reglas activas")

    log("Cargando clientes...")
    clientes = pd.read_csv(clientes_path)
    log(f"  {len(clientes):,} clientes")

    # --- Capa 1: Elegibilidad ---
    log("Capa 1: calculando elegibilidad...")
    elegibles = calcular_elegibilidad(clientes, cfg)
    log(f"  {len(elegibles):,} combinaciones elegibles para {elegibles['id_cliente'].nunique():,} clientes")

    # --- Capa 2: Scoring ---
    log("Capa 2: calculando scores...")
    scored = calcular_scores(elegibles, cfg)
    scored = rankear_por_cliente(scored)
    log(f"  Score promedio: {scored['score_final'].mean():.4f}")

    # --- Capa 3: Asignación ---
    log("Capa 3: asignando con heurística de valor marginal...")
    parrilla = asignar(scored, cfg)
    asignados = parrilla[parrilla["estado"] == "asignado"]
    log(f"  {len(asignados):,} clientes asignados")
    log(f"  Valor esperado total: {asignados['valor_esperado_asignado'].sum():,.1f}")

    # --- Razones ---
    log("Generando razones...")
    parrilla = generar_razones(parrilla, scored, cfg)

    # --- Una fila por cliente: los que no tienen ninguna combinación elegible también salen ---
    faltantes = clientes[~clientes["id_cliente"].isin(parrilla["id_cliente"])]
    if len(faltantes):
        razon_falt = explicar_no_elegibles(faltantes, cfg)
        extra = pd.DataFrame({
            "id_cliente": faltantes["id_cliente"].values,
            "estado": "sin_accion",
            "canal": None,
            "campana_1": None,
            "campana_2": None,
            "valor_esperado_asignado": 0.0,
            "score_final_max": 0.0,
            "razon": razon_falt.loc[faltantes["id_cliente"].values].values,
        })
        parrilla = pd.concat([parrilla, extra], ignore_index=True)
    parrilla = parrilla.sort_values("id_cliente").reset_index(drop=True)
    log(f"  Parrilla completa: {len(parrilla):,} filas (una por cliente)")

    # --- Formato de salida ---
    # El CSV del jurado solo lleva las columnas requeridas.
    # run() retorna la parrilla completa (con valor_esperado_asignado) para
    # que la consola pueda mostrar métricas sin volver a leer el CSV.
    columnas_salida = ["id_cliente", "estado", "canal", "campana_1", "campana_2", "razon"]
    parrilla_csv = parrilla[columnas_salida].copy()

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    parrilla_csv.to_csv(output_path, index=False)
    log(f"Parrilla guardada en: {output_path}")

    total = time.perf_counter() - t0
    log(f"Listo en {total:.1f}s")

    return parrilla  # completa, con valor_esperado_asignado


if __name__ == "__main__":
    config_dir    = sys.argv[1] if len(sys.argv) > 1 else "config"
    clientes_path = sys.argv[2] if len(sys.argv) > 2 else "config/clientes.csv"
    output_path   = sys.argv[3] if len(sys.argv) > 3 else "output/parrilla.csv"

    run(config_dir, clientes_path, output_path)
