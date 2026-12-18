# Databricks notebook source
# MAGIC %md
# MAGIC # Orquestador NBA — Nivel 1 (lift and shift)
# MAGIC
# MAGIC Corre el motor NBA **sin modificarlo** leyendo las 4 tablas de Unity Catalog y valida el
# MAGIC resultado contra la línea base (58.484 asignados, VE 9.791,4712).
# MAGIC
# MAGIC Pasos: 1) configurar ubicación de tablas · 2) definir el motor (6 celdas) ·
# MAGIC 3) exportar tablas a archivos temporales · 4) correr · 5) validar · 6) guardar la parrilla.
# COMMAND ----------

# 1) CONFIGURACIÓN — ajusta estos tres valores a donde quedaron tus tablas
CATALOG = "modelos_ciencia_datos_dev"
SCHEMA  = "default"
PREFIJO = "nba_"          # tablas: nba_clientes, nba_config_campanas, nba_config_reglas, nba_config_parametros

T_CLIENTES   = f"{CATALOG}.{SCHEMA}.{PREFIJO}clientes"
T_CAMPANAS   = f"{CATALOG}.{SCHEMA}.{PREFIJO}config_campanas"
T_REGLAS     = f"{CATALOG}.{SCHEMA}.{PREFIJO}config_reglas"
T_PARAMETROS = f"{CATALOG}.{SCHEMA}.{PREFIJO}config_parametros"
T_PARRILLA   = f"{CATALOG}.{SCHEMA}.{PREFIJO}parrilla"      # se crea al final

DIR_ENTRADA = "/tmp/nba/entrada"     # disco local del driver (no requiere Volumes)
DIR_SALIDA  = "/tmp/nba/salida"

# COMMAND ----------

