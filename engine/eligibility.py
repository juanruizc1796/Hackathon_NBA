"""
eligibility.py — Capa 1 del motor NBA: filtros duros de elegibilidad.

Recibe el DataFrame de clientes y la configuración cargada por loader.py.
Devuelve una tabla larga con todas las combinaciones (cliente, campaña, canal)
que superan las reglas activas.

La lógica de evaluación es completamente data-driven: lee el operador y el
atributo de config_reglas.csv sin ningún valor hardcodeado.
"""

from __future__ import annotations

import pandas as pd
from engine.loader import Config, Regla


# ---------------------------------------------------------------------------
# Motor de evaluación de reglas
# ---------------------------------------------------------------------------

def _evaluar_regla(serie: pd.Series, regla: Regla, campana_id: str) -> pd.Series:
    """
    Aplica una regla sobre una Serie de clientes y devuelve una máscara booleana
    donde True = el cliente FALLA esta regla (debe ser excluido).

    Soporta el token especial '$producto' en el valor de la regla: se reemplaza
    por el código de producto de la campaña activa (ej. 'TER', 'VCH', 'OTT').
    """
    atributo = regla.atributo
    operador = regla.operador
    valor_raw = regla.valor

    # Resolver token dinámico: $producto se sustituye por el código de campaña
    # que se pasa como contexto (usado en R06: "no repetir producto ofertado en el mes").
    # campana_id aquí es el CÓDIGO de producto (ej. "TER"), no el id de campaña ("C-TER"),
    # porque la columna productos_ofertados_mes usa códigos cortos.
    valor_raw = valor_raw.replace("$producto", campana_id)

    col = serie  # Serie con los valores del atributo para todos los clientes

    if operador == "==":
        # Comparación de igualdad; intenta numérica primero
        try:
            return col == float(valor_raw)
        except ValueError:
            return col.astype(str) == valor_raw

    elif operador == "!=":
        try:
            return col != float(valor_raw)
        except ValueError:
            return col.astype(str) != valor_raw

    elif operador == "<":
        return pd.to_numeric(col, errors="coerce") < float(valor_raw)

    elif operador == "<=":
        return pd.to_numeric(col, errors="coerce") <= float(valor_raw)

    elif operador == ">":
        return pd.to_numeric(col, errors="coerce") > float(valor_raw)

    elif operador == ">=":
        return pd.to_numeric(col, errors="coerce") >= float(valor_raw)

    elif operador == "en":
        # Valor es una lista separada por '|'; excluye si el cliente ESTÁ en la lista
        valores = [v.strip() for v in valor_raw.split("|")]
        return col.astype(str).isin(valores)

    elif operador == "contiene":
        # Usado para campos multi-valor como 'productos_ofertados_mes' (ej. "TER|VCH")
        # Excluye si la columna contiene el valor buscado como token
        patron = r'(?:^|\|)' + pd.Series([valor_raw]).str.strip().iloc[0] + r'(?:\||$)'
        return col.astype(str).str.contains(patron, regex=True, na=False)

    else:
        raise ValueError(f"Operador no soportado en eligibility: '{operador}'")


# ---------------------------------------------------------------------------
# Función principal
# ---------------------------------------------------------------------------

