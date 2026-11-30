#!/bin/bash
# setup.sh — Instalación completa del motor NBA
# Ejecutar UNA sola vez después de clonar el repo.
# Uso: bash setup.sh

set -e  # detener si cualquier comando falla

echo "======================================"
echo "  NBA Engine — Setup inicial"
echo "======================================"

# 1. Dependencias del sistema
echo ""
echo "[1/4] Instalando dependencias del sistema..."
sudo apt update -q
sudo apt install -y python3-venv python3-pip screen

# 2. Entorno virtual
echo ""
echo "[2/4] Creando entorno virtual..."
python3 -m venv venv
source venv/bin/activate

# 3. Dependencias Python
echo ""
echo "[3/4] Instalando dependencias Python..."
pip install --quiet pandas streamlit openai

# 4. Firewall
echo ""
echo "[4/4] Configurando firewall (puerto 8501)..."
sudo ufw allow 22/tcp  > /dev/null 2>&1 || true
sudo ufw allow 8501/tcp > /dev/null 2>&1 || true
sudo ufw --force enable > /dev/null 2>&1 || true

echo ""
echo "======================================"
echo "  Setup completado ✓"
echo ""
echo "  Siguiente paso:"
echo "    bash start.sh"
echo "======================================"