# 2) MOTOR — engine/loader.py
"""
loader.py — Carga y valida los tres archivos de configuración del motor NBA.

Responsabilidad única: leer config_campanas.csv, config_reglas.csv y
config_parametros.csv, validar integridad básica y devolver objetos tipados
listos para consumir. Si algo falla, lanza un error descriptivo antes de que
el motor arranque.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Dataclasses de dominio
# ---------------------------------------------------------------------------

@dataclass
class Campana:
    id: str
    nombre: str
    producto: str
    objetivo: str
    columna_score: str          # nombre de la columna en clientes.csv
    valor_negocio: float        # 0–1
    canales_permitidos: list[str]
    vigencia_inicio: str        # ISO date string
    vigencia_fin: str           # ISO date string
    activa: bool


@dataclass
class Regla:
    id: str
    nombre: str
    tipo: str                   # 'elegibilidad' | 'canal'
    alcance_nivel: str          # 'global' | 'campana' | 'canal'
    alcance_valores: list[str]  # ids de campaña o nombres de canal; vacío = todos
    atributo: str               # columna de clientes.csv a evaluar
    operador: str               # '==' | '!=' | '<' | '<=' | '>' | '>=' | 'en' | 'contiene'
    valor: str                  # valor raw; se parsea según tipo en eligibility
    accion: str                 # 'excluir'
    activa: bool


@dataclass
class Parametros:
    # Priorización
    modo_priorizacion: str                      # 'ponderado' | 'jerarquia_estricta'
    jerarquia: list[str]                        # orden de campañas por prioridad
    pesos: dict[str, float]                     # score_producto, valor_negocio, jerarquia
    umbral_score_producto: float

    # Canal
    criterio_canal: str                         # 'score_canal' | 'orden_preferencia'
    orden_preferencia_canal: list[str]
    umbral_score_canal: float                   # umbral global (fallback)
    umbral_score_canal_por_canal: dict[str, float]  # umbral diferenciado por canal
    capacidad_por_corrida: dict[str, int]       # canal → cupo

    # Política de contacto
    canales_por_cliente: int
    max_contactos_semana: int
    max_productos_por_canal: dict[str, int]     # canal → tope de productos

    # Raw: acceso directo al dict para parámetros no tipados explícitamente
    raw: dict[str, str] = field(default_factory=dict, repr=False)


# ---------------------------------------------------------------------------
# Funciones de carga
# ---------------------------------------------------------------------------

OPERADORES_VALIDOS = {"==", "!=", "<", "<=", ">", ">=", "en", "contiene"}
TIPOS_REGLA_VALIDOS = {"elegibilidad", "canal"}
ALCANCES_VALIDOS = {"global", "campana", "canal"}
ACCIONES_VALIDAS = {"excluir"}


def _leer_csv(path: Path) -> list[dict[str, str]]:
    """Lee un CSV y devuelve lista de dicts. Falla claro si el archivo no existe."""
    if not path.exists():
        raise FileNotFoundError(f"Archivo de configuración no encontrado: {path}")
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def cargar_campanas(path: Path) -> list[Campana]:
    """Carga y valida config_campanas.csv."""
    campos_obligatorios = {
        "id", "nombre", "producto", "columna_score",
        "valor_negocio", "canales_permitidos", "activa",
    }
    filas = _leer_csv(path)
    campanas: list[Campana] = []

    for i, fila in enumerate(filas, start=2):  # start=2 porque la fila 1 es encabezado
        faltantes = campos_obligatorios - set(fila.keys())
        if faltantes:
            raise ValueError(f"config_campanas fila {i}: faltan campos {faltantes}")

        try:
            valor_negocio = float(fila["valor_negocio"])
        except ValueError:
            raise ValueError(
                f"config_campanas fila {i} (id={fila.get('id')}): "
                f"valor_negocio '{fila['valor_negocio']}' no es numérico"
            )

        if not (0.0 <= valor_negocio <= 1.0):
            raise ValueError(
                f"config_campanas fila {i} (id={fila.get('id')}): "
                f"valor_negocio debe estar entre 0 y 1, recibido {valor_negocio}"
            )

        canales = [c.strip() for c in fila["canales_permitidos"].split("|") if c.strip()]
        if not canales:
            raise ValueError(
                f"config_campanas fila {i} (id={fila.get('id')}): "
                f"canales_permitidos está vacío"
            )

        campanas.append(Campana(
            id=fila["id"].strip(),
            nombre=fila["nombre"].strip(),
            producto=fila["producto"].strip(),
            objetivo=fila.get("objetivo", "").strip(),
            columna_score=fila["columna_score"].strip(),
            valor_negocio=valor_negocio,
            canales_permitidos=canales,
            vigencia_inicio=fila.get("vigencia_inicio", "").strip(),
            vigencia_fin=fila.get("vigencia_fin", "").strip(),
            activa=fila["activa"].strip() == "1",
        ))

    if not campanas:
        raise ValueError("config_campanas.csv no contiene ninguna campaña")

    return campanas


def cargar_reglas(path: Path) -> list[Regla]:
    """Carga y valida config_reglas.csv."""
    campos_obligatorios = {
        "id", "nombre", "tipo", "alcance_nivel",
        "atributo", "operador", "valor", "accion", "activa",
    }
    filas = _leer_csv(path)
    reglas: list[Regla] = []

    for i, fila in enumerate(filas, start=2):
        faltantes = campos_obligatorios - set(fila.keys())
        if faltantes:
            raise ValueError(f"config_reglas fila {i}: faltan campos {faltantes}")

        tipo = fila["tipo"].strip()
        if tipo not in TIPOS_REGLA_VALIDOS:
            raise ValueError(
                f"config_reglas fila {i} (id={fila.get('id')}): "
                f"tipo '{tipo}' inválido, debe ser uno de {TIPOS_REGLA_VALIDOS}"
            )

        alcance = fila["alcance_nivel"].strip()
        if alcance not in ALCANCES_VALIDOS:
            raise ValueError(
                f"config_reglas fila {i} (id={fila.get('id')}): "
                f"alcance_nivel '{alcance}' inválido, debe ser uno de {ALCANCES_VALIDOS}"
            )

        operador = fila["operador"].strip()
        if operador not in OPERADORES_VALIDOS:
            raise ValueError(
                f"config_reglas fila {i} (id={fila.get('id')}): "
                f"operador '{operador}' inválido, debe ser uno de {OPERADORES_VALIDOS}"
            )

        accion = fila["accion"].strip()
        if accion not in ACCIONES_VALIDAS:
            raise ValueError(
                f"config_reglas fila {i} (id={fila.get('id')}): "
                f"accion '{accion}' inválida, debe ser una de {ACCIONES_VALIDAS}"
            )

        alcance_valores_raw = fila.get("alcance_valores", "").strip()
        alcance_valores = (
            [v.strip() for v in alcance_valores_raw.split("|") if v.strip()]
            if alcance_valores_raw else []
        )

        reglas.append(Regla(
            id=fila["id"].strip(),
            nombre=fila["nombre"].strip(),
            tipo=tipo,
            alcance_nivel=alcance,
            alcance_valores=alcance_valores,
            atributo=fila["atributo"].strip(),
            operador=operador,
            valor=fila["valor"].strip(),
            accion=accion,
            activa=fila["activa"].strip() == "1",
        ))

    return reglas


def cargar_parametros(path: Path) -> Parametros:
    """Carga y valida config_parametros.csv (formato clave=valor)."""
    filas = _leer_csv(path)
    raw: dict[str, str] = {fila["parametro"].strip(): fila["valor"].strip() for fila in filas}

    def get(key: str, requerido: bool = True) -> str:
        if key not in raw:
            if requerido:
                raise ValueError(f"config_parametros: falta parámetro obligatorio '{key}'")
            return ""
        return raw[key]

    def get_float(key: str) -> float:
        v = get(key)
        try:
            return float(v)
        except ValueError:
            raise ValueError(f"config_parametros '{key}': '{v}' no es numérico")

    def get_int(key: str) -> int:
        v = get(key)
        try:
            return int(v)
        except ValueError:
            raise ValueError(f"config_parametros '{key}': '{v}' no es entero")

    def get_lista(key: str) -> list[str]:
        return [x.strip() for x in get(key).split("|") if x.strip()]

    # Pesos
    pesos = {
        "score_producto": get_float("priorizacion.pesos.score_producto"),
        "valor_negocio":  get_float("priorizacion.pesos.valor_negocio"),
        "jerarquia":      get_float("priorizacion.pesos.jerarquia"),
    }
    suma_pesos = sum(pesos.values())
    if abs(suma_pesos - 1.0) > 0.001:
        raise ValueError(
            f"config_parametros: los pesos de priorización suman {suma_pesos:.4f}, deben sumar 1.0"
        )

    # Capacidad por canal
    canales_conocidos = ["asesor", "whatsapp", "correo", "sms"]
    capacidad: dict[str, int] = {}
    for canal in canales_conocidos:
        key = f"canal.capacidad_por_corrida.{canal}"
        if key in raw:
            capacidad[canal] = int(get(key))

    # Máximo de productos por canal
    max_prod: dict[str, int] = {}
    for canal in canales_conocidos:
        key = f"politica_contacto.max_productos_por_canal.{canal}"
        if key in raw:
            max_prod[canal] = int(get(key))

    # Umbral de score de canal diferenciado por canal
    umbral_global = get_float("canal.umbral_score_canal")
    umbral_por_canal: dict[str, float] = {}
    for canal in canales_conocidos:
        key = f"canal.umbral_score_canal.{canal}"
        umbral_por_canal[canal] = float(raw[key]) if key in raw else umbral_global

    return Parametros(
        modo_priorizacion=get("priorizacion.modo"),
        jerarquia=get_lista("priorizacion.jerarquia"),
        pesos=pesos,
        umbral_score_producto=get_float("priorizacion.umbral_score_producto"),
        criterio_canal=get("canal.criterio"),
        orden_preferencia_canal=get_lista("canal.orden_preferencia"),
        umbral_score_canal=umbral_global,
        umbral_score_canal_por_canal=umbral_por_canal,
        capacidad_por_corrida=capacidad,
        canales_por_cliente=get_int("politica_contacto.canales_por_cliente"),
        max_contactos_semana=get_int("politica_contacto.max_contactos_semana"),
        max_productos_por_canal=max_prod,
        raw=raw,
    )


# ---------------------------------------------------------------------------
# Punto de entrada: carga los tres archivos juntos
# ---------------------------------------------------------------------------

@dataclass
class Config:
    campanas: list[Campana]
    reglas: list[Regla]
    parametros: Parametros

    @property
    def campanas_activas(self) -> list[Campana]:
        return [c for c in self.campanas if c.activa]

    @property
    def reglas_activas(self) -> list[Regla]:
        return [r for r in self.reglas if r.activa]

    def campana_por_id(self, campana_id: str) -> Campana | None:
        return next((c for c in self.campanas if c.id == campana_id), None)


def cargar_config(config_dir: str | Path) -> Config:
    """
    Carga los tres archivos de configuración desde un directorio.

    Uso:
        from engine.loader import cargar_config
        config = cargar_config("config/")
    """
    base = Path(config_dir)
    campanas   = cargar_campanas(base / "config_campanas.csv")
    reglas     = cargar_reglas(base / "config_reglas.csv")
    parametros = cargar_parametros(base / "config_parametros.csv")
    return Config(campanas=campanas, reglas=reglas, parametros=parametros)


# ---------------------------------------------------------------------------
# Smoke test rápido cuando se ejecuta directamente
# ---------------------------------------------------------------------------

# COMMAND ----------

# 2) MOTOR — engine/eligibility.py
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

# COMMAND ----------

# 2) MOTOR — engine/scorer.py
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

# COMMAND ----------

# 2) MOTOR — engine/allocator.py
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

# COMMAND ----------

# 2) MOTOR — engine/explainer.py
"""
explainer.py — Genera la razón legible de cada decisión de asignación.