def calcular_elegibilidad(
    clientes: pd.DataFrame,
    config: Config,
) -> pd.DataFrame:
    """
    Genera la tabla de elegibilidad: una fila por cada combinación
    (id_cliente, campana_id, canal) que pasa todas las reglas activas.

    Columnas de salida:
        id_cliente, campana_id, canal

    Solo se incluyen combinaciones elegibles. Las excluidas no aparecen.
    """

    reglas_activas = config.reglas_activas
    campanas_activas = config.campanas_activas
    params = config.parametros

    # Separar reglas por tipo para aplicarlas en el orden correcto
    reglas_elegibilidad = [r for r in reglas_activas if r.tipo == "elegibilidad"]
    reglas_canal        = [r for r in reglas_activas if r.tipo == "canal"]

    # Precalcular la posición de jerarquía de cada campaña (0 = más prioritaria)
    jerarquia_idx = {cid: i for i, cid in enumerate(params.jerarquia)}

    filas_elegibles: list[dict] = []

    for campana in campanas_activas:
        # --- Paso 1: aplicar reglas de elegibilidad de producto ---
        # Iniciamos con todos los clientes elegibles para esta campaña
        mascara_excluidos = pd.Series(False, index=clientes.index)

        for regla in reglas_elegibilidad:
            # Determinar si esta regla aplica a esta campaña
            if regla.alcance_nivel == "global":
                aplica = True
            elif regla.alcance_nivel == "campana":
                aplica = campana.id in regla.alcance_valores
            else:
                # Regla de tipo 'elegibilidad' con alcance 'canal' — no debería ocurrir,
                # pero lo ignoramos de forma segura
                aplica = False

            if not aplica:
                continue

            if regla.atributo not in clientes.columns:
                raise ValueError(
                    f"Regla {regla.id}: atributo '{regla.atributo}' "
                    f"no existe en el DataFrame de clientes"
                )

            mascara_esta_regla = _evaluar_regla(
                clientes[regla.atributo], regla, campana.producto
            )
            mascara_excluidos = mascara_excluidos | mascara_esta_regla

        # Restricción R08 (umbral de score de producto): viene de parámetros, no de reglas
        col_score = campana.columna_score
        if col_score not in clientes.columns:
            raise ValueError(
                f"Campaña {campana.id}: columna de score '{col_score}' "
                f"no existe en el DataFrame de clientes"
            )
        mascara_excluidos = mascara_excluidos | (
            pd.to_numeric(clientes[col_score], errors="coerce") < params.umbral_score_producto
        )

        clientes_elegibles_producto = clientes[~mascara_excluidos]

        if clientes_elegibles_producto.empty:
            continue

        # --- Paso 2: para cada canal permitido, aplicar reglas de canal ---
        for canal in campana.canales_permitidos:

            mascara_canal_excluidos = pd.Series(
                False, index=clientes_elegibles_producto.index
            )

            for regla in reglas_canal:
                # Regla de canal aplica si su alcance_nivel es 'canal' y el canal coincide,
                # o si es 'global' (aplica a todos los canales)
                if regla.alcance_nivel == "canal":
                    aplica = canal in regla.alcance_valores
                elif regla.alcance_nivel == "global":
                    aplica = True
                else:
                    aplica = False

                if not aplica:
                    continue

                if regla.atributo not in clientes_elegibles_producto.columns:
                    raise ValueError(
                        f"Regla {regla.id}: atributo '{regla.atributo}' "
                        f"no existe en el DataFrame de clientes"
                    )

                mascara_esta_regla = _evaluar_regla(
                    clientes_elegibles_producto[regla.atributo], regla, campana.id
                )
                mascara_canal_excluidos = mascara_canal_excluidos | mascara_esta_regla

            # Restricción R11 (umbral de score de canal): viene de parámetros
            # Usa umbral diferenciado por canal si está configurado; fallback al global.
            umbral_canal = params.umbral_score_canal_por_canal.get(
                canal, params.umbral_score_canal
            )
            col_score_canal = f"score_canal_{canal}"
            if col_score_canal in clientes_elegibles_producto.columns:
                mascara_canal_excluidos = mascara_canal_excluidos | (
                    pd.to_numeric(
                        clientes_elegibles_producto[col_score_canal], errors="coerce"
                    ) < umbral_canal
                )

            # Restricción R15: política de contacto semanal
            if "contactos_semana_actual" in clientes_elegibles_producto.columns:
                mascara_canal_excluidos = mascara_canal_excluidos | (
                    pd.to_numeric(
                        clientes_elegibles_producto["contactos_semana_actual"],
                        errors="coerce"
                    ) >= params.max_contactos_semana
                )

            clientes_elegibles_canal = clientes_elegibles_producto[~mascara_canal_excluidos]

            if clientes_elegibles_canal.empty:
                continue

            # --- Paso 3: registrar combinaciones elegibles ---
            pos_jerarquia = jerarquia_idx.get(campana.id, len(params.jerarquia))

            batch = pd.DataFrame({
                "id_cliente":      clientes_elegibles_canal["id_cliente"].values,
                "campana_id":      campana.id,
                "canal":           canal,
                "score_producto":  pd.to_numeric(
                                       clientes_elegibles_canal[col_score].values,
                                       errors="coerce"
                                   ),
                "score_canal":     pd.to_numeric(
                                       clientes_elegibles_canal.get(
                                           col_score_canal,
                                           pd.Series(0.0, index=clientes_elegibles_canal.index)
                                       ).values,
                                       errors="coerce"
                                   ),
                "valor_negocio":   campana.valor_negocio,
                "jerarquia_pos":   pos_jerarquia,   # 0 = más prioritaria
            })
            filas_elegibles.append(batch)

    if not filas_elegibles:
        return pd.DataFrame(columns=[
            "id_cliente", "campana_id", "canal",
            "score_producto", "score_canal", "valor_negocio", "jerarquia_pos"
        ])

    return pd.concat(filas_elegibles, ignore_index=True)


