# Contexto del proyecto para Genie Code — Orquestador NBA

Pegar este contenido en las instrucciones personalizadas del workspace (o del usuario) de Genie Code,
o guardarlo como skill del workspace. Describe el contrato del motor para que cada tarea parta de aquí.

## Qué es
Motor Next Best Action configurable. Para cada cliente decide **qué producto(s) ofrecer y por qué canal**,
maximizando valor esperado sin violar restricciones de negocio. Todo número o regla vive en configuración
(CSV hoy, tablas Delta después), nunca en el código.

## Arquitectura (3 capas + explicación)
1. `engine/eligibility.py` — filtros duros: reglas de `config_reglas` + umbral de score de producto + umbral de score de canal (diferenciado por canal) + tope de contactos semanales.
2. `engine/scorer.py` — `score_final = pesos.score_producto*score_producto + pesos.valor_negocio*valor_negocio + pesos.jerarquia*score_jerarquia`; ranking por cliente.
3. `engine/allocator.py` — reparte cupos por canal con heurística de pérdida marginal (un solo canal por cliente, máx. productos por contacto según canal; un contacto con dos productos consume un solo cupo).
4. `engine/explainer.py` — columna `razon` por decisión.
`orchestrator.py` encadena todo; `engine/loader.py` valida y carga la configuración; `engine/optimizer.py` compara escenarios (BASE, E1, E2, E3-LP) sin tocar el motor productivo.

## Entradas
- `clientes.csv`: 100.000 filas, 45 columnas. Clave `id_cliente`. Incluye `calificacion_riesgo` (E,A,B,C,P), `en_mora`, `quejas_90d`, autorizaciones por canal (`autoriza_sms|correo|whatsapp`), `contactos_semana_actual`, `contactos_asesor_mes`, `productos_ofertados_mes`, 3 scores de producto (`score_terminales`, `score_venta_cruzada_hogar`, `score_upgrade_ott`) y 4 de canal (`score_canal_asesor|sms|correo|whatsapp`).
- `config_campanas.csv`: id, nombre, producto, columna_score, valor_negocio (0–1), canales_permitidos (separados por `|`), vigencia, activa.
- `config_reglas.csv`: id, nombre, tipo (`elegibilidad`|`canal`), alcance_nivel (`global`|`campana`|`canal`), alcance_valores, atributo, operador (`== != < <= > >= en contiene`), valor, accion (`excluir`), activa. El token `$producto` se sustituye por el código de producto.
- `config_parametros.csv`: parametro,valor. Incluye modo de priorización, jerarquía, pesos (suman 1), umbrales (`canal.umbral_score_canal.<canal>` con fallback a `canal.umbral_score_canal`), cupos por canal, canales por cliente, tope de contactos semanales y productos máx. por canal.

## Salida
`parrilla.csv` con exactamente 6 columnas: `id_cliente, estado, canal, campana_1, campana_2, razon`.
`estado` ∈ {`asignado`, `sin_accion`}. El motor además retorna en memoria `valor_esperado_asignado`, que NO va en el CSV.

## Métrica
`valor_esperado = score_producto × score_canal × valor_negocio` (suma de dos productos si el contacto lleva dos).
VE total = suma sobre los clientes asignados.

## Valores de validación (config inicial del reto, mismos datos)
- Parrilla de **100.000 filas** (una por cliente) · Asignados: **58.484** · Sin acción: **41.516**
- VE total: **9.791,4712** · Violaciones de restricciones (validator.py): **0**
Cualquier port a Databricks debe reproducir estos números antes de darse por bueno.
Los umbrales de score de canal por canal (`canal.umbral_score_canal.<canal>`) deben quedar en 0,25 mientras el reto fije R11 en 0,25:
bajarlos sube el VE pero viola una restricción obligatoria.

## Reglas de trabajo
- No hardcodear umbrales, cupos, reglas ni nombres de campañas: leerlos de la configuración.
- Una violación de restricción en la parrilla es inaceptable; conservar las pruebas contra `casos_ejemplo_parrilla_esperada.csv`.
- Cambiar primero lo mínimo para que el port funcione; optimizar después. Pandas es suficiente a 100k clientes; Spark solo si la base real lo exige.
- Explicar cada cambio y mostrar la validación contra los valores de arriba.
- `clientes.csv` contiene datos sensibles y no se versiona en Git: se carga directo a la tabla `nba_clientes`.

## Ubicación de los datos en Databricks
No hay Volumes disponibles: los datos viven en tablas Delta de Unity Catalog, en `modelos_ciencia_datos_dev.default`
(ajustar si las tablas quedaron en otro schema):
`nba_clientes`, `nba_config_campanas`, `nba_config_reglas`, `nba_config_parametros`; la salida va a `nba_parrilla`.
El notebook `nba_motor_nivel1.py` exporta las tablas a /tmp del cómputo, corre el motor sin cambios y valida contra la línea base.