v1.0: texto determinístico basado en reglas.
v2.0 (pendiente): llamada a LLM para razón en lenguaje más natural.
"""

from __future__ import annotations

import pandas as pd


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

# COMMAND ----------

# 2) MOTOR — orchestrator.py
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

# COMMAND ----------

# 3) EXPORTAR LAS TABLAS A ARCHIVOS TEMPORALES (el motor lee CSV, tal cual en el MVP)
import os
os.makedirs(DIR_ENTRADA, exist_ok=True)
os.makedirs(DIR_SALIDA, exist_ok=True)

exportes = [
    (T_CLIENTES,   "clientes.csv"),
    (T_CAMPANAS,   "config_campanas.csv"),
    (T_REGLAS,     "config_reglas.csv"),
    (T_PARAMETROS, "config_parametros.csv"),
]
for tabla, archivo in exportes:
    pdf = spark.table(tabla).toPandas()
    pdf.to_csv(f"{DIR_ENTRADA}/{archivo}", index=False)
    print(f"{tabla:<62} -> {archivo:<24} {len(pdf):>8,} filas x {pdf.shape[1]} columnas")

# COMMAND ----------

# 4) CORRER EL MOTOR
parrilla = run(
    config_dir=DIR_ENTRADA,
    clientes_path=f"{DIR_ENTRADA}/clientes.csv",
    output_path=f"{DIR_SALIDA}/parrilla.csv",
    verbose=True,
)

# COMMAND ----------

# 5) VALIDAR CONTRA LA LÍNEA BASE
asig = parrilla[parrilla["estado"] == "asignado"]
sin  = parrilla[parrilla["estado"] == "sin_accion"]
ve   = float(asig["valor_esperado_asignado"].sum())

esperado = {"asignados": 58484, "sin_accion": 41516, "ve_total": 9791.4712}
real     = {"asignados": len(asig), "sin_accion": len(sin), "ve_total": round(ve, 4)}

ok = (
    len(parrilla) == 100000
    and real["asignados"] == esperado["asignados"]
    and real["sin_accion"] == esperado["sin_accion"]
    and abs(real["ve_total"] - esperado["ve_total"]) < 1e-3
)
print(f"Filas de la parrilla: {len(parrilla):,} (esperado 100,000: una por cliente)")
print(f"{'':<12}{'esperado':>14}{'obtenido':>14}")
for k in esperado:
    print(f"{k:<12}{esperado[k]:>14,}{real[k]:>14,}")
print()
print("RESULTADO:", "OK: reproduce la línea base" if ok else "DIFERENTE: revisar tipos y vacios de las tablas")

# COMMAND ----------

# 6) GUARDAR LA PARRILLA COMO TABLA (mismo formato de 6 columnas del jurado)
from pyspark.sql.types import StructType, StructField, StringType

columnas = ["id_cliente", "estado", "canal", "campana_1", "campana_2", "razon"]
salida = parrilla[columnas].astype("object").where(parrilla[columnas].notna(), None)
schema = StructType([StructField(c, StringType(), True) for c in columnas])

(spark.createDataFrame(salida, schema=schema)
      .write.mode("overwrite").saveAsTable(T_PARRILLA))
print(f"Parrilla guardada en {T_PARRILLA}: {len(salida):,} filas")

# Distribución canal x campaña (asignados)
display(
    asig.groupby(["canal", "campana_1"]).size().reset_index(name="clientes")
        .sort_values(["canal", "campana_1"])
)
