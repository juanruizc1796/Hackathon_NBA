# Databricks notebook source
# MAGIC %md
# MAGIC # Orquestador NBA — Nivel 1 (lift and shift)
# MAGIC
# MAGIC Corre el motor NBA **desde la Git folder, sin modificarlo** leyendo las 4 tablas de Unity Catalog y valida el
# MAGIC resultado contra la línea base (58.484 asignados, VE 9.791,4712).
# MAGIC
# MAGIC Pasos: 1) configurar ubicación de tablas · 2) importar el motor desde el repo (Git folder) ·
# MAGIC 3) exportar tablas a archivos temporales · 4) correr · 5) validar restricciones y línea base · 6) guardar parrilla, historial, corrida y MLflow.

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

T_HISTORIAL  = f"{CATALOG}.{SCHEMA}.{PREFIJO}parrilla_historial"  # una corrida por run_id (append)
T_CORRIDAS   = f"{CATALOG}.{SCHEMA}.{PREFIJO}corridas"            # una fila por corrida (auditoría)

# Identidad de esta corrida
import uuid, time, datetime as dt
RUN_ID          = uuid.uuid4().hex[:12]
FECHA_EJECUCION = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)   # UTC
T_INICIO        = time.perf_counter()
print(f"run_id={RUN_ID}  fecha_ejecucion (UTC)={FECHA_EJECUCION:%Y-%m-%d %H:%M:%S}")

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
versiones_tablas = {}   # versión Delta de cada entrada: permite reconstruir con qué datos corrió
for tabla, archivo in exportes:
    pdf = spark.table(tabla).toPandas()
    pdf.to_csv(f"{DIR_ENTRADA}/{archivo}", index=False)
    try:
        versiones_tablas[tabla.split(".")[-1]] = int(spark.sql(f"DESCRIBE HISTORY {tabla} LIMIT 1").collect()[0]["version"])
    except Exception:
        versiones_tablas[tabla.split(".")[-1]] = None
    print(f"{tabla:<62} -> {archivo:<24} {len(pdf):>8,} filas x {pdf.shape[1]} columnas")
print("Versiones Delta de las entradas:", versiones_tablas)

# COMMAND ----------

# 4) CORRER EL MOTOR
parrilla = run(
    config_dir=DIR_ENTRADA,
    clientes_path=f"{DIR_ENTRADA}/clientes.csv",
    output_path=f"{DIR_SALIDA}/parrilla.csv",
    verbose=True,
)

# COMMAND ----------

# 5) VALIDAR: (a) las 16 restricciones deben dar 0 violaciones  (b) comparación informativa con la línea base
from validator import validar

resultados = validar(f"{DIR_SALIDA}/parrilla.csv", f"{DIR_ENTRADA}/clientes.csv", DIR_ENTRADA)
for r in resultados:
    marca = "OK " if r.ok else "XX "
    extra = "" if r.ok else f"  -> {r.violaciones} violaciones"
    print(f"{marca}{r.regla_id}: {r.descripcion}{extra}")
violaciones = sum(r.violaciones for r in resultados)
print(f"\nTOTAL VIOLACIONES: {violaciones}")

asig = parrilla[parrilla["estado"] == "asignado"]
sin  = parrilla[parrilla["estado"] == "sin_accion"]
ve   = float(asig["valor_esperado_asignado"].sum())

esperado = {"asignados": 58484, "sin_accion": 41516, "ve_total": 9791.4712}
real     = {"asignados": len(asig), "sin_accion": len(sin), "ve_total": round(ve, 4)}
coincide_linea_base = (
    len(parrilla) == 100000
    and real["asignados"] == esperado["asignados"]
    and real["sin_accion"] == esperado["sin_accion"]
    and abs(real["ve_total"] - esperado["ve_total"]) < 1e-3
)
print(f"Filas de la parrilla: {len(parrilla):,} (una por cliente)")
print(f"{'':<12}{'linea base':>14}{'obtenido':>14}")
for k in esperado:
    print(f"{k:<12}{esperado[k]:>14,}{real[k]:>14,}")
print("\nLínea base:", "coincide" if coincide_linea_base else "distinta (normal si negocio cambió la configuración)")

# Solo una parrilla sin violaciones se publica. La línea base es informativa, no bloquea.
assert violaciones == 0, f"La parrilla viola {violaciones} restricciones: NO se publica. Revisar la configuración."

