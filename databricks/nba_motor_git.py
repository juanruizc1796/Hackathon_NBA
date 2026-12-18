# Databricks notebook source
# MAGIC %md
# MAGIC # Orquestador NBA — Nivel 1 (lift and shift)
# MAGIC
# MAGIC Corre el motor NBA **desde la Git folder, sin modificarlo** leyendo las 4 tablas de Unity Catalog y valida el
# MAGIC resultado contra la línea base (58.484 asignados, VE 9.791,4712).
# MAGIC
# MAGIC Pasos: 1) configurar ubicación de tablas · 2) importar el motor desde el repo (Git folder) ·
# MAGIC 3) exportar tablas a archivos temporales · 4) correr · 5) validar · 6) guardar la parrilla.

# COMMAND ----------

# 1) CONFIGURACIÓN — ajusta estos tres valores a donde quedaron tus tablas
CATALOG = "modelos_ciencia_datos_dev"
SCHEMA  = "analisis_descriptivos"
PREFIJO = "hackathon_"    # tablas: hackathon_clientes, hackathon_config_campanas, hackathon_config_reglas, hackathon_config_parametros

T_CLIENTES   = f"{CATALOG}.{SCHEMA}.{PREFIJO}clientes"
T_CAMPANAS   = f"{CATALOG}.{SCHEMA}.{PREFIJO}config_campanas"
T_REGLAS     = f"{CATALOG}.{SCHEMA}.{PREFIJO}config_reglas"
T_PARAMETROS = f"{CATALOG}.{SCHEMA}.{PREFIJO}config_parametros"
T_PARRILLA   = f"{CATALOG}.{SCHEMA}.{PREFIJO}parrilla"      # se crea al final

DIR_ENTRADA = "/tmp/nba/entrada"     # disco local del driver (no requiere Volumes)
DIR_SALIDA  = "/tmp/nba/salida"

# COMMAND ----------

# 2) MOTOR — se importa desde el repo (Git folder); no se copia código
import os, sys

# En una Git folder, la raíz del repo normalmente ya está en sys.path; esto lo asegura.
REPO_ROOT = os.path.abspath(os.path.join(os.getcwd(), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from orchestrator import run
print("Motor importado desde:", REPO_ROOT)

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
