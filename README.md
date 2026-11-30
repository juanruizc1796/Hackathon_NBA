# NBA Engine — Orquestador de Oferta Óptima · Claro Hackathon 2026

Motor de **Next Best Action / Next Best Offer** configurable en lenguaje natural.  
Decide qué producto ofrecer a cada cliente y por qué canal, maximizando el valor esperado sin violar restricciones de negocio.

---

## Estructura del repositorio

```
Hackathon_NBA/
├── config/
│   ├── config_campanas.csv       # Campañas activas (producto, valor de negocio, canales, vigencia)
│   ├── config_reglas.csv         # Reglas de elegibilidad y canal (11 activas)
│   └── config_parametros.csv     # Pesos, umbrales y cupos (22 parámetros)
│
├── engine/
│   ├── loader.py                 # Carga y valida los CSVs de configuración
│   ├── eligibility.py            # Capa 1: Matriz de elegibilidad (cliente × campaña × canal)
│   ├── scorer.py                 # Capa 2: Score ponderado y valor esperado
│   ├── allocator.py              # Capa 3: Asignación vectorizada con cupos por canal
│   └── explainer.py              # Genera razones legibles por cliente
│
├── console/
│   ├── nl_interpreter.py         # Intérprete lenguaje natural → diff de config
│   └── app.py                    # Consola Streamlit de negocio
│
├── orchestrator.py               # Ensambla las 3 capas y genera la parrilla final
└── validator.py                  # Valida las 16 restricciones de negocio
```

---

## Resultados del motor

| Métrica | Valor |
|---------|-------|
| Clientes procesados | 100,000 |
| Clientes asignados | 58,484 |
| Cobertura sobre elegibles | 97.0 % |
| Valor esperado total | 9,791.5 |
| Restricciones violadas | **0 / 16** |
| Runtime | **~5 segundos** |

---

## Instalación

### Requisitos
- Python 3.10+
- pip

### 1. Clonar el repositorio

```bash
git clone https://github.com/juanruizc1796/Hackathon_NBA.git
cd Hackathon_NBA
```

### 2. Crear entorno virtual e instalar dependencias

Ubuntu 22.04+ gestiona Python de forma protegida. Hay que usar un entorno virtual:

```bash
python3 -m venv venv
source venv/bin/activate
pip install pandas streamlit openai
```

> Para usar el adaptador de Anthropic (Claude) en vez de OpenAI:
> ```bash
> pip install anthropic
> ```

El entorno virtual queda activado en la sesión actual. Para activarlo en sesiones futuras:
```bash
cd Hackathon_NBA
source venv/bin/activate
```

---

## Uso

### Opción A — Ejecutar solo el motor (sin UI)

Genera la parrilla de asignación para los 100k clientes:

```bash
python3 orchestrator.py
```

Con rutas personalizadas:

```bash
python3 orchestrator.py config/ config/clientes.csv output/parrilla.csv
```

Salida: `output/parrilla.csv` con columnas `id_cliente, estado, canal, campana_1, campana_2, razon`.

### Opción B — Validar las 16 restricciones

```bash
python3 validator.py
```

Con rutas personalizadas:

```bash
python3 validator.py output/parrilla.csv config/clientes.csv config/
```

### Opción C — Consola de negocio (Streamlit)

```bash
streamlit run console/app.py
```

Abre `http://localhost:8501`. Desde la consola puedes:
- Modificar configuración en lenguaje natural
- Ver el diff de cada cambio antes de aplicarlo
- Ejecutar el motor y ver resultados en tiempo real
- Consultar el historial de cambios

---

## Despliegue en Máquina Virtual (acceso desde internet)

### 1. Preparar la MV

```bash
# En la MV (Ubuntu/Debian)
sudo apt update && sudo apt install -y python3 python3-pip python3-venv git
git clone https://github.com/juanruizc1796/Hackathon_NBA.git
cd Hackathon_NBA

# Crear entorno virtual (obligatorio en Ubuntu 22.04+)
python3 -m venv venv
source venv/bin/activate
pip install pandas streamlit openai
```

### 2. Configurar la API key de OpenAI

```bash
export OPENAI_API_KEY=sk-...
```

Para que persista entre reinicios, agrégala al perfil del usuario:

```bash
echo 'export OPENAI_API_KEY=sk-...' >> ~/.bashrc
source ~/.bashrc
```

### 3. Lanzar Streamlit en la MV

Por defecto Streamlit escucha solo en `localhost`. Para exponerlo en la IP pública de la MV:

```bash
source venv/bin/activate
streamlit run console/app.py \
  --server.address 0.0.0.0 \
  --server.port 8501 \
  --server.headless true
```