# Por qué no se asignó (para el área usuario)
display(
    sin.groupby("razon").size().reset_index(name="clientes")
       .sort_values("clientes", ascending=False).head(25)
)

# COMMAND ----------

# 6) PUBLICAR: parrilla vigente, historial por corrida, registro de la corrida y MLflow
import json
from pyspark.sql.types import (StructType, StructField, StringType, TimestampType,
                               IntegerType, DoubleType, BooleanType)

columnas = ["id_cliente", "estado", "canal", "campana_1", "campana_2", "razon"]
salida = parrilla[columnas].astype("object").where(parrilla[columnas].notna(), None)
schema = StructType([StructField(c, StringType(), True) for c in columnas])
df_parrilla = spark.createDataFrame(salida, schema=schema)

# (a) Parrilla vigente: formato del jurado, se reemplaza en cada corrida válida
df_parrilla.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(T_PARRILLA)

# (b) Historial: todas las corridas, identificadas por run_id y fecha
from pyspark.sql import functions as F
(df_parrilla.withColumn("run_id", F.lit(RUN_ID))
            .withColumn("fecha_ejecucion", F.lit(FECHA_EJECUCION).cast("timestamp"))
            .write.mode("append").option("mergeSchema", "true").saveAsTable(T_HISTORIAL))
print(f"Parrilla vigente: {T_PARRILLA}  |  historial: {T_HISTORIAL}  ({len(salida):,} filas, run_id={RUN_ID})")

# (c) Métricas por canal vs cupo
cupos = {}
for _, f in spark.table(T_PARAMETROS).toPandas().iterrows():
    if str(f["parametro"]).startswith("canal.capacidad_por_corrida."):
        cupos[str(f["parametro"]).split(".")[-1]] = int(float(f["valor"]))
por_canal = asig.groupby("canal").size().to_dict()
uso = {c: round(por_canal.get(c, 0) / cupos[c] * 100, 1) for c in cupos if cupos[c]}
duracion = round(time.perf_counter() - T_INICIO, 1)

# (d) Registro de la corrida (auditoría)
corrida = [(RUN_ID, FECHA_EJECUCION, "OK", len(parrilla), len(asig), len(sin), round(ve, 4),
            int(violaciones), bool(coincide_linea_base), json.dumps(versiones_tablas),
            json.dumps({k: int(v) for k, v in por_canal.items()}), json.dumps(uso), float(duracion))]
schema_c = StructType([
    StructField("run_id", StringType()), StructField("fecha_ejecucion", TimestampType()),
    StructField("estado", StringType()), StructField("clientes", IntegerType()),
    StructField("asignados", IntegerType()), StructField("sin_accion", IntegerType()),
    StructField("ve_total", DoubleType()), StructField("violaciones", IntegerType()),
    StructField("coincide_linea_base", BooleanType()), StructField("versiones_entradas", StringType()),
    StructField("contactos_por_canal", StringType()), StructField("uso_cupo_pct", StringType()),
    StructField("duracion_s", DoubleType()),
])
spark.createDataFrame(corrida, schema=schema_c).write.mode("append").option("mergeSchema", "true").saveAsTable(T_CORRIDAS)
print(f"Corrida registrada en {T_CORRIDAS}")

# (e) MLflow: parámetros de configuración + métricas (no bloquea si no está disponible)
try:
    import mlflow
    params_cfg = {str(r["parametro"]): str(r["valor"])[:250]
                  for _, r in spark.table(T_PARAMETROS).toPandas().iterrows()}
    with mlflow.start_run(run_name=f"nba_{RUN_ID}"):
        mlflow.set_tag("run_id", RUN_ID)
        mlflow.log_params({**{f"cfg.{k}": v for k, v in params_cfg.items()},
                           **{f"v.{k}": v for k, v in versiones_tablas.items()}})
        mlflow.log_metrics({"clientes": len(parrilla), "asignados": len(asig), "sin_accion": len(sin),
                            "ve_total": round(ve, 4), "violaciones": int(violaciones),
                            "duracion_s": duracion,
                            **{f"uso_cupo_pct.{c}": v for c, v in uso.items()}})
    print("MLflow: corrida registrada")
except Exception as e:
    print("MLflow no disponible, se omite:", e)

# Distribución canal x campaña (asignados)
display(
    asig.groupby(["canal", "campana_1"]).size().reset_index(name="clientes")
        .sort_values(["canal", "campana_1"])
)
