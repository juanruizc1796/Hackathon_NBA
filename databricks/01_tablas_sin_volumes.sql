-- =============================================================================
-- NIVEL 0 (sin Volumes) — Tablas del Orquestador NBA en modelos_ciencia_datos_dev.default
-- Ejecutar en el SQL Editor, una sentencia a la vez.
--  * nba_clientes se crea VACIA con su esquema; los datos se cargan desde la UI (ver abajo).
--  * Las 3 tablas de configuración se crean y se llenan completas con INSERT.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- 1) nba_clientes  (100.000 filas, 45 columnas)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE modelos_ciencia_datos_dev.default.nba_clientes (
  id_cliente                 STRING  COMMENT 'Clave del cliente, ej. CL000001',
  region                     STRING,
  estrato                    INT,
  edad                       INT,
  antiguedad_meses           INT,
  tipo_linea                 STRING  COMMENT 'Postpago | Prepago',
  plan_datos_gb              INT,
  consumo_datos_pct          DOUBLE,
  arpu_movil                 INT,
  calificacion_riesgo        STRING  COMMENT 'E (mejor), A, B, C, P (peor)',
  en_mora                    INT     COMMENT '0/1',
  dias_mora                  INT,
  tiene_hogar                INT     COMMENT '0/1',
  arpu_hogar                 INT,
  tiene_netflix              INT     COMMENT '0/1',
  tiene_amazon_prime         INT     COMMENT '0/1',
  tiene_win                  INT     COMMENT '0/1',
  cantidad_ott               INT,
  usa_redes_sociales         INT     COMMENT '0/1',
  usa_banca_digital          INT     COMMENT '0/1',
  compras_digitales          INT     COMMENT '0/1',
  edad_equipo_meses          INT,
  gama_equipo                STRING,
  quejas_90d                 INT,
  riesgo_churn               DOUBLE,
  tiene_correo               INT     COMMENT '0/1',
  autoriza_sms               INT     COMMENT '0/1',
  autoriza_correo            INT     COMMENT '0/1',
  autoriza_whatsapp          INT     COMMENT '0/1',
  contactos_mes              INT,
  contactos_semana_actual    INT,
  contactos_asesor_mes       INT,
  contactos_sms_mes          INT,
  contactos_correo_mes       INT,
  contactos_whatsapp_mes     INT,
  canales_contactados_mes    STRING  COMMENT 'Canales separados por |; NULL si no hubo contactos',
  productos_ofertados_mes    STRING  COMMENT 'Productos (TER|VCH|OTT) separados por |; NULL si ninguno',
  dias_ultimo_contacto       INT,
  score_terminales           DOUBLE,
  score_venta_cruzada_hogar  DOUBLE,
  score_upgrade_ott          DOUBLE,
  score_canal_asesor         DOUBLE,
  score_canal_sms            DOUBLE,
  score_canal_correo         DOUBLE,
  score_canal_whatsapp       DOUBLE
) USING DELTA;

-- Carga de datos de nba_clientes (hacer desde la interfaz, NO con SQL):
--   Catalog > modelos_ciencia_datos_dev > default > nba_clientes
--   > "Upload to this table" / "Create or modify table" > subir clientes.csv
--   > modo "Overwrite", encabezado = sí. Verificar abajo.
-- SELECT COUNT(*) FROM modelos_ciencia_datos_dev.default.nba_clientes;   -- debe dar 100000

-- ---------------------------------------------------------------------------
-- 2) nba_config_campanas
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE modelos_ciencia_datos_dev.default.nba_config_campanas (
  id                 STRING,
  nombre             STRING,
  producto           STRING,
  objetivo           STRING,
  columna_score      STRING,
  valor_negocio      DOUBLE,
  canales_permitidos STRING COMMENT 'Canales separados por |',
  vigencia_inicio    STRING,
  vigencia_fin       STRING,
  activa             INT    COMMENT '0/1'
) USING DELTA;

INSERT INTO modelos_ciencia_datos_dev.default.nba_config_campanas VALUES
  ('C-VCH', 'Venta cruzada Hogar', 'VCH', 'Venta cruzada', 'score_venta_cruzada_hogar', 1.0, 'asesor|whatsapp|correo|sms', '2026-11-01', '2026-12-31', 1),
  ('C-TER', 'Renovacion de terminal', 'TER', 'Terminales', 'score_terminales', 0.8, 'asesor|whatsapp|correo|sms', '2026-11-01', '2026-12-31', 1),
  ('C-OTT', 'Upgrade OTT (Netflix, Amazon Prime, Win)', 'OTT', 'Upgrade', 'score_upgrade_ott', 0.4, 'whatsapp|correo|sms', '2026-11-01', '2026-12-31', 1);

-- ---------------------------------------------------------------------------
-- 3) nba_config_reglas
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE modelos_ciencia_datos_dev.default.nba_config_reglas (
  id              STRING,
  nombre          STRING,
  tipo            STRING COMMENT 'elegibilidad | canal',
  alcance_nivel   STRING COMMENT 'global | campana | canal',
  alcance_valores STRING COMMENT 'ids de campana o canales separados por |; vacio = todos',
  atributo        STRING COMMENT 'columna de nba_clientes a evaluar',
  operador        STRING COMMENT '== != < <= > >= en contiene',
  valor           STRING,
  accion          STRING COMMENT 'excluir',
  activa          INT    COMMENT '0/1'
) USING DELTA;

