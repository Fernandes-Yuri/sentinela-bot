#!/bin/bash
# Deploy do braga-sentinel na EC2 — executado SOMENTE pelo pipeline.
# Padrão herdado do gateway-api/deploy.sh: sincroniza, instala, reinicia, valida.
set -e
APP_DIR="/home/ec2-user/braga-sentinel"
cd "$APP_DIR"
echo "[1/3] sincronizando código (feito pelo workflow via rsync)"
python3 -m venv venv 2>/dev/null || true
./venv/bin/pip install -q -r requirements.txt
echo "[2/3] dependencias ok"
sudo systemctl restart braga-sentinel.service
sleep 3
systemctl is-active braga-sentinel.service
echo "DEPLOY SENTINELA CONCLUIDO"
