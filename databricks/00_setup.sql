-- =============================================================================
-- NIVEL 0 — Preparación del workspace para el Orquestador NBA
-- Catálogo y schema ya existen y se usan tal cual: modelos_ciencia_datos_dev.default
-- Ejecutar en el SQL Editor (o en un notebook SQL), una sentencia a la vez.
-- =============================================================================

-- Volumes: archivos tal cual (Nivel 1). Las tablas Delta llegan en el Nivel 2.
CREATE VOLUME IF NOT EXISTS modelos_ciencia_datos_dev.default.nba_entradas
  COMMENT 'NBA: clientes.csv y config_*.csv tal como los entrega negocio';

CREATE VOLUME IF NOT EXISTS modelos_ciencia_datos_dev.default.nba_salidas
  COMMENT 'NBA: parrilla.csv generada por cada corrida del motor';

-- Verificación
SHOW VOLUMES IN modelos_ciencia_datos_dev.default;

-- Rutas que usará el notebook del Nivel 1:
--   /Volumes/modelos_ciencia_datos_dev/default/nba_entradas/clientes.csv
--   /Volumes/modelos_ciencia_datos_dev/default/nba_entradas/config_campanas.csv
--   /Volumes/modelos_ciencia_datos_dev/default/nba_entradas/config_reglas.csv
--   /Volumes/modelos_ciencia_datos_dev/default/nba_entradas/config_parametros.csv
--   /Volumes/modelos_ciencia_datos_dev/default/nba_salidas/parrilla.csv
