"""
build_notebook.py — Genera el notebook de Databricks del Nivel 1 a partir del motor.

Uso (desde la raíz del repo):
    python3 databricks/build_notebook.py          # solo nba_motor_nivel1.py (autocontenido)
    python3 databricks/build_notebook.py --git    # además regenera nba_motor_git.py (sobrescribe)

nba_motor_git.py se mantiene a mano (también lo edita Genie Code en Databricks): no se
regenera salvo que se pida con --git. El motor se actualiza editando engine/ y orchestrator.py,
y ese notebook lo importa directamente del repo.

Produce databricks/nba_motor_nivel1.py en formato "Databricks notebook source".
Se importa en Databricks con Workspace > Import (o se abre/pega en un notebook nuevo).

El motor NO se modifica: cada módulo de engine/ se incrusta tal cual en su propia celda
(solo se quitan los imports internos `from engine.x import ...`, los sys.path y los
bloques `if __name__ == "__main__"`). Así lo que corre en Databricks es el mismo código.
"""

from __future__ import annotations

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SALIDA = RAIZ / "databricks" / "nba_motor_nivel1.py"

MODULOS = [
    ("loader",      "engine/loader.py"),
    ("eligibility", "engine/eligibility.py"),
    ("scorer",      "engine/scorer.py"),
    ("allocator",   "engine/allocator.py"),
    ("explainer",   "engine/explainer.py"),
    ("orchestrator", "orchestrator.py"),
]

SEP = "\n# COMMAND ----------\n\n"


def limpiar(texto: str) -> str:
    """Quita lo que solo tiene sentido fuera de un notebook."""
    # 1) cortar el bloque if __name__ == "__main__": hasta el final
    texto = re.split(r'^if __name__ == ["\']__main__["\']:', texto, flags=re.M)[0]
    # 2) quitar imports internos y manipulación de sys.path
    lineas = []
    for ln in texto.splitlines():
        if re.match(r"^from engine\.\w+ import ", ln):
            continue
        if "sys.path.insert" in ln:
            continue
        lineas.append(ln)
    return "\n".join(lineas).rstrip() + "\n"


def md(texto: str) -> str:
    return "\n".join(f"# MAGIC {ln}" if ln else "# MAGIC" for ln in texto.strip().splitlines())


celdas: list[str] = []

celdas.append("# Databricks notebook source\n" + md("""
%md
# Orquestador NBA — Nivel 1 (lift and shift)

Corre el motor NBA **sin modificarlo** leyendo las 4 tablas de Unity Catalog y valida el
resultado contra la línea base (58.484 asignados, VE 9.791,4712).

Pasos: 1) configurar ubicación de tablas · 2) definir el motor (6 celdas) ·
3) exportar tablas a archivos temporales · 4) correr · 5) validar · 6) guardar la parrilla.
"""))

celdas.append('''# 1) CONFIGURACIÓN — ajusta estos tres valores a donde quedaron tus tablas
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
''')

for nombre, ruta in MODULOS:
    codigo = limpiar((RAIZ / ruta).read_text(encoding="utf-8"))
    celdas.append(f"# 2) MOTOR — {ruta}\n{codigo}")

celdas.append('''# 3) EXPORTAR LAS TABLAS A ARCHIVOS TEMPORALES (el motor lee CSV, tal cual en el MVP)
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
''')

celdas.append('''# 4) CORRER EL MOTOR
parrilla = run(
    config_dir=DIR_ENTRADA,
    clientes_path=f"{DIR_ENTRADA}/clientes.csv",
    output_path=f"{DIR_SALIDA}/parrilla.csv",
    verbose=True,
)
''')

celdas.append('''# 5) VALIDAR CONTRA LA LÍNEA BASE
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
''')

celdas.append('''# 6) GUARDAR LA PARRILLA COMO TABLA (mismo formato de 6 columnas del jurado)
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
''')

SALIDA.write_text(SEP.join(celdas), encoding="utf-8")
print(f"Notebook generado: {SALIDA.relative_to(RAIZ)}  ({len(celdas)} celdas)")

# ---------------------------------------------------------------------------
# Variante para carpeta Git: el motor se importa del repo en vez de incrustarse
# ---------------------------------------------------------------------------
SALIDA_GIT = RAIZ / "databricks" / "nba_motor_git.py"

celda_import = '''# 2) MOTOR — se importa desde el repo (Git folder); no se copia código
import os, sys

# En una Git folder, la raíz del repo normalmente ya está en sys.path; esto lo asegura.
REPO_ROOT = os.path.abspath(os.path.join(os.getcwd(), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from orchestrator import run
print("Motor importado desde:", REPO_ROOT)
'''

n_modulos = len(MODULOS)
celdas_git = celdas[:2] + [celda_import] + celdas[2 + n_modulos:]
celdas_git[0] = celdas_git[0].replace(
    "2) definir el motor (6 celdas)", "2) importar el motor desde el repo (Git folder)"
).replace("Corre el motor NBA **sin modificarlo**", "Corre el motor NBA **desde la Git folder, sin modificarlo**")
import sys
if "--git" in sys.argv:
    SALIDA_GIT.write_text(SEP.join(celdas_git), encoding="utf-8")
    print(f"Notebook generado: {SALIDA_GIT.relative_to(RAIZ)}  ({len(celdas_git)} celdas)")
else:
    print(f"{SALIDA_GIT.relative_to(RAIZ)} no se toca (se mantiene a mano; usa --git para regenerarlo)")