INSERT INTO modelos_ciencia_datos_dev.default.nba_config_reglas VALUES
  ('R01', 'Sin venta a clientes en mora', 'elegibilidad', 'global', '', 'en_mora', '==', '1', 'excluir', 1),
  ('R02', 'Terminales solo con calificacion E, A o B', 'elegibilidad', 'campana', 'C-TER', 'calificacion_riesgo', 'en', 'C|P', 'excluir', 1),
  ('R03', 'Terminales solo con equipo de 18 meses o mas', 'elegibilidad', 'campana', 'C-TER', 'edad_equipo_meses', '<', '18', 'excluir', 1),
  ('R04', 'Venta cruzada Hogar solo a quien no tiene Hogar', 'elegibilidad', 'campana', 'C-VCH', 'tiene_hogar', '==', '1', 'excluir', 1),
  ('R05', 'Upgrade OTT solo si le falta alguna OTT', 'elegibilidad', 'campana', 'C-OTT', 'cantidad_ott', '>=', '3', 'excluir', 1),
  ('R06', 'No repetir un producto ya ofertado en el mes', 'elegibilidad', 'global', '', 'productos_ofertados_mes', 'contiene', '$producto', 'excluir', 1),
  ('R07', 'Sin venta a clientes con 3 o mas quejas', 'elegibilidad', 'global', '', 'quejas_90d', '>=', '3', 'excluir', 1),
  ('R08', 'WhatsApp requiere autorizacion', 'canal', 'canal', 'whatsapp', 'autoriza_whatsapp', '==', '0', 'excluir', 1),
  ('R09', 'Correo requiere autorizacion', 'canal', 'canal', 'correo', 'autoriza_correo', '==', '0', 'excluir', 1),
  ('R10', 'SMS requiere autorizacion', 'canal', 'canal', 'sms', 'autoriza_sms', '==', '0', 'excluir', 1),
  ('R11', 'Maximo 2 llamadas de asesor al mes', 'canal', 'canal', 'asesor', 'contactos_asesor_mes', '>=', '2', 'excluir', 1);

-- ---------------------------------------------------------------------------
-- 4) nba_config_parametros  (formato parametro, valor; ambos texto)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE modelos_ciencia_datos_dev.default.nba_config_parametros (
  parametro STRING,
  valor     STRING
) USING DELTA;

INSERT INTO modelos_ciencia_datos_dev.default.nba_config_parametros VALUES
  ('priorizacion.modo', 'ponderado'),
  ('priorizacion.modos_disponibles', 'ponderado|jerarquia_estricta'),
  ('priorizacion.jerarquia', 'C-VCH|C-TER|C-OTT'),
  ('priorizacion.pesos.score_producto', '0.6'),
  ('priorizacion.pesos.valor_negocio', '0.2'),
  ('priorizacion.pesos.jerarquia', '0.2'),
  ('priorizacion.umbral_score_producto', '0.35'),
  ('priorizacion.desempate', 'score_producto|valor_negocio'),
  ('canal.criterio', 'score_canal'),
  ('canal.criterios_disponibles', 'score_canal|orden_preferencia'),
  ('canal.orden_preferencia', 'whatsapp|correo|sms|asesor'),
  ('canal.umbral_score_canal', '0.25'),
  ('canal.umbral_score_canal.asesor', '0.25'),
  ('canal.umbral_score_canal.whatsapp', '0.25'),
  ('canal.umbral_score_canal.correo', '0.25'),
  ('canal.umbral_score_canal.sms', '0.25'),
  ('canal.capacidad_por_corrida.asesor', '2500'),
  ('canal.capacidad_por_corrida.whatsapp', '15000'),
  ('canal.capacidad_por_corrida.correo', '30000'),
  ('canal.capacidad_por_corrida.sms', '40000'),
  ('politica_contacto.canales_por_cliente', '1'),
  ('politica_contacto.max_contactos_semana', '3'),
  ('politica_contacto.max_productos_por_canal.asesor', '1'),
  ('politica_contacto.max_productos_por_canal.whatsapp', '2'),
  ('politica_contacto.max_productos_por_canal.correo', '2'),
  ('politica_contacto.max_productos_por_canal.sms', '2');

-- ---------------------------------------------------------------------------
-- Verificación
-- ---------------------------------------------------------------------------
SELECT 'nba_config_campanas' AS tabla, COUNT(*) AS filas FROM modelos_ciencia_datos_dev.default.nba_config_campanas   -- 3
UNION ALL SELECT 'nba_config_reglas',      COUNT(*) FROM modelos_ciencia_datos_dev.default.nba_config_reglas           -- 11
UNION ALL SELECT 'nba_config_parametros',  COUNT(*) FROM modelos_ciencia_datos_dev.default.nba_config_parametros      -- 26
UNION ALL SELECT 'nba_clientes',           COUNT(*) FROM modelos_ciencia_datos_dev.default.nba_clientes;              -- 100000 tras la carga