def explicar_no_elegibles(clientes: pd.DataFrame, config: Config) -> pd.Series:
    """
    Para clientes SIN ninguna combinación elegible, construye la razón con el id de la
    primera regla que descarta cada campaña, en el formato del reto:

        "Sin campana elegible (C-VCH:R01;C-TER:R01;C-OTT:R05)"

    Marcadores que no son reglas de la configuración:
        UMBRAL_PRODUCTO : score de producto menor al umbral
        SIN_CANAL       : pasa el producto pero ningún canal permitido sirve
                          (autorización, regla de canal o score de canal menor al umbral)

    Si el cliente ya alcanzó el tope semanal de contactos, la razón es "Tope semanal de contactos".
    Devuelve una Serie indexada por id_cliente. No altera la elegibilidad: solo la explica.
    """
    params = config.parametros
    reglas_elegibilidad = [r for r in config.reglas_activas if r.tipo == "elegibilidad"]
    reglas_canal        = [r for r in config.reglas_activas if r.tipo == "canal"]

    razones_por_campana: dict[str, pd.Series] = {}

    for campana in config.campanas_activas:
        causa = pd.Series("", index=clientes.index, dtype=object)

        def _marcar(mascara: pd.Series, etiqueta: str) -> None:
            vacio = causa == ""
            causa.loc[mascara & vacio] = etiqueta

        for regla in reglas_elegibilidad:
            if regla.alcance_nivel == "global":
                aplica = True
            elif regla.alcance_nivel == "campana":
                aplica = campana.id in regla.alcance_valores
            else:
                aplica = False
            if not aplica or regla.atributo not in clientes.columns:
                continue
            _marcar(_evaluar_regla(clientes[regla.atributo], regla, campana.producto), regla.id)

        _marcar(
            pd.to_numeric(clientes[campana.columna_score], errors="coerce") < params.umbral_score_producto,
            "UMBRAL_PRODUCTO",
        )

        # Si pasa el producto, el motivo es de canal: se marca SIN_CANAL cuando ningún canal sirve
        sirve_algun_canal = pd.Series(False, index=clientes.index)
        for canal in campana.canales_permitidos:
            excluido = pd.Series(False, index=clientes.index)
            for regla in reglas_canal:
                if regla.alcance_nivel == "canal":
                    aplica = canal in regla.alcance_valores
                elif regla.alcance_nivel == "global":
                    aplica = True
                else:
                    aplica = False
                if not aplica or regla.atributo not in clientes.columns:
                    continue
                excluido = excluido | _evaluar_regla(clientes[regla.atributo], regla, campana.id)
            umbral = params.umbral_score_canal_por_canal.get(canal, params.umbral_score_canal)
            col = f"score_canal_{canal}"
            if col in clientes.columns:
                excluido = excluido | (pd.to_numeric(clientes[col], errors="coerce") < umbral)
            sirve_algun_canal = sirve_algun_canal | ~excluido
        _marcar(~sirve_algun_canal, "SIN_CANAL")

        razones_por_campana[campana.id] = causa

    detalle = pd.Series("", index=clientes.index, dtype=object)
    for cid, causa in razones_por_campana.items():
        parte = (cid + ":" + causa).where(causa != "", None)
        detalle = detalle.where(parte.isna(), detalle + parte.fillna("") + ";")
    detalle = detalle.str.rstrip(";")
    razon = "Sin campana elegible (" + detalle + ")"

    if "contactos_semana_actual" in clientes.columns:
        tope = pd.to_numeric(clientes["contactos_semana_actual"], errors="coerce") >= params.max_contactos_semana
        razon = razon.where(~tope, "Tope semanal de contactos")

    razon.index = clientes["id_cliente"].values
    return razon


# ---------------------------------------------------------------------------
# Smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from engine.loader import cargar_config

    config_dir = sys.argv[1] if len(sys.argv) > 1 else "config"
    clientes_path = sys.argv[2] if len(sys.argv) > 2 else "config/clientes.csv"

    cfg = cargar_config(config_dir)
    clientes = pd.read_csv(clientes_path)
    print(f"Clientes cargados: {len(clientes):,}")

    elegibles = calcular_elegibilidad(clientes, cfg)
    print(f"Combinaciones elegibles: {len(elegibles):,}")
    print(f"Clientes con al menos una opción: {elegibles['id_cliente'].nunique():,}")
    print()
    print("Distribución por campaña y canal:")
    print(elegibles.groupby(["campana_id", "canal"]).size().to_string())
