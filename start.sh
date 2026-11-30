#!/bin/bash
# start.sh — Arrancar el motor NBA y la consola de configuración
# Uso: bash start.sh
# Mantiene Streamlit corriendo con screen incluso al cerrar SSH.

set -e

# Verificar que el venv existe
if [ ! -d "venv" ]; then
    echo "ERROR: Entorno virtual no encontrado. Ejecuta primero: bash setup.sh"
    exit 1
fi

# API Key de OpenAI (opcional — sin ella funciona en modo Mock)
if [ -z "$OPENAI_API_KEY" ]; then
    echo ""
    echo "┌─────────────────────────────────────────────────────────┐"
    echo "│  OPENAI_API_KEY no está configurada.                    │"
    echo "│  La consola funcionará en modo Mock (sin LLM real).     │"
    echo "│                                                          │"
    echo "│  Para usar GPT-4o, exporta tu clave antes de arrancar: │"
    echo "│    export OPENAI_API_KEY=sk-...                         │"
    echo "│    bash start.sh                                         │"
    echo "└─────────────────────────────────────────────────────────┘"
    echo ""
fi

PORT=8501
SESSION_NAME="nba_engine"

# Si ya hay una sesión screen corriendo, avisamos
if screen -list 2>/dev/null | grep -q "$SESSION_NAME"; then
    echo "⚠  Ya hay una sesión '$SESSION_NAME' corriendo."
    echo "   Para verla:    screen -r $SESSION_NAME"
    echo "   Para matarla:  screen -S $SESSION_NAME -X quit"
    exit 0
fi

echo "======================================"
echo "  NBA Engine — Arrancando..."
echo "======================================"

# Crear carpeta de logs antes de arrancar screen
mkdir -p logs

# Liberar el puerto si está ocupado por un proceso anterior
if sudo lsof -t -i :$PORT > /dev/null 2>&1; then
    echo "  Puerto $PORT ocupado — liberando proceso anterior..."
    sudo kill -9 $(sudo lsof -t -i :$PORT) 2>/dev/null || true
    sleep 1
fi

# Obtener IP pública para mostrar la URL
IP=$(curl -s --max-time 3 ifconfig.me 2>/dev/null || echo "TU_IP")

# Lanzar Streamlit dentro de screen con el venv activado
screen -dmS "$SESSION_NAME" bash -c "
    source venv/bin/activate
    export OPENAI_API_KEY='${OPENAI_API_KEY}'
    streamlit run console/app.py \
        --server.address 0.0.0.0 \
        --server.port $PORT \
        --server.headless true \
        2>&1 | tee logs/streamlit.log
"

# Esperar a que Streamlit levante (hasta 15 segundos)
echo -n "  Esperando..."
for i in $(seq 1 15); do
    sleep 1
    echo -n "."
    if grep -q "You can now view" logs/streamlit.log 2>/dev/null; then
        break
    fi
done
echo ""

if grep -q "You can now view" logs/streamlit.log 2>/dev/null; then
    echo ""
    echo "  ✅ Consola activa en:"
    echo "     http://${IP}:${PORT}"
    echo ""
    echo "  Comandos útiles:"
    echo "    Ver logs en vivo:  screen -r $SESSION_NAME"
    echo "    Salir de screen:   Ctrl+A, D"
    echo "    Detener servicio:  screen -S $SESSION_NAME -X quit"
    echo "======================================"
else
    echo ""
    echo "  ⚠  El proceso no arrancó. Últimas líneas del log:"
    echo "──────────────────────────────────────────────────"
    tail -20 logs/streamlit.log 2>/dev/null || echo "  (log vacío)"
    echo "──────────────────────────────────────────────────"
    echo ""
    echo "  Para depurar en primer plano:"
    echo "    source venv/bin/activate"
    echo "    streamlit run console/app.py --server.address 0.0.0.0 --server.port $PORT"
fi
