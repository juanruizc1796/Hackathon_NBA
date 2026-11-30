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

if __name__ == "__main__":
    import sys
    config_dir = sys.argv[1] if len(sys.argv) > 1 else "config"
    try:
        cfg = cargar_config(config_dir)
        print(f"✓ Campañas cargadas:   {len(cfg.campanas)} ({len(cfg.campanas_activas)} activas)")
        print(f"✓ Reglas cargadas:     {len(cfg.reglas)} ({len(cfg.reglas_activas)} activas)")
        print(f"✓ Parámetros cargados: {len(cfg.parametros.raw)} entradas")
        print(f"  Modo priorización:   {cfg.parametros.modo_priorizacion}")
        print(f"  Pesos:               {cfg.parametros.pesos}")
        print(f"  Umbrales:            producto={cfg.parametros.umbral_score_producto}  canal={cfg.parametros.umbral_score_canal}")
        print(f"  Cupos por canal:     {cfg.parametros.capacidad_por_corrida}")
    except Exception as e:
        print(f"✗ Error al cargar config: {e}")
        sys.exit(1)
