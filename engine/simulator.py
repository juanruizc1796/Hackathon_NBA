"""
engine/simulator.py — Corre el motor en modo simulación para previsualizar
el impacto de un cambio de configuración antes de aplicarlo.

Retorna un dict con métricas agregadas y un funnel de exclusión por capa,
sin escribir ningún archivo ni modificar la configuración real.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from engine.loader import Config, Regla, cargar_config
from engine.eligibility import _evaluar_regla, calcular_elegibilidad
from engine.scorer import calcular_scores, rankear_por_cliente
from engine.allocator import asignar


# ---------------------------------------------------------------------------
# Resultado de simulación
# ---------------------------------------------------------------------------

@dataclass
class FunnelCapa:
    nombre: str
    clientes_entran: int
    clientes_salen: int
    motivos: dict[str, int] = field(default_factory=dict)

    @property
    def excluidos(self) -> int:
        return max(0, self.clientes_entran - self.clientes_salen)

    @property
    def pct_perdida(self) -> float:
        if self.clientes_entran == 0:
            return 0.0
        return self.excluidos / self.clientes_entran * 100


@dataclass
class ResultadoSimulacion:
    total_clientes: int
    funnel: list[FunnelCapa]
    asignados: int
    sin_accion: int
    cobertura_pct: float
    valor_esperado_total: float
    por_canal: dict[str, int]
    por_campana: dict[str, int]
    campanas_activas: int
    reglas_activas: int


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------

def simular(
    config_dir: str,
    clientes_path: str,
    cambios_config: list[dict] | None = None,
) -> ResultadoSimulacion:
    """
    Corre el motor completo en modo dry-run.

    cambios_config: lista de dicts {archivo, operacion, clave, campo, valor_nuevo}
    Si es None, simula con la config tal como está.
    """
    if cambios_config:
        config_dir_sim = _aplicar_cambios_temporales(config_dir, cambios_config)
    else:
        config_dir_sim = config_dir

    try:
        cfg = cargar_config(config_dir_sim)
        clientes = pd.read_csv(clientes_path)
        return _correr_simulacion(clientes, cfg)
    finally:
        if cambios_config and config_dir_sim != config_dir:
            shutil.rmtree(config_dir_sim, ignore_errors=True)


# ---------------------------------------------------------------------------
# Aplicar cambios en directorio temporal
# ---------------------------------------------------------------------------

def _aplicar_cambios_temporales(config_dir: str, cambios: list[dict]) -> str:
    tmp = tempfile.mkdtemp(prefix="nba_sim_")
    for f in Path(config_dir).glob("*.csv"):
        shutil.copy2(f, tmp)

    for cambio in cambios:
        archivo   = cambio.get("archivo", "")
        operacion = cambio.get("operacion", "")
        clave     = cambio.get("clave", "")
        campo     = cambio.get("campo")
        valor     = cambio.get("valor_nuevo")

        ruta = Path(tmp) / f"{archivo}.csv"
        if not ruta.exists():
            continue

        df = pd.read_csv(ruta)
        col_clave = _col_clave(df)

        if operacion == "modificar_celda" and col_clave and campo:
            mask = df[col_clave].astype(str) == str(clave)
            if mask.any() and campo in df.columns:
                valor_cast = _coercer_valor(valor, df[campo].dtype)
                # Forzar la columna a object antes de asignar para evitar
                # el error de pandas 2.x al mezclar tipos (ej. bool→int64)
                df[campo] = df[campo].astype(object)
                df.loc[mask, campo] = valor_cast
            df.to_csv(ruta, index=False)

        elif operacion == "nueva_fila" and isinstance(valor, dict):
            df = pd.concat([df, pd.DataFrame([valor])], ignore_index=True)
            df.to_csv(ruta, index=False)

        elif operacion == "eliminar_fila" and col_clave:
            df = df[df[col_clave].astype(str) != str(clave)]
            df.to_csv(ruta, index=False)

    return tmp


def _coercer_valor(valor, col_dtype) -> object:
    """
    Convierte valor al tipo nativo de la columna para que el CSV resultante
    sea coherente con el original. Acepta int, float, bool, str como entrada.
    """
    s = str(valor).strip()
    try:
        if pd.api.types.is_integer_dtype(col_dtype):
            # bool → int primero, luego float → int
            if isinstance(valor, bool):
                return int(valor)
            return int(float(s))
        elif pd.api.types.is_float_dtype(col_dtype):
            return float(s)
    except (ValueError, TypeError):
        pass
    # Fallback: devolver como string; el loader usa .strip() == "1" para activa
    return s


def _col_clave(df: pd.DataFrame) -> str | None:
    for c in ["id", "parametro", "id_regla", "id_campana"]:
        if c in df.columns:
            return c
    return df.columns[0] if len(df.columns) > 0 else None


# ---------------------------------------------------------------------------
# Simulación principal
# ---------------------------------------------------------------------------

def _correr_simulacion(clientes: pd.DataFrame, cfg: Config) -> ResultadoSimulacion:
    total = len(clientes)
    funnel: list[FunnelCapa] = []

    # ── Capa 0: total inicial ─────────────────────────────────────────────
    funnel.append(FunnelCapa(
        nombre="Total clientes",
        clientes_entran=total,
        clientes_salen=total,
    ))

    # ── Capa 1: Elegibilidad (con motivos por regla) ──────────────────────
    elegibles_ids, motivos_exclusion = _elegibilidad_con_motivos(clientes, cfg)
    n_elegibles = len(elegibles_ids)

    funnel.append(FunnelCapa(
        nombre="Pasan elegibilidad",
        clientes_entran=total,
        clientes_salen=n_elegibles,
        motivos=motivos_exclusion,
    ))

    # ── Capa 2: Scoring / combinaciones con score válido ──────────────────
    if n_elegibles > 0:
        clientes_eleg = clientes[clientes["id_cliente"].isin(elegibles_ids)]
        elegibles_df  = calcular_elegibilidad(clientes_eleg, cfg)
        scored        = calcular_scores(elegibles_df, cfg)
        scored        = rankear_por_cliente(scored)
        n_con_score   = scored["id_cliente"].nunique()
    else:
        scored      = pd.DataFrame()
        n_con_score = 0

    motivos_score: dict[str, int] = {}
    if n_elegibles > n_con_score:
        motivos_score["Sin combinación elegible con score suficiente"] = n_elegibles - n_con_score

    funnel.append(FunnelCapa(
        nombre="Con score válido",
        clientes_entran=n_elegibles,
        clientes_salen=n_con_score,
        motivos=motivos_score,
    ))

    # ── Capa 3: Asignación (cupos) ────────────────────────────────────────
    if n_con_score > 0:
        parrilla      = asignar(scored, cfg)
        asignados_df  = parrilla[parrilla["estado"] == "asignado"]
        n_asignados   = len(asignados_df)

        por_canal: dict[str, int] = {}
        if "canal" in asignados_df.columns:
            por_canal = asignados_df["canal"].value_counts().to_dict()

        por_campana: dict[str, int] = {}
        col_campana = next(
            (c for c in ["campana_1", "campana_id", "campana"] if c in asignados_df.columns),
            None,
        )
        if col_campana:
            por_campana = asignados_df[col_campana].dropna().value_counts().to_dict()

        ve_total = (
            float(asignados_df["valor_esperado_asignado"].sum())
            if "valor_esperado_asignado" in asignados_df.columns
            else 0.0
        )

        # Motivos de exclusión en asignación
        excluidos_asig = n_con_score - n_asignados
        motivos_asig: dict[str, int] = {}
        if excluidos_asig > 0:
            cupos = cfg.parametros.capacidad_por_corrida
            for canal, cupo in cupos.items():
                n_canal = por_canal.get(canal, 0)
                if n_canal >= cupo:
                    motivos_asig[f"Cupo agotado — {canal} (máx {cupo:,})"] = n_canal
            if not motivos_asig:
                motivos_asig["Sin cupo disponible en ningún canal"] = excluidos_asig
    else:
        n_asignados = 0
        por_canal   = {}
        por_campana = {}
        ve_total    = 0.0
        motivos_asig = {}

    funnel.append(FunnelCapa(
        nombre="Asignados (con cupo)",
        clientes_entran=n_con_score,
        clientes_salen=n_asignados,
        motivos=motivos_asig,
    ))

    cobertura = n_asignados / total * 100 if total > 0 else 0.0

    return ResultadoSimulacion(
        total_clientes=total,
        funnel=funnel,
        asignados=n_asignados,
        sin_accion=total - n_asignados,
        cobertura_pct=cobertura,
        valor_esperado_total=ve_total,
        por_canal=por_canal,
        por_campana=por_campana,
        campanas_activas=len(cfg.campanas_activas),
        reglas_activas=len(cfg.reglas_activas),
    )


# ---------------------------------------------------------------------------
# Elegibilidad con motivos de exclusión por regla
# ---------------------------------------------------------------------------

def _elegibilidad_con_motivos(
    clientes: pd.DataFrame,
    cfg: Config,
) -> tuple[set, dict[str, int]]:
    """
    Calcula qué clientes pasan la elegibilidad y por qué regla se excluyen los demás.

    Retorna:
        (ids_elegibles, {descripcion_regla: n_clientes_excluidos})
    """
    reglas_eleg  = [r for r in cfg.reglas_activas if r.tipo == "elegibilidad"]
    reglas_canal = [r for r in cfg.reglas_activas if r.tipo == "canal"]
    params       = cfg.parametros

    motivos: dict[str, int] = {}
    ids_elegibles: set = set()

    for campana in cfg.campanas_activas:
        # -- Reglas de elegibilidad de producto --
        mascara_excluidos = pd.Series(False, index=clientes.index)

        for regla in reglas_eleg:
            if regla.alcance_nivel == "global":
                aplica = True
            elif regla.alcance_nivel == "campana":
                aplica = campana.id in regla.alcance_valores
            else:
                aplica = False

            if not aplica:
                continue
            if regla.atributo not in clientes.columns:
                continue

            mask_esta   = _evaluar_regla(clientes[regla.atributo], regla, campana.producto)
            nuevos_excl = mask_esta & ~mascara_excluidos
            n = int(nuevos_excl.sum())
            if n > 0:
                desc = f"{regla.nombre} [{regla.id}] — {campana.nombre}"
                motivos[desc] = motivos.get(desc, 0) + n
            mascara_excluidos = mascara_excluidos | mask_esta

        # -- Umbral de score de producto --
        col_score = campana.columna_score
        if col_score in clientes.columns:
            mask_score = (
                pd.to_numeric(clientes[col_score], errors="coerce")
                < params.umbral_score_producto
            )
            nuevos_excl = mask_score & ~mascara_excluidos
            n = int(nuevos_excl.sum())
            if n > 0:
                desc = f"Score de producto < {params.umbral_score_producto} [{campana.nombre}]"
                motivos[desc] = motivos.get(desc, 0) + n
            mascara_excluidos = mascara_excluidos | mask_score

        clientes_eleg_prod = clientes[~mascara_excluidos]

        # -- Reglas de canal --
        for canal in campana.canales_permitidos:
            mask_canal = pd.Series(False, index=clientes_eleg_prod.index)

            for regla in reglas_canal:
                if regla.alcance_nivel == "canal":
                    aplica = canal in regla.alcance_valores
                elif regla.alcance_nivel == "global":
                    aplica = True
                else:
                    aplica = False

                if not aplica:
                    continue
                if regla.atributo not in clientes_eleg_prod.columns:
                    continue

                mask_esta   = _evaluar_regla(clientes_eleg_prod[regla.atributo], regla, campana.id)
                nuevos_excl = mask_esta & ~mask_canal
                n = int(nuevos_excl.sum())
                if n > 0:
                    desc = f"{regla.nombre} [{regla.id}] — canal {canal}"
                    motivos[desc] = motivos.get(desc, 0) + n
                mask_canal = mask_canal | mask_esta

            # Umbral de score de canal
            col_score_canal = f"score_canal_{canal}"
            if col_score_canal in clientes_eleg_prod.columns:
                mask_sc = (
                    pd.to_numeric(clientes_eleg_prod[col_score_canal], errors="coerce")
                    < params.umbral_score_canal
                )
                nuevos_excl = mask_sc & ~mask_canal
                n = int(nuevos_excl.sum())
                if n > 0:
                    desc = f"Score de canal < {params.umbral_score_canal} [canal {canal}]"
                    motivos[desc] = motivos.get(desc, 0) + n
                mask_canal = mask_canal | mask_sc

            # Política de contacto semanal (R15)
            if "contactos_semana_actual" in clientes_eleg_prod.columns:
                mask_cont = (
                    pd.to_numeric(
                        clientes_eleg_prod["contactos_semana_actual"], errors="coerce"
                    ) >= params.max_contactos_semana
                )
                nuevos_excl = mask_cont & ~mask_canal
                n = int(nuevos_excl.sum())
                if n > 0:
                    desc = f"Límite de contactos semanales (≥ {params.max_contactos_semana})"
                    motivos[desc] = motivos.get(desc, 0) + n
                mask_canal = mask_canal | mask_cont

            elegibles_canal = clientes_eleg_prod[~mask_canal]
            ids_elegibles.update(elegibles_canal["id_cliente"].tolist())

    return ids_elegibles, motivos
