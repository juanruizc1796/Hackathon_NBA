# NBA Engine — Orquestador de Oferta Óptima · Claro Hackathon 2026

Motor de **Next Best Action / Next Best Offer** configurable en lenguaje natural.

---

## Arquitectura

```
nba_engine/
├── config/                   # CSVs de configuración (sin código)
│   ├── config_campanas.csv   # Campañas y productos
│   ├── config_reglas.csv     # Reglas de elegibilidad y canal
│   └── config_parametros.csv # Pesos, umbrales y cupos
│
├── engine/                   # Motor (Capas 1-3)
│   ├── loader.py             # Carga y valida configuración
│   ├── eligibility.py        # Capa 1: Matriz de elegibilidad
│   ├── scorer.py             # Capa 2: Score y ranking
│   └── allocator.py          # Capa 3: Asignación con cupos
│
├── console/                  # Consola de negocio
│   ├── nl_interpreter.py     # Intérprete LN → diff de config
│   └── app.py                # UI Streamlit
│
├── orchestrator.py           # Orquestador de las 4 capas
└── validator.py              # Validación de las 16 restricciones
```

---

## Resultado del motor

| Métrica | Valor |
|---------|-------|
| Clientes procesados | 100,000 |
| Clientes asignados | 58,484 |
| Cobertura | 97.0 % de elegibles |
| Valor esperado total | 9,791.5 |
| Restricciones violadas | **0 / 16** |
| Runtime | **~5 segundos** |

---

## Instalación

```bash
pip install pandas streamlit
```

---

## Uso

### 1. Ejecutar el motor directamente

```bash
cd /home/claude
python3 nba_engine/orchestrator.py \
  --config  nba_engine/config \
  --clientes nba_engine/config/clientes.csv \
  --output  nba_engine/output/parrilla.csv
```

### 2. Validar las 16 restricciones

```bash
python3 nba_engine/validator.py \
  --parrilla nba_engine/output/parrilla.csv \
  --clientes nba_engine/config/clientes.csv \
  --config   nba_engine/config
```

### 3. Lanzar la consola de negocio

```bash
streamlit run nba_engine/console/app.py -- \
  --config  nba_engine/config \
  --clientes nba_engine/config/clientes.csv
```

Abre `http://localhost:8501` en el navegador.

---

## Consola de lenguaje natural — instrucciones de ejemplo

| Instrucción | Efecto |
|-------------|--------|
| `Pausa la campaña de terminales` | `C-TER.activa: 1 → 0` |
| `Sube el umbral de score de canal a 0.30` | `canal.umbral_score_canal: 0.25 → 0.30` |
| `Cambia el cupo de asesor a 3000` | `canal.capacidad_por_corrida.asesor: 2500 → 3000` |
| `El máximo de contactos por semana debe ser 2` | `politica_contacto.max_contactos_semana: 3 → 2` |

---

## Activar LLM real (Claude)

1. Exporta `ANTHROPIC_API_KEY=sk-ant-...`
2. En `console/app.py`, reemplaza `MockAdapter()` por `AnthropicAdapter()`
3. Con el adaptador real, **cualquier instrucción** en lenguaje natural es válida.

---

## Lógica del motor

### Capa 1 — Elegibilidad
Para cada cliente × campaña × canal (12 combinaciones base):
- Aplica reglas globales (arpu, mora, riesgo)
- Aplica reglas de campaña (ya ofertado, tiene servicio)
- Aplica reglas de canal (autorización, score mínimo, límite de contactos)

### Capa 2 — Scoring
```
score_final = 0.6 × score_producto + 0.2 × valor_negocio + 0.2 × score_jerarquia
valor_esperado = score_producto × score_canal × valor_negocio
```
Pesos configurables en `config_parametros.csv`.

### Capa 3 — Asignación con cupos
1. Selecciona el mejor producto por (cliente, canal)
2. Calcula `pérdida_marginal = mejor_VE - segundo_mejor_VE` por cliente
3. Asigna canales escasos primero (asesor → whatsapp → correo → sms)
   ordenando por pérdida marginal descendente
4. Respeta cupos, max productos por canal y política de contacto