Accede desde cualquier navegador en: `http://<IP-PÚBLICA-MV>:8501`

### 4. Abrir el puerto en el firewall de la MV

Dependiendo del proveedor cloud:

**AWS (Security Group):**
- Inbound rule: TCP, puerto 8501, source `0.0.0.0/0`

**GCP (Firewall rule):**
```bash
gcloud compute firewall-rules create allow-streamlit \
  --allow tcp:8501 \
  --source-ranges 0.0.0.0/0
```

**Azure (NSG):**
- Agrega una inbound rule: puerto 8501, protocolo TCP

**UFW (Ubuntu genérico):**
```bash
sudo ufw allow 8501/tcp
```

### 5. Mantener el proceso activo (producción)

Para que la consola siga corriendo aunque cierres la terminal:

```bash
# Opción A — nohup (simple)
source venv/bin/activate
nohup streamlit run console/app.py \
  --server.address 0.0.0.0 \
  --server.port 8501 \
  --server.headless true \
  > streamlit.log 2>&1 &

echo "PID: $!"   # guarda este número para matar el proceso después
# Para ver los logs: tail -f streamlit.log
```

```bash
# Opción B — screen (recomendada para hackathon)
sudo apt install -y screen
screen -S nba
source venv/bin/activate
streamlit run console/app.py \
  --server.address 0.0.0.0 \
  --server.port 8501 \
  --server.headless true
# Ctrl+A, D  → desconecta sin matar el proceso
# screen -r nba → vuelve a conectarte
```

```bash
# Opción C — systemd (producción real)
# Ajusta el path /home/ubuntu/Hackathon_NBA según tu MV
sudo tee /etc/systemd/system/nba-console.service > /dev/null <<EOF
[Unit]
Description=NBA Console Streamlit
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/Hackathon_NBA
Environment="OPENAI_API_KEY=sk-..."
ExecStart=/home/ubuntu/Hackathon_NBA/venv/bin/streamlit run console/app.py --server.address 0.0.0.0 --server.port 8501 --server.headless true
Restart=always

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable nba-console
sudo systemctl start nba-console
sudo systemctl status nba-console
```

---

## Configuración del intérprete de lenguaje natural

El intérprete detecta automáticamente qué LLM usar según las variables de entorno disponibles:

| Variable presente | Adaptador activo | Modelo |
|-------------------|-----------------|--------|
| `OPENAI_API_KEY` | OpenAI | `gpt-4o` |
| `ANTHROPIC_API_KEY` | Anthropic | `claude-sonnet-4-5` |
| Ninguna | Mock (sin costo) | Reglas predefinidas |

### Instrucciones de ejemplo soportadas

| Instrucción | Efecto en config |
|-------------|-----------------|
| `Pausa la campaña de terminales` | `C-TER.activa: 1 → 0` |
| `Activa la campaña de terminales` | `C-TER.activa: 0 → 1` |
| `Sube el umbral de score de canal a 0.30` | `canal.umbral_score_canal: 0.25 → 0.30` |
| `Cambia el cupo de asesor a 3000` | `canal.capacidad_por_corrida.asesor: 2500 → 3000` |
| `El máximo de contactos por semana debe ser 2` | `politica_contacto.max_contactos_semana: 3 → 2` |
| `Quiero lanzar una nueva campaña` | Guía paso a paso para completar los datos |

Con adaptador OpenAI o Anthropic activo, **cualquier instrucción en lenguaje natural** es válida; el LLM la traduce al diff de configuración correspondiente.

---

## Lógica del motor

### Capa 1 — Elegibilidad
Para cada cliente × campaña × canal (12 combinaciones base por cliente):
- Aplica reglas globales: arpu mínimo, mora, calificación de riesgo
- Aplica reglas de campaña: producto ya ofertado en el mes, servicio existente
- Aplica reglas de canal: autorización del cliente, score mínimo de canal, límite de contactos semanales

### Capa 2 — Scoring
```
score_final    = 0.6 × score_producto + 0.2 × valor_negocio + 0.2 × score_jerarquia
valor_esperado = score_producto × score_canal × valor_negocio
```
Pesos y umbrales configurables en `config_parametros.csv` sin tocar código.

### Capa 3 — Asignación con cupos
1. Por cada (cliente, canal): selecciona el mejor producto según `score_final`
2. Calcula `pérdida_marginal = mejor_VE - segundo_mejor_VE` por cliente
3. Asigna canales de más escaso a más abundante: asesor (2,500) → whatsapp (15,000) → correo (30,000) → sms (40,000)
4. Dentro de cada canal, prioriza clientes con mayor pérdida marginal
5. Respeta cupos, máximo de productos por canal y política de contacto semanal
