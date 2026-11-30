"""
validator.py — Verifica las 16 restricciones sobre la parrilla final.

Puede correr sobre cualquier CSV de parrilla sin necesitar el motor.
Uso:
    python3 validator.py [parrilla_csv] [clientes_csv] [config_dir]
"""

from __future__ import annotations

import sys
from pathlib import Path
from dataclasses import dataclass

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from engine.loader import cargar_config


@dataclass
class ResultadoValidacion:
    regla_id: str
    descripcion: str
    violaciones: int
    clientes_afectados: list[str]

    @property
    def ok(self) -> bool:
        return self.violaciones == 0


def validar(
    parrilla_path: str,
    clientes_path: str,
    config_dir: str,
) -> list[ResultadoValidacion]:
    """
    Valida la parrilla contra las 16 restricciones del problema.
    Devuelve lista de ResultadoValidacion, uno por restricción.
    """

    cfg      = cargar_config(config_dir)
    params   = cfg.parametros

    parrilla = pd.read_csv(parrilla_path)
    clientes = pd.read_csv(clientes_path)

    # Enriquecer parrilla con datos de clientes para validación
    df = parrilla.merge(clientes, on="id_cliente", how="left")
    solo_asignados = df[df["estado"] == "asignado"].copy()

    resultados: list[ResultadoValidacion] = []

    def chequeo(regla_id: str, descripcion: str, mask_violacion: pd.Series) -> None:
        violadores = solo_asignados[mask_violacion]["id_cliente"].tolist()
        resultados.append(ResultadoValidacion(
            regla_id=regla_id,
            descripcion=descripcion,
            violaciones=len(violadores),
            clientes_afectados=violadores[:10],  # muestra máximo 10
        ))

    # R01: Ningún producto a clientes en mora
    chequeo("R01", "Sin venta a clientes en mora",
            solo_asignados["en_mora"] == 1)

    # R02: Terminales solo con calificación E, A o B
    ter = solo_asignados["campana_1"] == "C-TER"
    ter2 = solo_asignados["campana_2"] == "C-TER"
    tiene_ter = ter | ter2
    chequeo("R02", "Terminales solo calificación E, A o B",
            tiene_ter & solo_asignados["calificacion_riesgo"].isin(["C", "P"]))

    # R03: Terminales solo si equipo >= 18 meses
    chequeo("R03", "Terminales solo con equipo de 18+ meses",
            tiene_ter & (pd.to_numeric(solo_asignados["edad_equipo_meses"], errors="coerce") < 18))

    # R04: VCH solo a quien no tiene Hogar
    tiene_vch = (solo_asignados["campana_1"] == "C-VCH") | (solo_asignados["campana_2"] == "C-VCH")
    chequeo("R04", "Venta cruzada Hogar solo a quien no tiene Hogar",
            tiene_vch & (solo_asignados["tiene_hogar"] == 1))

    # R05: OTT solo si le falta alguna OTT
    tiene_ott = (solo_asignados["campana_1"] == "C-OTT") | (solo_asignados["campana_2"] == "C-OTT")
    chequeo("R05", "Upgrade OTT solo si le falta alguna OTT",
            tiene_ott & (pd.to_numeric(solo_asignados["cantidad_ott"], errors="coerce") >= 3))

    # R06: No ofrecer producto ya ofertado en el mes
    def ya_ofertado(row):
        ofertados = str(row.get("productos_ofertados_mes", ""))
        for camp in ["campana_1", "campana_2"]:
            cid = row.get(camp)
            if pd.notna(cid) and cid:
                # Mapear campana_id a código de producto
                campana = cfg.campana_por_id(str(cid))
                if campana and campana.producto in ofertados.split("|"):
                    return True
        return False

    mask_r06 = solo_asignados.apply(ya_ofertado, axis=1)
    chequeo("R06", "No repetir producto ya ofertado en el mes", mask_r06)

    # R07: Sin venta a clientes con 3+ quejas
    chequeo("R07", "Sin venta a clientes con 3+ quejas en 90 días",
            pd.to_numeric(solo_asignados["quejas_90d"], errors="coerce") >= 3)

    # R08: Score de producto >= umbral
    umbral_prod = params.umbral_score_producto

    def score_producto_bajo(row):
        for camp in ["campana_1", "campana_2"]:
            cid = row.get(camp)
            if pd.notna(cid) and cid:
                campana = cfg.campana_por_id(str(cid))
                if campana:
                    score = pd.to_numeric(row.get(campana.columna_score, 1.0), errors="coerce")
                    if score < umbral_prod:
                        return True
        return False

    mask_r08 = solo_asignados.apply(score_producto_bajo, axis=1)
    chequeo("R08", f"Score de producto >= {umbral_prod}", mask_r08)

    # R09: WhatsApp solo con autorización
    chequeo("R09", "WhatsApp requiere autorización",
            (solo_asignados["canal"] == "whatsapp") & (solo_asignados["autoriza_whatsapp"] == 0))

    # R10: Correo solo con autorización
    chequeo("R10", "Correo requiere autorización",
            (solo_asignados["canal"] == "correo") & (solo_asignados["autoriza_correo"] == 0))

    # R11: SMS solo con autorización
    chequeo("R11", "SMS requiere autorización",
            (solo_asignados["canal"] == "sms") & (solo_asignados["autoriza_sms"] == 0))

    # R12 (canal.umbral_score_canal): Score de canal >= umbral
    umbral_canal = params.umbral_score_canal

    def score_canal_bajo(row):
        canal = row.get("canal")
        if not canal:
            return False
        col = f"score_canal_{canal}"
        score = pd.to_numeric(row.get(col, 1.0), errors="coerce")
        return score < umbral_canal

    mask_r12 = solo_asignados.apply(score_canal_bajo, axis=1)
    chequeo("R12", f"Score de canal >= {umbral_canal}", mask_r12)

    # R13: Un solo canal por cliente
    duplicados = solo_asignados.groupby("id_cliente")["canal"].nunique()
    clientes_multi_canal = duplicados[duplicados > 1].index.tolist()
    resultados.append(ResultadoValidacion(
        regla_id="R13",
        descripcion="Un solo canal por cliente por corrida",
        violaciones=len(clientes_multi_canal),
        clientes_afectados=clientes_multi_canal[:10],
    ))

    # R14: Asesor máx 1 producto, digitales máx 2
    def excede_max_productos(row):
        canal = row.get("canal")
        if not canal:
            return False
        tope = params.max_productos_por_canal.get(canal, 2)
        n_productos = sum(1 for c in ["campana_1", "campana_2"] if pd.notna(row.get(c)))
        return n_productos > tope

    mask_r14 = solo_asignados.apply(excede_max_productos, axis=1)
    chequeo("R14", "Máximo de productos por canal (asesor=1, digitales=2)", mask_r14)

    # R15: Máximo 3 contactos por semana
    chequeo("R15", "Máximo 3 contactos por semana",
            pd.to_numeric(solo_asignados["contactos_semana_actual"], errors="coerce") >= params.max_contactos_semana)

    # R16: Cupo por canal no superado
    conteo_canal = solo_asignados["canal"].value_counts()
    violaciones_cupo = []
    for canal, cupo in params.capacidad_por_corrida.items():
        asignados_en_canal = conteo_canal.get(canal, 0)
        if asignados_en_canal > cupo:
            violaciones_cupo.append(f"{canal}: {asignados_en_canal} > cupo {cupo}")
    resultados.append(ResultadoValidacion(
        regla_id="R16",
        descripcion="Cupo por canal no superado",
        violaciones=len(violaciones_cupo),
        clientes_afectados=violaciones_cupo,
    ))

    return resultados


def imprimir_reporte(resultados: list[ResultadoValidacion]) -> None:
    total_violaciones = sum(r.violaciones for r in resultados)
    print(f"\n{'='*60}")
    print(f"REPORTE DE VALIDACIÓN — {len(resultados)} restricciones")
    print(f"{'='*60}")
    for r in resultados:
        icono = "✓" if r.ok else "✗"
        print(f"{icono} {r.regla_id}: {r.descripcion}")
        if not r.ok:
            print(f"  → {r.violaciones} violación(es): {r.clientes_afectados}")
    print(f"{'='*60}")
    print(f"TOTAL VIOLACIONES: {total_violaciones}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    parrilla_path = sys.argv[1] if len(sys.argv) > 1 else "output/parrilla.csv"
    clientes_path = sys.argv[2] if len(sys.argv) > 2 else "config/clientes.csv"
    config_dir    = sys.argv[3] if len(sys.argv) > 3 else "config"

    resultados = validar(parrilla_path, clientes_path, config_dir)
    imprimir_reporte(resultados)
